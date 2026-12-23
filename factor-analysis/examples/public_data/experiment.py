"""Run the production CSV analyzer and score frozen candidates on six later dates."""
import argparse
import json
from math import fsum, isclose

import numpy as np

from service import attribution as a
from service.panel import extract_csv, resolve_rows
from .banks import ROOT, panel


def require(ok, message):
    if not ok:
        raise ValueError(message)


def subset(row, keys):
    return {key: row[key] for key in keys.split()}


def summarize(score):
    return subset(score, 'rows mae rmse r2')


def analyze_panel(source):
    text, target, carry, totals, meta = panel(source)
    expected_dates = 42 if source == 'cbr' else 103
    require(meta['dates'] == expected_dates and meta['panelDates'] == expected_dates - 1,
            'Incomplete source calendar')
    data = extract_csv(text)
    opts = dict(target=target, dateColumn='date', idColumn='bank', aggregation='sum',
                unit='тыс. ₽' if source == 'cbr' else 'тыс. USD')
    rows, dates = resolve_rows(data, opts)
    before, after = dates[-6], dates[-1]
    opts.update(before=before, after=after)
    result = a.analyze(data, opts, diagnostics=True)
    (ROOT / f'{source}-audit.json').write_text(
        json.dumps(result, default=lambda t: t.item(), ensure_ascii=False, allow_nan=False), encoding='utf-8')
    training = [r for r in rows if r['date'] < before]
    test = [r for r in rows if r['date'] >= before]
    excluded = {'date', 'bank', target}
    names, kinds, _ = a.pick_features([c.name for c in data.columns], training, excluded, None, set())
    folds = result['quality']
    require(folds and all(max(f['trainingDates']) == f['trainedThrough'] < f['date'] < before for f in folds)
            and names == result['selectedFeatures'] and all(k.startswith('lag_') for k in names)
            and result['trainingDates'] == dates[:-6], 'Unexpected training population')
    require(result['start'] == float(totals[before]) and result['end'] == float(totals[after])
            and isclose(result['change'], sum(result[k] for k in
                        ('additions', 'exclusions', 'modelChange', 'residual')), abs_tol=1e-4),
            'Observed totals or decomposition do not reconcile')
    selected = result['model']['key']
    encoder = a.Encoding(training, names, kinds)
    x, y = encoder.transform(training), a.target(training)
    xt, actual = encoder.transform(test), a.target(test)
    prior = np.array([carry.get((r['date'], r['id']), np.nan) for r in test])
    common = np.isfinite(prior)
    days = np.array([r['date'] for r in test])
    endpoints = [{r['id']: i for i, r in enumerate(test) if r['date'] == d} for d in (before, after)]
    shared = sorted(endpoints[0].keys() & endpoints[1].keys())
    start, end = [[index[k] for k in shared] for index in endpoints]
    difference = actual[end] - actual[start]
    require(isclose(fsum(difference), result['observedMatchedChange'], abs_tol=1e-5), 'Matched totals')
    scores = {}
    for model in (*a.MODELS, 'carry'):
        if model == 'carry':
            prediction, info = prior, {}
        else:
            fit = a.fit_selected(model, folds, x, y)
            prediction = fit.predict(xt)
            info = dict(variant=fit.variant, validationMae=float(np.mean([f[model] for f in folds])))
            if model in ('forest', 'extra'):
                info['seedMae'] = {
                    str(seed): a.metrics(actual, a.Fit(model, x, y, seed, fit.variant).predict(xt))['mae']
                    for seed in (173, 941, a.SEED)}
        valid = np.isfinite(prediction)
        require(model == 'carry' or valid.all(), 'Non-finite model prediction')
        per_date = {}
        for record in result['validationPeriods']:
            day = record['date']
            mask = (days == day) & valid
            score = summarize(a.metrics(actual[mask], prediction[mask]))
            per_date[day] = score
            if model == selected:
                require(all(isclose(score[k], record[k], abs_tol=1e-6) for k in score),
                        'Held-out metrics disagree with service')
        if valid[start].all() and valid[end].all():
            delta = prediction[end] - prediction[start]
            info['matchedChange'] = dict(**summarize(a.metrics(difference, delta)), prediction=fsum(delta),
                                         residual=fsum(difference - delta))
            if model == selected:
                require(isclose(fsum(delta), result['modelChange'], abs_tol=1e-5), 'Model change')
        scores[model] = dict(info, **summarize(a.metrics(actual[valid], prediction[valid])),
                             onCarryRows=summarize(a.metrics(actual[common], prediction[common])), periods=per_date)
    # Negative control only. Perturb every holdout label and repeat selection from scratch.
    changed = extract_csv(text)
    for row in changed.rows:
        if row['date'] >= before:
            row[target] = str(-float(row[target]) - 1)
    control = a.analyze(changed, opts, diagnostics=True)
    require(control['end'] != result['end'], 'Negative control had no effect')
    for key in ('quality', 'model', 'selectedFeatures', 'modelChange', 'factors'):
        require(control[key] == result[key], f'Holdout labels affected {key}')
    for left, right in zip(result['validationPeriods'], control['validationPeriods'], strict=True):
        require(left['predictedTotal'] == right['predictedTotal'], 'Holdout labels affected predictions')
    output = subset(result, 'target unit before after trainingRows matched added removed start end change additions '
                    'exclusions observedMatchedChange modelChange residual residualRatio numericalGap '
                    'status reliable criteria warnings selectedFeatures')
    output.update(noChange=summarize(a.metrics(difference, np.zeros_like(difference))),
                  source=meta, selected=selected, versions=a.MODEL_VERSIONS, seed=a.SEED, scores=scores,
                  trainedThrough=dates[-7], folds=[f['date'] for f in folds], holdoutPerturbationPassed=True,
                  stability=subset(result['stability'], 'seeds rankCorrelations'),
                  contributions=[subset(x, 'key value signStability') for x in result['factors']],
                  importance=[subset(x, 'key value meanAbsShap') for x in result['importance']],
                  effects=[subset(x, 'key shape confirmed outsideTrainingRows') for x in result['effects']],
                  pairsTested=len(result['interactions']),
                  stablePairs=sum(bool(x['stable']) for x in result['interactions']),
                  pairs=[subset(x, 'a b strength holdoutGain stable changeStable') for x in result['interactions'][:3]])
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', choices=['cbr', 'ffiec'])
    name = parser.parse_args().source
    report = analyze_panel(name)
    (ROOT / f'{name}-results.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False, default=lambda x: x.item()) + '\n',
        encoding='utf-8')
    print(name, report['selected'], report['status'], report['source'])
