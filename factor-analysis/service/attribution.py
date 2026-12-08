"""Out-of-time model selection and matched-cohort prediction attribution."""

from collections import Counter, defaultdict
from itertools import combinations
from math import fsum, isfinite, ulp
import os

import numpy as np
import shap
import sklearn
from sklearn.compose import ColumnTransformer
from sklearn.dummy import DummyRegressor
from sklearn.ensemble import ExtraTreesRegressor, RandomForestRegressor
from sklearn.feature_selection import mutual_info_regression
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import SplineTransformer, StandardScaler

from .aggregation import Aggregation, represent
from .effects import SHAPES, effect_curve, interaction_plot, response_plots, sampled_shape
from .higher_order import research
from .panel import MAX_FEATURES, NULL, average_ranks, distribution, feature_audit, number, resolve_rows

MIN_TRAIN_ROWS = 40
MIN_TRAIN_DATES = 2
MIN_CONTROL_ROWS = 8
SEED = 4317
MODELS = {"median": "Медиана", "linear": "Ridge", "forest": "Случайный лес", "extra": "Extra Trees"}
VARIANTS = {
    'median': {'default': {}},
    'linear': {'default': {'alpha': 1.0}, 'regularized': {'alpha': 10.0}},
    'forest': {'default': {'max_depth': 8, 'min_samples_leaf': 4},
               'regularized': {'max_depth': 6, 'min_samples_leaf': 8}},
    'extra': {'default': {'max_depth': 8, 'min_samples_leaf': 4},
              'regularized': {'max_depth': 6, 'min_samples_leaf': 8}},
}
MARKET_DATES = 8
INTERACTION_MAX = 180
REFIT_MAGNITUDE_LIMIT = .5
SELECTION_VERSION = 'walk-forward-v2-weighted'
MODEL_VERSIONS = {'numpy': np.__version__, 'scikit-learn': sklearn.__version__, 'shap': shap.__version__}


def diagnostic_refit_count():
    try:
        return min(8, max(3, int(os.getenv('SPECTRUM_DIAGNOSTIC_REFITS', '5'))))
    except ValueError:
        return 5


class Encoding:
    def __init__(self, rows, features, kinds):
        self.specs = []
        self.indices = {}
        self.bounds = {}
        width = 0
        for name in features:
            raw = [row["values"][name] for row in rows]
            if kinds[name] == "numeric":
                values = [value for text in raw if (value := number(text)) is not None]
                if len(set(values)) < 2:
                    continue
                replacement = float(np.median(values))
                q1, q3 = np.quantile(values, [.25, .75])
                spread = q3 - q1
                self.bounds[name] = (max(min(values), q1 - 1.5 * spread), min(max(values), q3 + 1.5 * spread)) if spread else (
                    min(values), max(values))
                levels = None
                size = 1
            else:
                available = [text for text in raw if text.lower() not in NULL]
                if len(set(available)) < 2:
                    continue
                replacement = None
                levels = [value for value, _ in Counter(available).most_common(10)]
                size = len(levels) + 1
            self.indices[name] = np.arange(width, width + size)
            self.specs.append((name, replacement, levels))
            width += size
        self.width = width

    def transform(self, rows):
        data = np.zeros((len(rows), self.width), dtype=np.float64)
        for name, replacement, levels in self.specs:
            raw = [row["values"][name] for row in rows]
            offset = self.indices[name][0]
            if levels is None:
                data[:, offset] = [converted if (converted := number(value)) is not None else replacement for value in raw]
            else:
                codes = {level: i for i, level in enumerate(levels)}
                data[np.arange(len(rows)), [offset + codes.get(value, len(levels)) for value in raw]] = 1.0
        return data


def target(rows):
    return np.array([row['observed'] for row in rows], dtype=float)

def row_weights(rows, weighted):
    if not weighted:
        return None
    weights = np.array([float(row['denominatorValue']) for row in rows])
    largest = weights.max(initial=0.)
    if largest > 0:
        weights /= largest
        weights *= np.count_nonzero(weights) / weights.sum()
    return weights


def effective_rows(rows, weights):
    if weights is None:
        return rows
    squared = weights @ weights
    return min(rows, float(weights.sum() ** 2 / squared)) if squared else 0.


def training_cohort(grouped, days, weighted):
    return [row for day in days for row in grouped[day] if not weighted or row['denominatorValue'] > 0]


def ratio_limit(name, default):
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        return default
    return value if 0 < value <= 1 else default


def feature_strings(value):
    if not isinstance(value, list) or len(value) > 80 or any(not isinstance(name, str) for name in value):
        raise ValueError('Задайте признаки списком известных колонок.')
    return set(value)


def pick_features(names, training, excluded, selected, forbidden):
    audit = feature_audit(names, training, excluded, forbidden)
    candidates = [row for row in audit if row['eligible'] and (selected is None or row['name'] in selected)]
    if len(candidates) > MAX_FEATURES:
        rng = np.random.default_rng(SEED)
        sample = rng.choice(len(training), min(len(training), 2048), replace=False)
        data = []
        for col in candidates:
            raw = [training[index]['values'][col['name']] for index in sample]
            if col['kind'] == 'numeric':
                numeric = np.array([np.nan if (val := number(item)) is None else val for item in raw])
                fill = np.nanmedian(numeric) if not np.all(np.isnan(numeric)) else 0
                data.append(np.nan_to_num(numeric, nan=fill))
            else:
                _, codes = np.unique(raw, return_inverse=True)
                data.append(codes)
        matrix = np.column_stack(data)
        discrete = [col['kind'] == 'category' for col in candidates]
        scores = np.zeros(len(candidates))
        varying = np.ptp(matrix, axis=0) > 0
        if any(varying) and np.ptp(target(training)[sample]) > 0:
            # Encoded categories represented once are excluded by sklearn's estimator.
            usable = np.array([not category or len(np.unique(values)) < len(values)
                               for category, values in zip(discrete, matrix.T)]) & varying
            if any(usable):
                scores[usable] = mutual_info_regression(matrix[:, usable], target(training)[sample],
                                                        discrete_features=np.array(discrete)[usable], random_state=SEED)
        candidates = [entry for _, entry in sorted(zip(scores, candidates), key=lambda item: (-item[0], item[1]['name']))]
    selected_names = {col['name'] for col in candidates[:MAX_FEATURES]}
    for col in audit:
        if col['eligible'] and col['name'] not in selected_names:
            col['reason'] = ('Выключен в настройках' if selected is not None and col['name'] not in selected
                             else f'Вне первых {MAX_FEATURES} по связи с метрикой на обучающих данных')
        col['used'] = col['name'] in selected_names
    return [col['name'] for col in candidates[:MAX_FEATURES]], {col['name']: col['kind'] for col in candidates}, audit


class Fit:
    def __init__(self, name, x, y, seed, variant='default', weights=None):
        self.name = name
        self.variant = variant
        parameters = VARIANTS[name][variant]
        self.center = np.average(x, axis=0, weights=weights)
        self.scaler = None
        if name == 'linear':
            self.scaler = StandardScaler().fit(x, sample_weight=weights)
            self.model = Ridge(**parameters).fit(self.scaler.transform(x), y, sample_weight=weights)
        elif name == 'median':
            self.model = DummyRegressor(strategy='median').fit(x, y, sample_weight=weights)
        else:
            kind = RandomForestRegressor if name == 'forest' else ExtraTreesRegressor
            self.model = kind(n_estimators=48, random_state=seed, n_jobs=1, **parameters).fit(x, y, sample_weight=weights)
        self.explainer = None

    def predict(self, x):
        return self.model.predict(self.scaler.transform(x) if self.scaler else x)

    def tree(self):
        if self.explainer is None:
            self.explainer = shap.TreeExplainer(self.model, model_output='raw', feature_perturbation='tree_path_dependent')
        return self.explainer

    def contributions(self, x):
        if self.name == 'median':
            return np.zeros_like(x)
        if self.name == 'linear':
            return (x - self.center) * (self.model.coef_ / self.scaler.scale_)
        return np.asarray(self.tree().shap_values(x))


def metrics(y, prediction, weights=None):
    error = prediction - y
    with_weight = y if weights is None else y[weights > 0]
    r2 = (float(r2_score(y, prediction, sample_weight=weights, force_finite=False))
          if len(with_weight) > 1 and np.ptp(with_weight) > 0 else None)
    return {'mae': float(mean_absolute_error(y, prediction, sample_weight=weights)) if len(with_weight) else None,
            'rmse': float(root_mean_squared_error(y, prediction, sample_weight=weights)) if len(with_weight) else None,
            'r2': r2 if r2 is not None and np.isfinite(r2) else None,
            'observedTotal': fsum(y), 'predictedTotal': fsum(prediction),
            'aggregateError': fsum(error), 'bias': float(np.average(error, weights=weights)) if len(with_weight) else None,
            'rows': len(y)}


def validate_periods(fit, encoder, grouped, days, median, endpoints, aggregation, totals):
    rows, predictions = [], []
    for day in days:
        cohort = grouped[day]
        x, y = encoder.transform(cohort), target(cohort)
        prediction = fit.predict(x)
        weights = row_weights(cohort, aggregation.weighted)
        effective = effective_rows(len(y), weights)
        score = metrics(y, prediction, weights)
        baseline = metrics(y, np.full(len(y), median), weights)
        if weights is not None:
            score.update(effectiveRows=effective, positiveWeightRows=int(np.count_nonzero(weights)))
        if aggregation.kind != 'sum':
            total = totals[day]
            observed = float(aggregation.value(total)) if total.usable else None
            for record, fitted in ((score, prediction), (baseline, median)):
                error = aggregation.prediction_error(total, cohort, fitted - y)
                record.update(aggregateError=error, observedTotal=observed,
                              predictedTotal=observed + error if error is not None else None)
        supported = round(effective, 10) >= MIN_CONTROL_ROWS
        rows.append({'date': day, **score, 'median': baseline, 'controlSupported': supported,
                     'beatsMedian': score['mae'] < baseline['mae'] if score['mae'] is not None and
                     (supported or weights is not None) else None})
        if day in endpoints:
            predictions.append((day, x, y, prediction, weights))
    return rows, predictions


def training_folds(grouped, known_days, columns, excluded, selected, forbidden, weighted=False):
    folds = []
    for index in range(max(MIN_TRAIN_DATES, len(known_days) - 5), len(known_days)):
        day = known_days[index]
        training = training_cohort(grouped, known_days[:index], weighted)
        testing = grouped[day]
        train_weights, test_weights = row_weights(training, weighted), row_weights(testing, weighted)
        effective = effective_rows(len(testing), test_weights)
        if (len(training) < MIN_TRAIN_ROWS or round(effective, 10) < 5
                or effective_rows(len(training), train_weights) < MIN_CONTROL_ROWS):
            continue
        features, kinds, _ = pick_features(columns, training, excluded, selected, forbidden)
        encoding = Encoding(training, features, kinds)
        if not encoding.width:
            continue
        x_train, x_test = encoding.transform(training), encoding.transform(testing)
        y0, y1 = target(training), target(testing)
        experiments = defaultdict(dict)
        for name, variants in VARIANTS.items():
            for variant in variants:
                fit = Fit(name, x_train, y0, SEED, variant, train_weights)
                experiments[name][variant] = {**metrics(y1, fit.predict(x_test), test_weights),
                                               'parameters': fit.model.get_params(),
                                               'trainMae': float(mean_absolute_error(y0, fit.predict(x_train),
                                                                                    sample_weight=train_weights))}
        folds.append({'date': day, 'trainedThrough': known_days[index - 1], 'trainRows': len(training),
                      'trainingDates': known_days[:index], 'seed': SEED, 'testRows': len(testing), 'effectiveTestRows': effective,
                      'features': list(encoding.indices), 'variants': dict(experiments)})
    if not folds:
        return folds
    winners = {}
    for name, variants in VARIANTS.items():
        scores = {variant: fsum(row['variants'][name][variant]['mae'] for row in folds) / len(folds)
                  for variant in variants}
        winners[name] = min(scores, key=scores.get)
    for row in folds:
        row['models'] = {name: {**row['variants'][name][variant], 'variant': variant} for name, variant in winners.items()}
        row.update({name: result['mae'] for name, result in row['models'].items()}, rmse=row['models']['forest']['rmse'])
    return folds


def choose(folds):
    if not folds:
        return 'forest'
    means = {name: np.mean([row[name] for row in folds]) for name in MODELS}
    best = min(means.values())
    threshold = best * 1.01 + ulp(best)
    return next(name for name in MODELS if means[name] <= threshold)


def fit_selected(name, folds, x, y, weights=None):
    variant = folds[0]['models'][name]['variant'] if folds else 'default'
    return Fit(name, x, y, SEED, variant, weights)


def group_projection(encoding):
    groups = list(encoding.indices)
    projection = np.zeros((encoding.width, len(groups)))
    for i, name in enumerate(groups):
        projection[encoding.indices[name], i] = 1
    return groups, projection


def correlation_groups(x, encoding, kinds):
    numeric = [name for name in encoding.indices if kinds[name] == 'numeric']
    if len(numeric) < 2:
        return []
    coef = np.corrcoef(x[:, [encoding.indices[name][0] for name in numeric]], rowvar=False)
    groups = [{name} for name in numeric]
    for i, j in combinations(range(len(numeric)), 2):
        if abs(coef[i, j]) >= .9:
            one, other = (next(group for group in groups if numeric[key] in group) for key in (i, j))
            if one is not other:
                one.update(other)
                groups = [group for group in groups if group is not other]
    return [sorted(group) for group in groups if len(group) > 1]


def permutation(fit, encoding, holdouts, keys):
    indices = np.concatenate([encoding.indices[name] for name in keys])
    rng = np.random.default_rng(SEED)
    scores = []
    for day, x, y, prediction, weights in holdouts:
        if np.all(x[:, indices] == x[0, indices]) or round(effective_rows(len(y), weights), 10) < MIN_CONTROL_ROWS:
            continue
        original = mean_absolute_error(y, prediction, sample_weight=weights)
        trials = []
        for _ in range(5):
            changed = x.copy()
            changed[:, indices] = x[rng.permutation(len(x))[:, None], indices]
            trials.append(float(mean_absolute_error(y, fit.predict(changed), sample_weight=weights) - original))
        scores.append({'date': day, 'value': float(np.mean(trials))})
    return scores


def importance(fit, encoding, holdouts, groups, values, correlated):
    def details(keys):
        folds = permutation(fit, encoding, holdouts, keys)
        estimates = [item['value'] for item in folds]
        return {'value': float(np.mean(estimates)) if estimates else None,
                'low': min(estimates, default=None), 'high': max(estimates, default=None), 'folds': folds}

    columns = [{'key': name, 'meanAbsShap': float(np.mean(np.abs(values[:, i]))), **details([name])}
               for i, name in enumerate(groups)]
    return sorted(columns, key=lambda row: row['value'] if row['value'] is not None else -np.inf, reverse=True), [
        {'keys': keys, **details(keys)} for keys in correlated]


def temporal_group_importance(grouped, prior, selection, model, weighted):
    if len(prior) < MIN_TRAIN_DATES + MARKET_DATES:
        return None
    earlier, hold_days = prior[:-MARKET_DATES], prior[-MARKET_DATES:]
    unit_train = training_cohort(grouped, earlier, weighted)
    weights = row_weights(unit_train, weighted)
    if len(unit_train) < MIN_TRAIN_ROWS or effective_rows(len(unit_train), weights) < MIN_CONTROL_ROWS:
        return None
    # Fit and select on data strictly earlier than this separate diagnostic holdout.
    features, kinds, _ = pick_features(selection[0], unit_train, *selection[1:])
    encoder = Encoding(unit_train, features, kinds)
    used = [key for key in encoder.indices if all(len({row['values'][key] for row in grouped[day]}) <= 1 for day in earlier)]
    if not used:
        return None
    folds = training_folds(grouped, earlier, *selection, weighted=weighted)
    model_name = choose(folds)
    fit = fit_selected(model_name, folds, encoder.transform(unit_train), target(unit_train), weights)
    indices = np.concatenate([encoder.indices[key] for key in used])
    tests = [(encoder.transform(grouped[day]), target(grouped[day]), row_weights(grouped[day], weighted)) for day in hold_days]
    if any(not np.all(x[:, indices] == x[0, indices]) or effective_rows(len(y), w) < MIN_CONTROL_ROWS for x, y, w in tests):
        return None
    all_blocks = np.array([x[0, indices] for x, _, _ in tests])
    original = np.mean([mean_absolute_error(y, fit.predict(x), sample_weight=w) for x, y, w in tests])
    rng = np.random.default_rng(SEED)
    results = []
    for _ in range(16):
        trial = []
        shift = rng.permutation(len(tests))
        for i, (x, y, w) in enumerate(tests):
            changed = x.copy()
            changed[:, indices] = all_blocks[shift[i]]
            trial.append(mean_absolute_error(y, fit.predict(changed), sample_weight=w))
        results.append(float(np.mean(trial) - original))
    return {'keys': used, 'dates': hold_days, 'value': float(np.mean(results)), 'low': min(results), 'high': max(results),
            'trainedThrough': earlier[-1], 'model': MODELS[model_name],
            'mainModel': MODELS[model]}


def interaction_matrix(fit, encoding, encoded):
    groups, projection = group_projection(encoding)
    raw = np.asarray(fit.tree().shap_interaction_values(encoded))
    expected = float(np.ravel(fit.tree().expected_value)[0])
    prediction = fit.predict(encoded)
    if not np.allclose(raw.sum(axis=(1, 2)), prediction - expected, rtol=1e-6,
                       atol=max(1e-8, np.max(abs(prediction)) * 1e-10)):
        raise ValueError('Матрица взаимодействий не сходится с предсказанием модели.')
    return {name: i for i, name in enumerate(groups)}, np.einsum('if,nij,jg->nfg', projection, raw, projection, optimize=True), prediction


def additive_validation(encoder, x_train, y_train, predictions, weights):
    continuous = [indices[0] for indices in encoder.indices.values() if len(indices) == 1
                  and np.all(np.diff(np.quantile(x_train[:, indices[0]], np.linspace(0, 1, 5))) > 0)]
    spline = SplineTransformer(n_knots=5, degree=2, knots='quantile', extrapolation='linear', include_bias=False)
    transform = ColumnTransformer([('splines', spline, continuous)], remainder='passthrough')
    additive = make_pipeline(transform, StandardScaler(), Ridge(alpha=1.0)).fit(
        x_train, y_train, standardscaler__sample_weight=weights, ridge__sample_weight=weights)
    return [{'date': day, 'additiveMae': float(mean_absolute_error(y, additive.predict(x), sample_weight=w)),
             'treeMae': float(mean_absolute_error(y, prediction, sample_weight=w))}
            for day, x, y, prediction, w in predictions]


def interaction_results(fit, encoding, first, last, kinds, fitted, scale, shared, dependent_pairs, generalizes, beats_additive):
    groups = list(encoding.indices)
    if fit.name not in ('forest', 'extra') or len(groups) < 2:
        return []
    rng = np.random.default_rng(SEED)
    size = len(last)
    # Bound the two encoded p×p tensors, including when many features are categorical.
    width = max([encoding.width, *(other.width for _, _, other in fitted)])
    limit = min(size, INTERACTION_MAX, max(8, 800_000 // (2 * width ** 2)))
    take = np.sort(rng.choice(size, limit, replace=False))
    observed = [last[index] for index in take]
    paired = [first[index] for index in take] + observed
    _, values, prediction = interaction_matrix(fit, encoding, encoding.transform(paired))
    expected = target(paired)
    errors = abs(prediction - expected)
    refits = []
    refit_limit = min(limit, max(24, 2 * INTERACTION_MAX // max(1, len(fitted))))
    refit_take = np.sort(rng.choice(limit, refit_limit, replace=False)) if refit_limit < limit else np.arange(limit)
    refit_rows = [paired[i] for i in refit_take] + [paired[limit + i] for i in refit_take]
    for seed, other, encoder in fitted:
        lookup, matrix, _ = interaction_matrix(other, encoder, encoder.transform(refit_rows))
        refits.append((seed, lookup, matrix))
    boot = rng.integers(0, limit, size=(100, limit))
    strength_floor = max(1e-9, .02 * scale)
    details = []
    for i, j in combinations(range(len(groups)), 2):
        a, b = groups[i], groups[j]
        initial, final = values[:limit, i, j] * 2, values[limit:, i, j] * 2
        change = final - initial
        low, high = np.quantile(np.mean(np.abs(final[boot]), axis=1), [.1, .9])
        delta_low, delta_high = np.quantile(np.mean(change[boot], axis=1), [.1, .9])
        losses_without = abs(prediction - np.concatenate((initial, final)) - expected)
        gain = losses_without - errors
        paired_gain = (gain[:limit] + gain[limit:]) / 2
        gain_low, gain_high = np.quantile(np.mean(paired_gain[boot], axis=1), [.1, .9])
        predicts_better = bool(gain_low > 0 and min(gain[:limit].mean(), gain[limit:].mean()) > 0)
        strength = float(np.mean(np.abs(final)))
        delta = float(np.mean(change))
        measured = []
        for seed, lookup, matrix in refits:
            if a in lookup and b in lookup:
                pair = 2 * matrix[:, lookup[a], lookup[b]]
                measured.append({'seed': seed, 'strength': float(np.mean(np.abs(pair[refit_limit:]))),
                                 'change': float(np.mean(pair[refit_limit:] - pair[:refit_limit]))})
        refit_strength = float(np.mean(np.abs(final[refit_take])))
        refit_agreement = (len(measured) >= 2 and len(measured) == len(fitted)
                           and all(max(strength_floor, refit_strength / 2) <= row['strength'] <= refit_strength * 2
                                   for row in measured))
        checks = {'support': limit >= 24, 'material': bool(low >= strength_floor), 'refits': refit_agreement,
                  'independentVariation': not (a in shared or b in shared or frozenset((a, b)) in dependent_pairs),
                  'holdout': generalizes, 'predictiveSignal': predicts_better, 'beatsAdditive': beats_additive}
        stable = all(checks.values())
        change_stable = stable and bool(delta_low > 0 or delta_high < 0) and np.sign(change[refit_take].mean()) == np.sign(delta) and all(
            np.sign(row['change']) == np.sign(delta) for row in measured)
        details.append({'a': a, 'b': b, 'strength': strength, 'strengthBefore': float(np.mean(np.abs(initial))),
                        'change': delta, 'changeInStrength': float(np.mean(np.abs(final)) - np.mean(np.abs(initial))),
                        'rows': limit, 'population': size, 'estimated': limit != size, 'low': float(low), 'high': float(high),
                        'stable': stable, 'changeStable': bool(change_stable), 'checks': checks, 'refits': measured,
                        'refitRows': refit_limit,
                        'changeLow': float(delta_low), 'changeHigh': float(delta_high), 'strengthFloor': strength_floor,
                        'holdoutGain': float(paired_gain.mean()), 'holdoutGainInterval': [float(gain_low), float(gain_high)],
                        'portfolioChange': None if limit != size else fsum(change), '_values': (initial, final)})
    details.sort(key=lambda row: row['strength'], reverse=True)
    for i, item in enumerate(details):
        first, final = item.pop('_values')
        item['profile'] = interaction_plot(final, observed, item['a'], item['b'], kinds)
        if i < 12:
            item['local'] = [{'id': row['id'], 'before': float(old), 'after': float(new), 'change': float(new - old)}
                             for row, old, new in zip(observed, first, final, strict=True)]
    return details


def change_rows(values, multipliers=None):
    size = len(values) // 2
    change = values[size:] - values[:size]
    if multipliers is None:
        return change
    return change * (multipliers[:, None] if change.ndim == 2 else multipliers)


def stability_checks(training, first, last, features, kinds, model, reference, *, keep_models=False, multipliers=None,
                     weighted=False):
    rng = np.random.default_rng(SEED + 1)
    ids = sorted({row['id'] for row in training})
    names = list(reference)
    reference_ranks = average_ranks([abs(reference[key]) for key in names])
    results, rankings, fitted, seeds = defaultdict(list), [], [], []
    planned = diagnostic_refit_count() if keep_models else 2
    for seed in (173, 941, 2053, 4289, 6791, 10111, 13217, 16267)[:planned]:
        kept = set(rng.choice(ids, max(1, int(.8 * len(ids))), replace=False))
        subset = [row for row in training if row['id'] in kept]
        encoder = Encoding(subset, features, kinds)
        if not encoder.width:
            continue
        seeds.append(seed)
        groups, projection = group_projection(encoder)
        fit = Fit(model.name, encoder.transform(subset), target(subset), seed, model.variant, row_weights(subset, weighted))
        if keep_models:
            fitted.append((seed, fit, encoder))
        values = fit.contributions(encoder.transform(first + last)) @ projection
        vals = dict(zip(groups, change_rows(values, multipliers).sum(axis=0)))
        current_ranks = average_ranks([abs(vals.get(key, 0)) for key in names])
        score = 1. if len(names) == 1 else None
        if np.ptp(reference_ranks) and np.ptp(current_ranks):
            score = float(np.corrcoef(reference_ranks, current_ranks)[0, 1])
        rankings.append(score)
        for key in names:
            results[key].append(float(vals.get(key, 0)))
    return results, {'refits': len(rankings), 'plannedRefits': planned, 'rankCorrelations': rankings,
                     'mode': 'deep' if keep_models else 'quick', 'trainingIdFraction': .8, 'seeds': seeds}, fitted


def importance_rank(importance_rows, before, after):
    by_date = {day: {} for day in (before, after)}
    for row in importance_rows:
        for point in row['folds']:
            by_date[point['date']][row['key']] = point['value']
    left, right = by_date[before], by_date[after]
    keys = sorted(left.keys() & right.keys())
    if len(keys) < 3:
        return {'features': keys, 'spearman': None}

    ranks = [average_ranks([values[key] for key in keys]) for values in (left, right)]
    score = float(np.corrcoef(*ranks)[0, 1]) if all(np.ptp(row) for row in ranks) else None
    return {'features': keys, 'spearman': score}


def drift(training, grouped, days, keys, kinds):
    def values(rows, key, numeric):
        raw = (row['values'][key] for row in rows)
        if numeric:
            return np.sort([value for text in raw if (value := number(text)) is not None])
        return Counter(None if text.lower() in NULL else text for text in raw)

    result = []
    for name in keys:
        numeric = kinds[name] == 'numeric'
        first = values(training, name, numeric)
        median = np.median(first) if numeric and len(first) else None
        spread = np.diff(np.quantile(first, [.25, .75]))[0] if median is not None else 0
        for day in days:
            testing = grouped[day]
            last = values(testing, name, numeric)
            measure = 'total_variation'
            threshold = .25
            if not numeric:
                score = sum(abs(first[key] / len(training) - last[key] / len(testing))
                            for key in first.keys() | last.keys()) / 2
            else:
                missing = abs(len(first) / len(training) - len(last) / len(testing))
                if missing >= .20:
                    measure, score = 'missing_share', missing
                    threshold = .20
                elif not len(first) or not len(last):
                    continue
                elif spread > 0 and (shift := abs(float(np.median(last) - median)) / spread) >= 1:
                    measure, score = 'median_per_iqr', shift
                    threshold = 1.
                else:
                    # The empirical CDF difference is monotone between test jumps.
                    measure = 'cdf_gap'
                    score = max(np.max(abs(np.searchsorted(first, last, side=side) / len(first)
                                           - np.searchsorted(last, last, side=side) / len(last)))
                                for side in ('left', 'right'))
            if score >= threshold:
                result.append({'key': name, 'measure': measure, 'value': float(score), 'date': day})
    return sorted(result, key=lambda row: row['date'])


def comparison_intervals(fit, encoder, grouped, days, aggregation, totals):
    """Score nearby changes with the same model on dates excluded from fitting and selection."""
    intervals = []
    cohort = None
    for day in days:
        rows = grouped[day]
        next_cohort = {row['id']: (row, prediction)
                       for row, prediction in zip(rows, fit.predict(encoder.transform(rows)), strict=True)}
        if cohort is not None:
            common = sorted(cohort.keys() & next_cohort.keys())
            actual = predicted = None
            if totals[prior].usable and totals[day].usable:
                bridge = aggregation.bridge(totals[prior], totals[day],
                                            [cohort[key][0] for key in common], [next_cohort[key][0] for key in common],
                                            [next_cohort[key][0] for key in sorted(next_cohort.keys() - cohort.keys())],
                                            [cohort[key][0] for key in sorted(cohort.keys() - next_cohort.keys())])
                actual = bridge.observed
                changes = [next_cohort[key][1] - cohort[key][1] for key in common]
                predicted = fsum(changes) if bridge.multipliers is None else fsum(
                    weight * value for weight, value in zip(bridge.multipliers, changes, strict=True))
            intervals.append({'before': prior, 'after': day, 'matched': len(common),
                              'observedMatchedChange': actual, 'modelChange': predicted,
                              'residual': actual - predicted if actual is not None else None})
        cohort, prior = next_cohort, day
    return intervals


def parameter_sensitivity(fit, folds, x_train, y_train, encoded, leading, groups, projection, model_change,
                          limit, resolution, multipliers, weights):
    alternatives = list(VARIANTS[fit.name].keys() - {fit.variant})
    if not folds or not alternatives:
        return None
    variant = alternatives[0]
    other = Fit(fit.name, x_train, y_train, SEED, variant, weights)
    prediction = other.predict(encoded)
    change = fsum(change_rows(prediction, multipliers))
    values = other.contributions(encoded) @ projection
    effects = dict(zip(groups, np.sum(change_rows(values, multipliers), axis=0), strict=True))
    selection_mae = fsum(row['variants'][fit.name][variant]['mae'] for row in folds) / len(folds)
    reference_mae = fsum(row[fit.name] for row in folds) / len(folds)
    competitive = selection_mae <= 1.10 * reference_mae + ulp(reference_mae)
    signs = {item['key']: bool(np.sign(effects[item['key']]) == np.sign(item['value'])) for item in leading}
    within_tolerance = abs(change - model_change) <= max(resolution, limit * abs(model_change))
    return {'variant': variant, 'parameters': other.model.get_params(), 'selectionMae': selection_mae,
            'referenceMae': reference_mae, 'competitive': competitive, 'modelChange': change,
            'signMatches': signs, 'withinTolerance': within_tolerance}


def analyze(panel, settings, *, protected=(), preferred=(), diagnostics=True, selection_folds=None):
    aggregation = Aggregation.read(panel, settings)
    unit = settings.get('unit', '')
    if not isinstance(unit, str) or len(unit) > 20 or any(ord(char) < 32 for char in unit):
        raise ValueError('Единица измерения должна содержать до 20 символов.')
    rows, dates = resolve_rows(panel, settings)
    aggregation.prepare(rows, settings['target'])
    if len(dates) < 2:
        raise ValueError('Для изменения нужны снимки хотя бы на две даты.')
    before, after = settings.get('before') or dates[-2], settings.get('after') or dates[-1]
    if before not in dates or after not in dates or before >= after:
        raise ValueError('Выберите две отчётные даты в хронологическом порядке.')
    columns = [col.name for col in panel.columns if not preferred or col.name in preferred]
    all_columns = {col.name for col in panel.columns}
    excluded = {settings['dateColumn'], settings['idColumn'], settings['target'], *protected}
    if aggregation.column:
        excluded.add(aggregation.column)
    selected = feature_strings(settings['features']) if settings.get('features') is not None else None
    forbidden = feature_strings(settings.get('forbidden', []))
    if (selected is not None and selected - all_columns) or forbidden - all_columns:
        raise ValueError('В настройках есть неизвестная колонка.')
    grouped = defaultdict(list)
    for row in rows:
        grouped[row['date']].append(row)
    weighted = aggregation.weighted
    older = [day for day in dates if day < before and
             (not weighted or any(row['denominatorValue'] > 0 for row in grouped[day]))]
    training = training_cohort(grouped, older, weighted)
    weights = row_weights(training, weighted)
    effective_training = effective_rows(len(training), weights)
    features, kinds, audit = pick_features(columns, training, excluded, selected, forbidden)
    table0, table1 = ({row['id']: row for row in grouped[day]} for day in (before, after))
    common = sorted(table0.keys() & table1.keys())
    first, last = ([table[key] for key in common] for table in (table0, table1))
    totals = {day: aggregation.totals(grouped[day]) for day in dates}
    stable_days = [day for day in dates if before <= day <= after]
    added = [table1[key] for key in sorted(table1.keys() - table0.keys())]
    removed = [table0[key] for key in sorted(table0.keys() - table1.keys())]
    bridge = aggregation.bridge(totals[before], totals[after], first, last, added, removed)
    observed, change = bridge.observed, bridge.change
    multipliers = np.asarray(bridge.multipliers) if bridge.multipliers is not None else None
    unit = '%' if aggregation.kind == 'share' else unit.strip()
    model_level_unit = '' if aggregation.kind in ('ratio', 'share') else unit
    model_unit = 'п. п.' if model_level_unit == '%' else model_level_unit
    resolution = max(.01 if unit in ('₽', 'RUB') else 0., 8 * ulp(max(abs(bridge.start), abs(bridge.end))))
    available = [item['name'] for item in audit if item['eligible']]
    profile = {**panel.profile(), 'dates': dates, 'distinctIds': len({row['id'] for row in rows}), 'features': available}
    warnings = []
    limitations = ['Вклады описывают связи модели. Для вывода о причинах нужен отдельный эксперимент.',
                   'Вклады one-hot столбцов складываются по исходному полю. Это агрегация кодированных вкладов.',
                   'Отсутствующий ID трактуется как выбытие. Проверьте полноту снимков.']
    result = {
        'before': before, 'after': after, 'target': settings['target'], 'mode': 'ml', 'unit': unit,
        'method': 'matched-model-attribution-v2' if bridge.detail is None else 'matched-quotient-attribution-v1',
        'start': bridge.start, 'end': bridge.end, 'change': change,
        'matched': len(common), 'added': len(added), 'removed': len(removed),
        'additions': bridge.additions, 'exclusions': bridge.exclusions,
        'residual': observed, 'observedMatchedChange': observed, 'modelChange': None, 'numericalGap': None,
        'status': 'insufficient', 'reliable': False, 'factors': [], 'interactions': [], 'importance': [], 'effects': [], 'quality': [],
        'trainingDates': older, 'trainingRows': len(training), 'warnings': warnings, 'profile': profile, 'limitations': limitations,
        'validationLoss': 'weighted_mae' if weighted else 'mae',
        'availableFeatures': available, 'selectedFeatures': features, 'featureAudit': audit, 'diagnosticsReady': diagnostics,
        'timeline': [{'date': day, 'value': represent(aggregation.value(total)) if total.usable else None,
                      'count': len(grouped[day])} for day, total in totals.items()],
    }
    if bridge.decimal is not None:
        result['decimal'] = bridge.decimal
    if unit == '%':
        result['changeUnit'] = 'п. п.'
    if model_level_unit != unit or model_unit != unit:
        result.update(modelUnit=model_unit, modelLevelUnit=model_level_unit)
    if bridge.detail:
        signs = {totals[day].denominator > 0 for day in stable_days if totals[day].usable}
        bridge.detail['denominatorSignChanged'] = len(signs) > 1
        result.update(aggregation=aggregation.kind, aggregationDetail=bridge.detail, decimal=bridge.detail['decimal'],
                      structuralEffects=list(bridge.structural), modelUnit=model_unit)
        if bridge.detail['denominatorSignChanged']:
            warnings.append('Суммарный знаменатель менял знак внутри периода. Вклады чувствительны к выбору дат.')
        if any(not total.usable for total in totals.values()):
            warnings.append('На отдельных датах суммарный знаменатель непригоден для деления. В динамике оставлены пропуски.')
        if abs(bridge.detail['representationGap']) > max(resolution, abs(change) * 1e-10):
            warnings.append('Компенсация между крупными компонентами снижает точность отображения вкладов.')
    if weighted:
        result['trainingEffectiveRows'] = effective_training
        limitations.append('MAE, RMSE и смещение учитывают веса выбранной колонки. Парные показатели TreeSHAP усредняются с равными весами. Модели и MAE в проверке троек используют равные веса строк.')
        if effective_training < MIN_CONTROL_ROWS:
            warnings.append('Для обучения недостаточно эффективных наблюдений с учётом весов.')
            return result
    if len(older) < MIN_TRAIN_DATES or len(training) < MIN_TRAIN_ROWS or len(common) < 8 or not features:
        warnings.append('Для оценки вкладов нужны две даты до начала сравнения, 40 обучающих строк, 8 общих ID и изменчивые признаки.')
        return result
    encoder = Encoding(training, features, kinds)
    if not encoder.width:
        warnings.append('Признаки постоянны в периоде обучения.')
        return result
    groups, projection = group_projection(encoder)
    x_train, y_train = encoder.transform(training), target(training)
    quality = (training_folds(grouped, older, columns, excluded, selected, forbidden, weighted=weighted)
               if selection_folds is None else selection_folds)
    selected_model = choose(quality)
    fit = fit_selected(selected_model, quality, x_train, y_train, weights)
    encoded = encoder.transform(first + last)
    size = len(first)
    pred = fit.predict(encoded)
    values = fit.contributions(encoded) @ projection
    changes = change_rows(values, multipliers)
    contributions = [fsum(column) for column in changes.T]
    model_change = fsum(change_rows(pred, multipliers))
    numerical_gap = model_change - fsum(contributions)
    tolerance = max(.0001, abs(model_change) * 1e-8, max(abs(bridge.start), abs(bridge.end)) * 1e-13)
    if abs(numerical_gap) > tolerance:
        raise ValueError('Вклады модели не сходятся с изменением её предсказания.')
    rng = np.random.default_rng(SEED)
    samples = np.array([changes[rng.integers(0, size, size=size)].sum(axis=0) for _ in range(100)])
    low, high = np.quantile(samples, [.1, .9], axis=0)
    by_date = [{row['name']: row for row in distribution(cohort, groups, kinds)} for cohort in (first, last)]
    factors = sorted([
        {'key': name, 'value': float(contributions[i]), 'low': float(low[i]), 'high': float(high[i]),
         'before': by_date[0][name], 'after': by_date[1][name],
         'signStability': float(np.mean(np.sign(samples[:, i]) == np.sign(contributions[i])))}
        for i, name in enumerate(groups)
    ], key=lambda item: abs(item['value']), reverse=True)
    median = float(np.median(y_train)) if weights is None else float(
        DummyRegressor(strategy='median').fit(x_train, y_train, sample_weight=weights).constant_[0, 0])
    validation_periods, predictions = validate_periods(fit, encoder, grouped, stable_days, median, (before, after),
                                                     aggregation, totals)
    validations = [validation_periods[0], validation_periods[-1]]
    aggregate_error = float(validations[1]['aggregateError'] - validations[0]['aggregateError'])
    residual = observed - model_change
    residual_limit = ratio_limit('SPECTRUM_RESIDUAL_LIMIT', .35)
    rank_limit = ratio_limit('SPECTRUM_RANK_LIMIT', .5)
    sign_limit = ratio_limit('SPECTRUM_SIGN_LIMIT', .7)
    residual_ratio = abs(residual) / max(resolution, abs(observed))
    if not isfinite(residual_ratio):
        residual_ratio = None
    residual_valid = abs(residual) <= max(resolution, residual_limit * abs(observed))
    if not residual_valid:
        warnings.append('Необъяснённый остаток велик относительно изменения по общим наблюдениям.')
    enough_folds = len(quality) >= 2
    failed_dates = [row['date'] for row in validation_periods if row['beatsMedian'] is False]
    beats_median = selected_model != 'median' and not failed_dates
    controls_ready = all(row['controlSupported'] for row in validation_periods)
    aggregate_valid = abs(aggregate_error) <= max(resolution, abs(change) * residual_limit)
    if not enough_folds:
        warnings.append('До начала сравнения мало независимых проверочных дат для выбора модели.')
    if not beats_median:
        examples = ', '.join(failed_dates[:3])
        more = f' и ещё {len(failed_dates) - 3}' if len(failed_dates) > 3 else ''
        if failed_dates:
            warnings.append(f'Модель не обошла медианный ориентир на контрольных датах {examples}{more}. Связи требуют проверки.')
        else:
            warnings.append('Для расчёта выбрана медианная модель. Связи требуют проверки.')
    if any(not row['controlSupported'] for row in validation_periods):
        warnings.append('На отдельных датах эффективный размер выборки с учётом весов меньше восьми. Оценки справочные.'
                        if weighted else 'На части контрольных дат меньше восьми наблюдений. Их MAE показана справочно.')
    if not aggregate_valid:
        warnings.append('Ошибка изменения портфельного агрегата выше порога. Проверьте выводы по нему.')
    drift_rows = drift(training, grouped, [row['date'] for row in validation_periods if row['controlSupported']], groups, kinds)
    if drift_rows:
        warnings.append('На датах сравнения распределение части признаков отличается от обучения.')
    correlated = correlation_groups(x_train, encoder, kinds)
    if correlated:
        warnings.append('Коррелирующие признаки могут делить вклад. Доступна совместная перестановка группы.')
    date_constant = [name for name in groups if all(len({row['values'][name] for row in grouped[day]}) <= 1 for day in older)]
    if date_constant:
        limitations.append(f'Для общих признаков даты число независимых наблюдений равно {len(older)}. '
                           'Перестановка внутри даты для них не применяется.')
        if len(older) < MARKET_DATES:
            warnings.append('Рыночные признаки имеют мало независимых обучающих дат. Используйте расчётный эффект кривой для PV.')
    refits, stability, fitted = stability_checks(training, first, last, groups, kinds, fit,
                                                {item['key']: item['value'] for item in factors}, keep_models=diagnostics,
                                                **({'weighted': True} if weighted else {}),
                                                **({'multipliers': multipliers} if multipliers is not None else {}))
    for item in factors:
        item['refits'] = refits[item['key']]
        item['refitSignMatches'] = sum(1 for value in item['refits'] if np.sign(value) == np.sign(item['value']))
        if item['refits']:
            item['refitRange'] = [min(item['refits']), max(item['refits'])]
            difference = max(abs(value - item['value']) for value in item['refits'])
            relative = difference / max(resolution, abs(item['value']))
            item['refitMagnitudeDeviation'] = relative if isfinite(relative) else None
    stable_rank = bool(stability['rankCorrelations']) and all(score is not None and score >= rank_limit
                                                            for score in stability['rankCorrelations'])
    leading_scale = max(abs(model_change), abs(factors[0]['value']), resolution)
    leading = [item for item in factors[:2] if abs(item['value']) > .05 * leading_scale]
    stable_sign = all(item['signStability'] >= sign_limit
                      and (not item['refits'] or item['refitSignMatches'] / len(item['refits']) >= sign_limit)
                      for item in leading)
    if not (stable_rank and stable_sign):
        warnings.append('Лидирующие вклады чувствительны к подвыборке или переобучению.')
    complete_refits = stability['refits'] == stability.get('plannedRefits', 2)
    stable_magnitude = complete_refits and all(item['refits'] and
        max(abs(value - item['value']) for value in item['refits']) <= max(resolution, REFIT_MAGNITUDE_LIMIT * abs(item['value']))
        for item in leading)
    if not stable_magnitude:
        warnings.append('Величина ведущих вкладов меняется больше чем на половину исходной оценки при переобучении, либо часть проверок недоступна.')
    sensitivity = parameter_sensitivity(fit, quality, x_train, y_train, encoded, leading, groups, projection,
                                        model_change, residual_limit, resolution, multipliers, weights)
    insensitive = (not sensitivity or not sensitivity['competitive'] or
                   (sensitivity['withinTolerance'] and all(sensitivity['signMatches'].values())))
    if not insensitive:
        warnings.append('Сопоставимая настройка модели меняет знаки ведущих вкладов или существенно меняет модельное изменение.')
    intervals = comparison_intervals(fit, encoder, grouped, stable_days[-6:], aggregation, totals)
    stability.update(parameterSensitivity=sensitivity, comparisonIntervals=intervals,
                     trainMae=float(mean_absolute_error(y_train, fit.predict(x_train), sample_weight=weights)))
    trained_model = {'key': selected_model, 'name': MODELS[selected_model], 'seed': SEED, 'variant': fit.variant,
                     'parameters': fit.model.get_params(), 'versions': MODEL_VERSIONS,
                     'features': groups, 'trainedThrough': older[-1], 'trainingDates': older, 'trainingRows': len(training)}
    criteria = {'selectionFolds': enough_folds, 'beatsMedianOnComparisonDates': beats_median,
                'sufficientControlSupport': controls_ready,
                'aggregateChangeWithinLimit': aggregate_valid, 'residualWithinLimit': residual_valid,
                'stableRank': stable_rank, 'stableSign': stable_sign, 'stableMagnitude': stable_magnitude,
                'noMajorDrift': not drift_rows,
                'sufficientSharedFactorDates': not date_constant or len(older) >= MARKET_DATES,
                'noCorrelatedFeatureGroups': not correlated, 'parameterSensitivity': insensitive}
    if bridge.detail:
        criteria['denominatorConsistent'] = not bridge.detail['denominatorSignChanged'] and all(
            totals[day].usable for day in stable_days)
        criteria['aggregationPrecision'] = abs(bridge.detail['representationGap']) <= max(resolution, abs(change) * 1e-10)
    reliable = all(criteria.values())
    result.update(factors=factors, modelChange=model_change, numericalGap=numerical_gap, residual=residual,
                  quality=quality, validation=validations, validationPeriods=validation_periods,
                  baselineReference=median,
                  selectionVersion=SELECTION_VERSION, selectionReused=selection_folds is not None,
                  baselineFailedDates=failed_dates, aggregateChangeError=aggregate_error, model=trained_model,
                  stability=stability, residualRatio=residual_ratio, residualLimit=residual_limit,
                  reliabilityThresholds={'residualAndAggregate': residual_limit, 'rank': rank_limit,
                                         'sign': sign_limit, 'magnitude': REFIT_MAGNITUDE_LIMIT, 'absoluteResolution': resolution},
                  drift=drift_rows, correlated=correlated, dateConstant=date_constant,
                  status='stable' if reliable else 'caution', reliable=reliable, criteria=criteria)
    if diagnostics:
        importance_rows, group_scores = importance(fit, encoder, predictions, groups, values[size:], correlated)
        stability['importanceAcrossDates'] = importance_rank(importance_rows, before, after)
        scale = float(np.std(y_train))
        max_effect_sample = min(600, size)
        take = np.sort(rng.choice(size, max_effect_sample, replace=False))
        sample = [last[index] for index in take]
        contributions_at_end = values[size:][take]
        effects = [effect_curve(fit, encoder, item, sample, contributions_at_end, groups, scale, SEED) for item in factors]
        generalizes = enough_folds and beats_median and controls_ready and criteria.get('denominatorConsistent', True)
        dependent_pairs = {frozenset(pair) for group in correlated for pair in combinations(group, 2)}
        for effect in effects:
            if effect['kind'] != 'numeric':
                continue
            key = effect['key']
            effect['plots'] = response_plots(fit, encoder, x_train, sample, contributions_at_end,
                                             groups, key, key in date_constant, SEED)
            effect['refitShapes'] = [{'seed': seed, 'shape': shape, 'label': SHAPES[shape]}
                                     for seed, other, encoding in fitted
                                     for shape in (sampled_shape(other, encoding, key, sample, scale),)]
            dependent_pairs.update(frozenset((key, other)) for other in effect['plots'].get('dependencies', []))
            confirmed = (effect['shape'] != 'unconfirmed' and generalizes and key not in date_constant
                         and effect['support'] >= .75 * max(1, effect['observedRows'])
                         and complete_refits and len(effect['refitShapes']) == stability['refits']
                         and all(item['shape'] == effect['shape'] for item in effect['refitShapes']))
            effect['confirmed'] = confirmed
        additive = additive_validation(encoder, x_train, y_train, predictions, weights) if fit.name in ('forest', 'extra') and len(groups) > 1 else []
        beats_additive = bool(additive) and all(row['treeMae'] < row['additiveMae'] for row in additive)
        stability['additiveReference'] = additive
        pairs = interaction_results(fit, encoder, first, last, kinds, fitted, scale,
                                    date_constant, dependent_pairs, generalizes, beats_additive)
        if bridge.detail:
            for pair in pairs:
                pair['portfolioChange'] = None
        result.update(importance=importance_rows, groupedImportance=group_scores,
                      marketImportance=temporal_group_importance(grouped, older, (columns, excluded, selected, forbidden),
                                                                 selected_model, weighted) if date_constant else None,
                      interactions=pairs, higherOrder=research(encoder, training, x_train, y_train,
                          [(day, grouped[day]) for day in stable_days],
                          [name for name in groups if kinds[name] == 'numeric'], date_constant, fit, SEED),
                      effects=effects)
    return result
