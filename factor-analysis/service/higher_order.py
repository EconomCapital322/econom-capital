"""Out-of-time comparison of nested additive, pair and triple models."""

from itertools import combinations

import numpy as np
from sklearn.linear_model import Ridge
from sklearn.preprocessing import SplineTransformer, StandardScaler

from .panel import number

MIN_TRAIN = 160
MIN_CONTROL = 40
MAX_FACTORS = 5
MAX_TRIPLES = 2
MAX_DATES = 6
REPLICATES = 600


def cross(basis, names):
    term = basis[names[0]]
    for name in names[1:]:
        term = (term[:, :, None] * basis[name][:, None, :]).reshape(len(term), -1)
    return term


def research(encoder, training, x_train, y_train, holdouts, numeric, date_constant, fit, seed):
    result = {'method': 'nested-ridge-splines-v1', 'status': 'insufficient', 'candidates': [],
              'validationDates': [], 'triples': [], 'minControlRows': MIN_CONTROL,
              'validationLoss': 'unweighted_mae'}
    if len(training) < MIN_TRAIN or len(holdouts) < 2:
        return result
    names = [name for name in numeric if name not in date_constant
             and np.all(np.diff(np.quantile(x_train[:, encoder.indices[name][0]], [.05, .5, .95])) > 0)]
    if len(names) < 3:
        return result
    indices = [encoder.indices[name][0] for name in names]
    strengths = getattr(fit.model, 'feature_importances_', None)
    if strengths is not None:
        names.sort(key=lambda name: -strengths[encoder.indices[name][0]])
    candidates = []
    for name in names:
        index = encoder.indices[name][0]
        # Encoded numeric columns are independent candidates only below |rho|=.8.
        if all(abs(np.corrcoef(x_train[:, index], x_train[:, encoder.indices[used][0]])[0, 1]) < .8
               for used in candidates):
            candidates.append(name)
        if len(candidates) == MAX_FACTORS:
            break
    if len(candidates) < 3:
        result['candidates'] = candidates
        return result
    spline = SplineTransformer(n_knots=3, degree=2, knots='quantile', extrapolation='constant', include_bias=False)
    train_spline = spline.fit_transform(x_train[:, indices])
    scaler = StandardScaler().fit(train_spline)
    other = [i for i in range(encoder.width) if i not in indices]
    # SplineTransformer returns a contiguous block for each input column.
    block_width = train_spline.shape[1] // len(indices)
    positions = {name: indices.index(encoder.indices[name][0]) for name in names}
    pairs = list(combinations(candidates, 2))
    bounds = {name: encoder.bounds[name] for name in candidates}

    def design(encoded, expanded):
        standardized = scaler.transform(expanded)
        blocks = {name: standardized[:, positions[name] * block_width:(positions[name] + 1) * block_width]
                  for name in candidates}
        additive = np.column_stack((standardized, encoded[:, other]))
        return additive, np.column_stack((additive, *(cross(blocks, pair) for pair in pairs))), blocks

    additive, paired, blocks = design(x_train, train_spline)
    simple = Ridge(alpha=3.).fit(additive, y_train)
    lower = Ridge(alpha=3.).fit(paired, y_train)
    residual = y_train - lower.predict(paired)
    train_choices = []
    for triple in combinations(candidates, 3):
        terms = cross(blocks, triple)
        scale = np.linalg.norm(terms, axis=0).clip(min=1e-12)
        score = np.linalg.norm((terms.T @ residual) / scale)
        train_choices.append((float(score), triple))
    ranked = sorted(train_choices, key=lambda item: (-item[0], item[1]))[:MAX_TRIPLES]
    models = [(triple, Ridge(alpha=3.).fit(np.column_stack((paired, cross(blocks, triple))), y_train))
              for _, triple in ranked]
    chosen_dates = [holdouts[i] for i in np.linspace(0, len(holdouts) - 1, min(len(holdouts), MAX_DATES), dtype=int)]
    controls = []
    for stamp, rows in chosen_dates:
        encoded = encoder.transform(rows)
        base, extended, new_blocks = design(encoded, spline.transform(encoded[:, indices]))
        actual = np.asarray([row['observed'] for row in rows])
        supported = {}
        for name in candidates:
            lo, hi = bounds[name]
            supported[name] = np.asarray([value is not None and lo <= value <= hi
                                          for row in rows for value in (number(row['values'][name]),)])
        controls.append((stamp, supported, new_blocks, extended, actual, abs(simple.predict(base) - actual),
                         abs(lower.predict(extended) - actual)))
    rng = np.random.default_rng(seed)
    tail = .05 / (len(models) * len(controls))
    details = []
    for triple, model in models:
        scores = []
        for stamp, supported, new_blocks, extended, actual, additive_loss, pair_loss in controls:
            mask = np.logical_and.reduce([supported[name] for name in triple])
            count = int(mask.sum())
            score = {'date': stamp, 'rows': count, 'population': len(mask), 'passes': False}
            if count >= MIN_CONTROL and count >= .7 * len(mask):
                loss = abs(model.predict(np.column_stack((extended[mask], cross(new_blocks, triple)[mask]))) - actual[mask])
                gain = pair_loss[mask] - loss
                pair_mae, triple_mae = pair_loss[mask].mean(), loss.mean()
                boot = [gain[rng.integers(0, count, count)].mean() for _ in range(REPLICATES)]
                low, high = map(float, np.quantile(boot, [tail, 1 - tail]))
                score.update(additiveMae=float(additive_loss[mask].mean()), pairMae=float(pair_mae), tripleMae=float(triple_mae),
                             gain=float(pair_mae - triple_mae), interval=[low, high],
                             passes=bool(low > 0 and triple_mae < .95 * pair_mae and triple_mae < additive_loss[mask].mean()))
            scores.append(score)
        details.append({'keys': list(triple), 'validation': scores, 'confirmed': all(item['passes'] for item in scores)})
    result.update(status='evaluated', candidates=candidates, validationDates=[stamp for stamp, _ in chosen_dates],
                  triples=details, bootstrapReplicates=REPLICATES, ratioOfControlSupport=.7, minimumRelativeGain=.05)
    return result
