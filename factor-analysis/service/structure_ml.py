"""Out-of-time analysis of balance transitions. No deal-level replication."""

from collections import defaultdict
from decimal import Decimal
from itertools import combinations
from math import fsum

import numpy as np

from .attribution import (MODEL_VERSIONS, CANDIDATES, SEED, Encoding, Fit, additive_validation, choose,
                          correlation_groups, fit_selected, importance, interaction_matrix, metrics,
                          pick_features, target, training_folds)
from .effects import SHAPES, effect_curve, sampled_shape
from .fixtures import FIXTURE_METHOD
from .structure_sample import (BLOCKS, LABELS, MILLION, PRIMARY, history_sample, snapshot_observation,
                               synthetic_sample)
from .valuation import load_snapshot, report_date, verify_snapshot_source

STRUCTURE_VERSION = 4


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


def principal_change(row):
    """Known signed change in principal, in RUB per million of opening gross principal."""
    values = row['values']

    def change(side):
        return Decimal(values[side + '_common']) + Decimal(values[side + '_added']) - Decimal(values[side + '_removed'])

    return float((change('asset') - change('liability')) * 10_000)


def correction_row(row):
    """Keep the full target intact outside the correction model and its diagnostics."""
    return {**row, 'observed': row['observed'] - principal_change(row)}


def fit_candidates(groups, train_days, columns):
    """The benchmark and the interactive analysis use the same training-only pipeline."""
    training = [r for d in train_days for r in groups[d]]
    features, kinds, audit = pick_features(columns, training, (), None, ())
    encoder = Encoding(training, features, kinds)
    quality = training_folds(groups, train_days, columns, (), None, ())
    if len(quality) < 2 or encoder.width < 2 or not np.ptp(target(training)):
        return None
    x, y = encoder.transform(training), target(training)
    fits = {name: fit_selected(name, quality, x, y) for name in CANDIDATES}
    return encoder, fits, quality, kinds, audit


def local_estimate(model, x, names, selected, refits):
    contributions = model.contributions(x)[0]
    predicted = float(model.predict(x)[0])
    if model.name == 'extra':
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
    principal = principal_change(selected) * scale
    correction = predicted * scale
    prediction = principal + correction
    fixed = selected['observed'] * scale
    residual = fixed - prediction
    return {'principal': principal, 'correction': correction, 'correctionBaseline': baseline * scale,
            'prediction': prediction, 'baseline': principal + baseline * scale, 'gap': gap * scale,
            'residual': residual, 'refits': len(refits),
            'residualPercent': 100 * abs(residual) / abs(fixed) if abs(fixed) >= .01 else None,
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
        shapes = [sampled_shape(model, encoder, name, sample, scale) for model in refits]
        effect['refitShapes'] = [{'shape': shape, 'label': SHAPES[shape]} for shape in shapes]
        effects.append(effect)

    additive = additive_validation(encoder, x, y, controls, None)
    # A stable pair needs predictive evidence beyond separate nonlinear effects.
    beats_additive = len(additive) == len(controls) and all(v['treeMae'] < v['additiveMae'] for v in additive)
    _, interactions, prediction = interaction_matrix(fit, encoder, test)
    repeats = [interaction_matrix(model, encoder, test)[1] for model in refits]
    errors = abs(prediction - target(sample))
    dependent = {frozenset(pair) for group in correlated for pair in combinations(group, 2)}
    pairs = []
    cuts = np.cumsum([len(control[2]) for control in controls])[:-1]
    floor = max(1e-9, .02 * scale)
    for i, j in combinations(range(len(groups)), 2):
        pair = 2 * interactions[:, i, j]
        strength = float(np.mean(abs(pair)))
        repeated = [float(np.mean(abs(2 * matrix[:, i, j]))) for matrix in repeats]
        gain = abs(prediction - pair - target(sample)) - errors
        gains = [float(np.mean(part)) for part in np.split(gain, cuts)]
        independent = frozenset((groups[i], groups[j])) not in dependent
        stable = (beats_additive and independent and min(gains) > 0 and strength >= floor and
                  all(max(floor, strength / 2) <= value <= 2 * strength for value in repeated))
        pairs.append({'stable': stable, 'blockGains': gains, 'a': groups[i], 'b': groups[j], 'strength': strength, 'holdoutGain': float(np.mean(gain)),
                      'refitMin': min(repeated), 'refitMax': max(repeated),
                      'correlated': not independent})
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
    full = time_blocks(past, synthetic)
    days = sorted(full)
    result = {'status': 'insufficient', 'observations': len(past), 'excluded': len(rows) - len(past),
              'primaryKeys': list(PRIMARY), 'methodVersion': STRUCTURE_VERSION,
              'windows': len({row['date'] for row in past}), 'labels': LABELS, 'synthetic': synthetic,
              'warnings': []}
    if len(days) < BLOCKS or min(map(len, full.values())) < 10:
        result['warnings'].append('Нужно восемь последовательных блоков по десять пригодных интервалов или больше. '
                                  'Учитываются только завершённые до начала сравнения интервалы с обеими сторонами.')
        return result
    train_days, test_days = days[:-2], days[-2:]
    # All fits, refits, SHAP and ALE describe the correction only.
    groups = {day: [correction_row(r) for r in full[day]] for day in days}
    training = [r for d in train_days for r in groups[d]]
    sample = [r for d in test_days for r in groups[d]]
    if max(r['date'] for r in training) >= min(r['before'] for r in sample):
        raise ValueError('Проверочные интервалы пересекаются с обучающими.')
    fitted = fit_candidates(groups, train_days, LABELS)
    if fitted is None:
        result['warnings'].append('Для сравнения моделей мало периодов или вариации признаков и поправки к номиналу.')
        return result
    encoder, fits, quality, kinds, audit = fitted
    names = list(encoder.indices)
    chosen = choose(quality)
    # The tree is diagnostic when Ridge or the reference provides the estimate.
    selection = {name: float(np.mean([fold[name] for fold in quality])) for name in CANDIDATES}
    tree = 'extra'
    scores = []
    offsets = {day: np.array([principal_change(r) for r in full[day]]) for day in test_days}
    for name, model in fits.items():
        # Restore the known component before computing full-change totals and R².
        validation = [{'through': day, **metrics(target(full[day]), offsets[day] + prediction)}
                      for day, _, _, prediction, _ in holdouts(model, encoder, groups, test_days)]
        scores.append({'key': name, 'name': CANDIDATES[name], 'selectionMae': selection[name],
                       'variant': model.variant, 'tests': validation})

    benchmarks = {}
    for key, name, predict in (('zero', 'Без изменения NPV', lambda _: 0.),
                               ('principal', 'Изменение чистого остатка', principal_change)):
        tests = [{'through': day, **metrics(target(full[day]), np.array([predict(r) for r in full[day]]))}
                 for day in test_days]
        benchmarks[key] = {'name': name, 'prediction': predict(selected) * (selected['gross'] / float(MILLION)),
                           'tests': tests}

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
    correlated = correlation_groups(encoder.transform(training), encoder, kinds)
    controls = holdouts(fit, encoder, groups, test_days)
    control_inputs = encoder.transform(sample)
    values = fit.contributions(control_inputs)
    # Keep the same row order, fitted model and units as global_scores. Never
    # multiply control effects by the size of the portfolio being explained.
    control_shap = {
        'model': chosen,
        'periods': [{'before': min(row['before'] for row in groups[day]),
                     'through': day, 'rows': len(groups[day])} for day in test_days],
        'features': {
            key: {'inputs': control_inputs[:, i].tolist(), 'values': values[:, i].tolist()}
            for i, key in enumerate(names) if key in PRIMARY
        },
    }
    split = len(controls[0][1])
    global_scores = importance(encoder, values, [
        (day, x, block, weights) for (day, x, _, _, weights), block in
        zip(controls, (values[:split], values[split:]), strict=True)])
    diagnostics = tree_diagnostics(fits[tree], encoder, training, holdouts(fits[tree], encoder, groups, test_days),
                                   sample, names, refits if chosen == tree else refit(tree), correlated)
    outside = [key for key in names if not encoder.bounds[key][0] <= float(selected['values'][key]) <= encoder.bounds[key][1]]
    warnings = result['warnings']
    limited = [item['key'] for item in global_scores if len(item['folds']) < len(test_days)]
    if limited:
        warnings.append('В одном или обоих контрольных блоках нет вариации признаков — '
                        + ', '.join(LABELS[key] for key in limited)
                        + '. Нельзя подтвердить их отдельное влияние и взаимодействия на всём контроле.')
        for pair in diagnostics['interactions']:
            if pair['a'] in limited or pair['b'] in limited:
                pair['holdoutGain'] = None
                pair['stable'] = False
    if outside:
        warnings.append('За пределами опоры обучения — ' + ', '.join(LABELS[key] for key in outside) + '.')
    selected_tests = next(s['tests'] for s in scores if s['key'] == chosen)
    if any(a['mae'] >= b['mae'] for a, b in zip(selected_tests, scores[0]['tests'], strict=True)):
        warnings.append('На части контрольных периодов модель не превзошла медиану.')
    for benchmark in benchmarks.values():
        if any(a['mae'] >= b['mae'] for a, b in zip(selected_tests, benchmark['tests'], strict=True)):
            warnings.append(f'Хотя бы в одном контрольном блоке модель не превзошла ориентир «{benchmark["name"]}».')
    fixed = selected['observed'] * selected['gross'] / float(MILLION)
    if abs(local['residual']) > abs(fixed - benchmarks['principal']['prediction']):
        warnings.append('На выбранном интервале изменение чистого остатка оказалось ближе к факту, чем прогноз модели.')
    if any(item['signMatches'] < len(refits) for item in local['factors'][:2]):
        warnings.append('Знак ведущего модельного вклада менялся при переобучении.')
    if correlated:
        warnings.append('Сильно связанные признаки могут делить важность между собой.')
    if local['prediction'] * selected['observed'] < 0:
        warnings.append('Модель ошиблась в направлении изменения NPV при фиксированной кривой.')
    if local['residualPercent'] is None:
        warnings.append('Изменение при начальной кривой меньше копейки по модулю. Остаток показан только в рублях.')
    elif local['residualPercent'] > 35:
        warnings.append('Остаток превышает 35% изменения при фиксированной кривой.')
    result.update(status='exploratory', modelUnit='₽ / млн', modelTarget='fixedChangeMinusPrincipal',
                  trainingRows=len(training), controlRows=len(sample),
                  trainedThrough=train_days[-1], controlStart=min(r['before'] for r in sample),
                  controlThrough=test_days[-1], selection=quality, scores=scores, benchmarks=benchmarks, model=CANDIDATES[chosen],
                  tree=CANDIDATES[tree], local=local, importance=global_scores, featureAudit=audit,
                  controlShap=control_shap, versions=MODEL_VERSIONS, modelSeed=SEED, **diagnostics)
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
    pricing['methodVersion'] = STRUCTURE_VERSION
    if selected is None:
        return {**pricing, 'status': 'insufficient', 'observations': 0, 'synthetic': synthetic,
                'warnings': ['На обе даты нужны активы и пассивы с положительной суммой остатков, '
                             'известными ставками и сроками на сетке начальной кривой. Проверьте состав и пропуски.']}
    before, after = report_date(first.day), report_date(last.day)
    reference = first.dfs['base']
    if synthetic:
        seed = workspace['settings']['seed']
        rows = synthetic_sample(before, after, seed, update, reference)
        pricing['generatorSeed'] = seed
    else:
        rows = history_sample(folder, sources, before, after, reference)
    update(BLOCKS, BLOCKS, 'Сравнение моделей и проверка на отложенных портфелях')
    result = study(rows, selected, synthetic)
    gap = max((row.get('curveGap', 0.) for row in rows if row), default=None)
    result['curveComparison'] = {'policy': 'selectedOpening' if synthetic else 'eachOpening',
                                 'date': first.day, 'runId': first.source['runId'], 'maxAbsoluteDfGap': gap}
    if gap:
        result['warnings'].append('Начальные кривые в архиве различаются. Изменение NPV в каждом интервале '
                                  'рассчитано при его собственной начальной кривой.')
    if first.source.get('source') == 'synthetic_fixture':
        if first.source.get('fixtureMethod') == FIXTURE_METHOD:
            result['warnings'].append('Учебная кривая использует сетку и непрерывное дисконтирование команды 2. '
                                      'Ставки синтетические, без котировок MOEX.')
        else:
            result['warnings'].append('Учебная кривая использует упрощённые сроки и годовое дисконтирование. '
                                      'На рыночной сетке сроки и способ дисконтирования отличаются.')
    return {**pricing, **result}
