"""Out-of-time analysis of balance transitions. No deal-level replication."""

from collections import defaultdict
from itertools import combinations
from math import fsum

import numpy as np

from .attribution import (MODEL_VERSIONS, MODELS, SEED, Encoding, Fit, additive_validation, choose,
                          correlation_groups, fit_selected, importance, interaction_matrix, metrics,
                          pick_features, target, training_folds)
from .effects import SHAPES, effect_curve, response_plots, sampled_shape
from .structure_sample import (BLOCKS, LABELS, MILLION, PRIORITY_PAIRS, history_sample, snapshot_observation,
                               synthetic_sample)
from .valuation import load_snapshot, report_date, verify_snapshot_source


def time_blocks(rows, synthetic):
    groups = defaultdict(list)
    if synthetic:
        for row in rows:
            groups[row['date']].append(row)
    else:
        # A single historical book contributes one observation per non-overlapping window.
        for indices in np.array_split(np.arange(len(rows)), BLOCKS):
            if len(indices):
                groups[rows[indices[-1]]['date']] = [rows[i] for i in indices]
    return groups


def holdouts(model, encoder, groups, days):
    results = []
    for day in days:
        x = encoder.transform(groups[day])
        results.append((day, x, target(groups[day]), model.predict(x), None))
    return results


def local_estimate(model, x, names, selected, refits):
    contributions = model.contributions(x)[0]
    predicted = float(model.predict(x)[0])
    if model.name in ('forest', 'extra'):
        baseline = float(np.ravel(model.tree().expected_value)[0])
    else:
        baseline = float(model.predict(model.center[None, :])[0])
    gap = predicted - baseline - fsum(contributions)
    if abs(gap) > max(1e-5, abs(predicted) * 1e-8):
        raise ValueError('Модельные вклады по портфелю расходятся с прогнозом.')
    scale = selected['gross'] / float(MILLION)
    repeats = np.array([other.contributions(x)[0] for other in refits])
    factors = [{'key': name, 'value': float(value * scale), 'input': float(selected['values'][name]),
                'signMatches': int(np.sum(np.sign(repeats[:, i]) == np.sign(value)))}
               for i, (name, value) in enumerate(zip(names, contributions, strict=True))]
    return {'prediction': predicted * scale, 'baseline': baseline * scale, 'gap': gap * scale,
            'residual': (selected['observed'] - predicted) * scale, 'refits': len(refits),
            'factors': sorted(factors, key=lambda item: abs(item['value']), reverse=True)}


def tree_diagnostics(fit, encoder, training, controls, sample, groups, refits, correlated):
    x, y = encoder.transform(training), target(training)
    test = encoder.transform(sample)
    contributions = fit.contributions(test)
    scale = float(np.std(y))
    effects = []
    for name in groups:
        effect = effect_curve(fit, encoder, {'key': name}, sample, contributions, groups, scale, SEED)
        effect['confirmed'] = False
        effect['plots'] = response_plots(fit, encoder, x, sample, contributions, groups, name, False, SEED)
        shapes = [sampled_shape(model, encoder, name, sample, scale) for model in refits]
        effect['refitShapes'] = [{'shape': shape, 'label': SHAPES[shape]} for shape in shapes]
        effects.append(effect)

    additive = additive_validation(encoder, x, y, controls, None)
    _, interactions, prediction = interaction_matrix(fit, encoder, test)
    repeats = [interaction_matrix(model, encoder, test)[1] for model in refits]
    errors = abs(prediction - target(sample))
    dependent = {frozenset(pair) for group in correlated for pair in combinations(group, 2)}
    pairs = []
    for i, j in combinations(range(len(groups)), 2):
        pair = 2 * interactions[:, i, j]
        strength = float(np.mean(abs(pair)))
        repeated = [float(np.mean(abs(2 * matrix[:, i, j]))) for matrix in repeats]
        gain = abs(prediction - pair - target(sample)) - errors
        pairs.append({'a': groups[i], 'b': groups[j], 'strength': strength, 'holdoutGain': float(np.mean(gain)),
                      'refitMin': min(repeated), 'refitMax': max(repeated),
                      'correlated': frozenset((groups[i], groups[j])) in dependent,
                      'priority': (groups[i], groups[j]) in PRIORITY_PAIRS or (groups[j], groups[i]) in PRIORITY_PAIRS})
    return {'effects': effects, 'interactions': sorted(pairs, key=lambda row: -row['strength']),
            'additive': additive}


def study(rows, selected, synthetic):
    past = [row for row in rows if row and row['date'] < selected['before']]
    past.sort(key=lambda row: (row['date'], row['id']))
    for i, row in enumerate(past):
        previous = past[i - 1] if i else None
        same_block = previous and synthetic and previous['date'] == row['date']
        if (row['before'] >= row['date'] or
                same_block and (previous['id'] == row['id'] or previous['before'] != row['before']) or
                previous and not same_block and previous['date'] >= row['before']):
            raise ValueError('Проверьте дубликаты портфелей и пересечения интервалов.')
    groups = time_blocks(past, synthetic)
    days = sorted(groups)
    result = {'status': 'insufficient', 'observations': len(past), 'excluded': len(rows) - len(past),
              'windows': len({row['date'] for row in past}), 'labels': LABELS, 'synthetic': synthetic,
              'warnings': []}
    if len(days) < BLOCKS or min(map(len, groups.values())) < 10:
        result['warnings'].append('Нужно восемь последовательных блоков по десять пригодных интервалов или больше. '
                                  'Учитываются только завершённые до начала сравнения интервалы с обеими сторонами.')
        return result
    train_days, test_days = days[:-2], days[-2:]
    training = [r for d in train_days for r in groups[d]]
    sample = [r for d in test_days for r in groups[d]]
    if max(r['date'] for r in training) >= min(r['before'] for r in sample):
        raise ValueError('Проверочные интервалы пересекаются с обучающими.')
    features, kinds, audit = pick_features(LABELS, training, (), None, ())
    encoder = Encoding(training, features, kinds)
    quality = training_folds(groups, train_days, LABELS, (), None, ())
    x, y = encoder.transform(training), target(training)
    if len(quality) < 2 or encoder.width < 2 or not np.ptp(y):
        result['warnings'].append('Для сопоставления моделей мало проверочных периодов или вариации данных.')
        return result
    names = list(encoder.indices)
    chosen = choose(quality)
    # Select both the explanatory model and the challenger strictly on earlier folds.
    selection = {name: float(np.mean([fold[name] for fold in quality])) for name in MODELS}
    tree = min(('forest', 'extra'), key=selection.get)
    fits = {name: fit_selected(name, quality, x, y) for name in MODELS}
    scores = []
    for name, model in fits.items():
        validation = [{'through': day, **metrics(actual, prediction)}
                      for day, _, actual, prediction, _ in holdouts(model, encoder, groups, test_days)]
        scores.append({'key': name, 'name': MODELS[name], 'selectionMae': selection[name],
                       'variant': model.variant, 'tests': validation})

    # Subsample time blocks, keeping the selected feature set and hyperparameters fixed.
    def refit(name):
        models = []
        for i, omitted in enumerate(train_days[::2]):
            subset = [r for d in train_days if d != omitted for r in groups[d]]
            models.append(Fit(name, encoder.transform(subset), target(subset), SEED + i + 1, fits[name].variant))
        return models

    fit = fits[chosen]
    refits = refit(chosen)
    local = local_estimate(fit, encoder.transform([selected]), names, selected, refits)
    correlated = correlation_groups(x, encoder, kinds)
    controls = holdouts(fit, encoder, groups, test_days)
    global_scores, _ = importance(fit, encoder, controls, names, fit.contributions(encoder.transform(sample)), correlated)
    diagnostics = tree_diagnostics(fits[tree], encoder, training, holdouts(fits[tree], encoder, groups, test_days),
                                   sample, names, refits if chosen == tree else refit(tree), correlated)
    outside = [key for key in names if not encoder.bounds[key][0] <= float(selected['values'][key]) <= encoder.bounds[key][1]]
    warnings = result['warnings']
    limited = [item['key'] for item in global_scores if len(item['folds']) < len(test_days)]
    if limited:
        warnings.append('В одном или обоих контрольных блоках нет вариации признаков — '
                        + ', '.join(LABELS[key] for key in limited)
                        + '. Важность и взаимодействия для них нельзя оценить на всём контроле.')
        for pair in diagnostics['interactions']:
            if pair['a'] in limited or pair['b'] in limited:
                pair['holdoutGain'] = None
    if outside:
        warnings.append('За пределами опоры обучения — ' + ', '.join(LABELS[key] for key in outside) + '.')
    if any(a['mae'] >= b['mae'] for a, b in zip(next(s['tests'] for s in scores if s['key'] == chosen),
                                                scores[0]['tests'], strict=True)):
        warnings.append('На части контрольных периодов модель не превзошла медиану.')
    if any(item['signMatches'] < len(refits) for item in local['factors'][:2]):
        warnings.append('Знак ведущего модельного вклада менялся при переобучении.')
    if correlated:
        warnings.append('Сильно связанные признаки могут делить важность между собой.')
    if local['prediction'] * selected['observed'] < 0:
        warnings.append('Модель ошиблась в направлении изменения NPV при фиксированной кривой.')
    if abs(local['residual']) > .35 * max(.01, abs(selected['observed'] * selected['gross'] / float(MILLION))):
        warnings.append('Остаток превышает 35% изменения при фиксированной кривой.')
    result.update(status='exploratory', modelUnit='₽ / млн', trainingRows=len(training), controlRows=len(sample),
                  trainedThrough=train_days[-1], controlStart=min(r['before'] for r in sample),
                  controlThrough=test_days[-1], selection=quality, scores=scores, model=MODELS[chosen],
                  tree=MODELS[tree], local=local, importance=global_scores, featureAudit=audit,
                  versions=MODEL_VERSIONS, modelSeed=SEED, **diagnostics)
    return result


def analyze_structure(folder, workspace, update):
    report = workspace['report']
    sources = {item['date']: item for item in report['snapshotSources']}
    first, last = (load_snapshot(folder, report[key]) for key in ('before', 'after'))
    for snapshot in (first, last):
        verify_snapshot_source(snapshot, sources[snapshot.day])
    selected, pricing = snapshot_observation(first, last)
    if abs(pricing['actualChange'] - report['change']) > 1e-6:
        raise ValueError('Последовательное изменение NPV расходится со сверкой калькулятора.')
    terms = {side: item['metrics']['days'] for side, item in report['balance'].items()}
    pricing['termRatio'] = {
        point: (terms['ASSET'][point] / terms['LIABILITY'][point]
                if terms['LIABILITY'][point] and terms['ASSET'][point] is not None else None)
        for point in ('start', 'end')}
    synthetic = workspace['source'] == 'integrated' and workspace.get('portfolioSource') == 'synthetic'
    if selected is None:
        return {**pricing, 'status': 'insufficient', 'observations': 0, 'synthetic': synthetic,
                'warnings': ['На обе даты нужны активы и пассивы с положительной суммой остатков, '
                             'известными ставками и сроками. Проверьте состав и пропуски.']}
    before, after = report_date(first.day), report_date(last.day)
    if synthetic:
        seed = workspace['settings']['seed']
        rows = synthetic_sample(before, after, seed, update)
        pricing['generatorSeed'] = seed
    else:
        rows = history_sample(folder, sources, before, after)
    update(BLOCKS, BLOCKS, 'Сравнение моделей и проверка на отложенных портфелях')
    return {**pricing, **study(rows, selected, synthetic)}
