"""Bounded effect diagnostics on observed support."""

from collections import Counter, defaultdict

import numpy as np

from .panel import number

SHAPES = {
    'linear': 'Приблизительно линейная', 'threshold': 'Пороговая', 'saturation': 'С насыщением',
    'u': 'U-образная', 'inverted_u': 'Перевёрнутая U-образная', 'regimes': 'Разные режимы наклона',
    'nonmonotonic': 'Немонотонная', 'unconfirmed': 'Тип зависимости не подтверждён',
}


def form(x, y, support, scale):
    if len(x) < 5 or np.ptp(x) <= 0 or np.ptp(y) < max(1e-9, scale * 0.06):
        return 'unconfirmed', None
    x = (x - x[0]) / np.ptp(x)
    y = (y - y[0]) / np.ptp(y)
    w = np.sqrt(support / np.sum(support))

    def fit(matrix):
        coefficients = np.linalg.lstsq(matrix * w[:, None], y * w, rcond=None)[0]
        return coefficients, float(np.linalg.norm((matrix @ coefficients - y) * w))

    linear = np.column_stack([np.ones(len(x)), x])
    _, linear_error = fit(linear)
    best = min(((*fit(np.column_stack([linear, np.maximum(0, x - x[at])])), at)
                for at in range(1, len(x) - 1)), key=lambda row: row[1])
    coefficients, error, at = best
    quadratic, quadratic_error = fit(np.column_stack([linear, x ** 2]))
    if abs(quadratic[2]) > 1e-9 and quadratic_error < min(.7 * linear_error, .9 * error):
        vertex = -quadratic[1] / (2 * quadratic[2])
        if .15 < vertex < .85 and abs(quadratic[2]) * min(vertex, 1 - vertex) ** 2 >= .075:
            return ('u' if quadratic[2] > 0 else 'inverted_u'), int(np.argmin(abs(x - vertex)))
    if linear_error < 0.025 or error > linear_error * 0.7:
        swings = np.diff(y)
        if linear_error > 0.12 and np.any(swings > .18) and np.any(swings < -.18):
            return 'nonmonotonic', None
        return ('linear' if linear_error < 0.16 else 'unconfirmed'), None
    first, second = coefficients[1], sum(coefficients[1:])
    left, right = first * x[at], second * (1 - x[at])
    if left < -.17 and right > .17:
        return 'u', at
    if left > .17 and right < -.17:
        return 'inverted_u', at
    if abs(first) < .35 * abs(second) and abs(right) > .4:
        return 'threshold', at
    if abs(second) < .5 * abs(first) and abs(left) > .4:
        return 'saturation', at
    if min(abs(left), abs(right)) >= .12 and abs(first - second) >= .4 * max(abs(first), abs(second)):
        return 'regimes', at
    return ('linear' if linear_error < .085 else 'unconfirmed'), None


def center(values, support):
    middle = np.cumsum(values) - values / 2
    return middle - np.average(middle, weights=support)


def ale_intervals(model, data, column):
    values = data[:, column]
    edges = np.unique(np.quantile(values, np.linspace(0, 1, min(13, len(values) // 8 + 1))))
    bins = np.searchsorted(edges[1:-1], values, side='left')
    diffs, bounds = [], []
    for i, (lo, hi) in enumerate(zip(edges[:-1], edges[1:])):
        current = data[bins == i]
        if len(current) < 5:
            continue
        at_lo, at_hi = current.copy(), current.copy()
        at_lo[:, column], at_hi[:, column] = lo, hi
        diffs.append(model.predict(at_hi) - model.predict(at_lo))
        bounds.append((lo, hi))
    return edges, bounds, diffs


def on_training_support(encoding, name, sample):
    low, high = encoding.bounds[name]
    return [i for i, row in enumerate(sample) if (value := number(row['values'][name])) is not None
            and low <= value <= high]


def effect_curve(model, encoding, feature, sample, attributed, groups, scale, seed):
    name = feature['key']
    points = []
    column = encoding.indices[name][0]
    _, _, levels = next(spec for spec in encoding.specs if spec[0] == name)
    result = {'key': name, 'kind': 'numeric' if levels is None else 'category', 'points': points,
              'shape': 'unconfirmed', 'shapeLabel': SHAPES['unconfirmed'], 'stability': None,
              'sampleRows': len(sample), 'support': 0}
    if levels is not None:
        groups_by_value = defaultdict(list)
        index = groups.index(name)
        for row, values in zip(sample, attributed, strict=True):
            raw = row['values'][name]
            groups_by_value[raw if raw in levels else 'Прочие / пропуски'].append(values[index])
        points.extend({'x': level, 'value': float(np.mean(values)), 'support': len(values)}
                      for level, values in groups_by_value.items() if len(values) >= 3)
        result.update(support=sum(item['support'] for item in points), shapeLabel='Средний SHAP по категориям')
        return result
    indices = on_training_support(encoding, name, sample)
    observed = sum(number(row['values'][name]) is not None for row in sample)
    result.update(observedRows=observed, outsideTrainingRows=observed - len(indices), confirmed=False)
    data = encoding.transform([sample[index] for index in indices])
    values = data[:, column]
    if len(values) < 20:
        return result
    edges, bounds, diffs = ale_intervals(model, data, column)
    if not diffs:
        return result
    support = np.array([len(values) for values in diffs])
    x = np.array([lo + (hi - lo) / 2 for lo, hi in bounds])
    y = center(np.array([np.mean(values) for values in diffs]), support)
    shape, turn = form(x, y, support, scale)
    rng = np.random.default_rng(seed)
    boot = np.array([center(np.array([np.mean(rng.choice(values, len(values))) for values in diffs]), support)
                     for _ in range(40)])
    confidence = Counter(form(x, row, support, scale)[0] for row in boot)[shape] / len(boot)
    low, high = np.quantile(boot, [.1, .9], axis=0)
    for i, (lo, hi) in enumerate(bounds):
        points.append({'x': float(x[i]), 'value': float(y[i]), 'lower': float(lo), 'upper': float(hi),
                       'support': int(support[i]), 'low': float(low[i]), 'high': float(high[i]),
                       'slope': float(np.mean(diffs[i]) / (hi - lo))})
    stable = shape != 'unconfirmed' and confidence >= .7 and all(a[1] == b[0] for a, b in zip(bounds, bounds[1:]))
    shown = shape if stable else 'unconfirmed'
    result.update(shape=shown, shapeLabel=SHAPES[shown], stability=confidence,
                  support=int(sum(support)), range=[float(edges[0]), float(edges[-1])],
                  turningRange=list(map(float, bounds[turn])) if stable and turn is not None else None)
    return result


def sampled_shape(model, encoding, name, sample, scale):
    indices = encoding.indices.get(name)
    if indices is None or len(indices) != 1:
        return 'unconfirmed'
    rows = [sample[index] for index in on_training_support(encoding, name, sample)]
    if len(rows) < 25:
        return 'unconfirmed'
    _, bounds, diffs = ale_intervals(model, encoding.transform(rows), indices[0])
    if len(diffs) < 5 or any(a[1] != b[0] for a, b in zip(bounds, bounds[1:])):
        return 'unconfirmed'
    support = np.array([len(part) for part in diffs])
    x = np.mean(bounds, axis=1)
    value = center(np.array([np.mean(part) for part in diffs]), support)
    return form(x, value, support, scale)[0]


def training_dependencies(matrix, encoding, column, name):
    """Screen correlated and nonlinearly dependent candidate controls on training rows."""
    current = matrix[:, column]
    variation = float(np.var(current))
    if not variation:
        return []
    result = []
    for other, indices in encoding.indices.items():
        if name == other:
            continue
        controls = matrix[:, indices]
        if len(indices) == 1:
            values = controls[:, 0]
            if len(set(values)) < 2:
                continue
            correlation = abs(np.corrcoef(current, values)[0, 1])
            edges = np.unique(np.quantile(values, [.2, .4, .6, .8]))
            levels = np.searchsorted(edges, values, side='right')
        else:
            correlation = 0
            levels = np.argmax(controls, axis=1)
        if correlation >= .8:
            result.append(other)
            continue
        between = sum(len(selected) * (float(np.mean(selected)) - float(np.mean(current))) ** 2
                      for level in np.unique(levels) if len(selected := current[levels == level]) >= 8)
        if between / (len(current) * variation) >= .65:
            result.append(other)
    return result
