import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { bars, displayNumber, gapAmount, lineChart, numberMarkup, signedDecimal, waterfall } from '../src/studio/charts.mjs';
import { bankProgress, dateCountLabel, driverReading } from '../src/studio/views.mjs';
import { structurePanel } from '../src/studio/balance.mjs';

const read = (file) => readFileSync(new URL('../' + file, import.meta.url), 'utf8');
const source = ['portfolio', 'csv', 'calculator', 'cashflows', 'scenarios'].map((name) => read('src/' + name + '.js'));
const { Portfolio, Csv, Calculator, Cashflows, Scenarios } = vm.runInNewContext(
  source.join('\n') + '\n({ Portfolio, Csv, Calculator, Cashflows, Scenarios })',
);
const demoDate = '2026-07-31';
const inputDeal = {
  id: 'SYN-00001', valuationDate: demoDate, maturityDate: '2027-07-31',
  principal: 100000, paymentType: 'ANNUITY', rateType: 'FIXED', rate: 0.1,
};
const flows = Cashflows.fromCsv(read('data/integration/deal_summary.csv'), read('data/integration/cashflows.csv'));
const curves = Scenarios.fromFile(read('data/integration/curves.csv'), 'curves.csv');

test('sub-cent differences keep the exact decimal and other units keep their formatting', () => {
  const amount = gapAmount(-3.88498852e-27, ' ₽', '-3.88498852000433211007E-27');
  assert.equal(amount.label, '0,00 ₽');
  assert.equal(gapAmount(.003, ' ₽').label, '< 0,01 ₽');
  assert.equal(signedDecimal('1E-24', ' ₽'), '0,00 ₽');
  assert.equal(amount.hint, 'Точное значение -3,88498852000433211007E-27 ₽');
  assert.equal(gapAmount(0, ' ₽').label, '0,00 ₽');
  assert.equal(gapAmount(.01, ' ₽').belowCent, false);
  assert.equal(gapAmount(.003, ' балл.').belowCent, false);
  assert.match(displayNumber(-2045612.45, ' ₽', 'headline'), /-2,05\s+млн\s+₽/);
});

test('calculator export uses the normalized v1 columns and the synthetic benchmark', () => {
  const deals = Portfolio.generate({ ...Portfolio.defaults, count: 30, valuationDate: demoDate }).deals;
  const input = Calculator.exportInput(deals);
  assert.equal(input.charCodeAt(0), 'd'.charCodeAt(0));
  assert.equal(input.split('\r\n', 1)[0].split(';').length, 29);
  const rows = Csv.parse(input, ['deal_id', 'rate_type_cd', 'discriminator'], 'calculator input');
  assert.equal(rows.length, 30);
  assert.equal(rows[0].deal_id, '1');
  assert.equal(rows[0].report_dttm, demoDate);
  const floating = rows.find((row) => row.rate_type_cd === 'FLOAT');
  const deal = deals[Number(floating.deal_id) - 1];
  assert.equal(Number(floating.interest_rate), deal.spread);
  assert.equal(Number(floating.base_indicator_rate), deal.benchmark);
  assert.equal(rows.find((row) => row.discriminator === 'SIMPLE').regular_payment_rule_period_cd, '');
});

test('actual calculator outputs and semicolon-separated curve export value all seven scenarios', () => {
  assert.equal(flows.warnings.length, 0);
  assert.equal(curves.curves.get('base').length, 23);
  const result = Scenarios.evaluate(curves, flows, demoDate);
  assert.equal(result.results.length, 7);
  assert.equal(result.results[0].pv.toFixed(2), '98119.01');
  assert.equal(result.results[1].delta.toFixed(2), '-2055.49');
  assert.equal(Scenarios.exportRows(result).length, 8);
});

test('input reconciliation verifies report date and rejects partial calculator output for valuation', () => {
  const input = Calculator.exportInput([inputDeal]);
  const matched = Calculator.reconcileInput(flows, input);
  assert.equal(matched.reportDate, demoDate);
  assert.equal(matched.warnings.length, 0);
  assert.throws(() => Scenarios.evaluate(curves, flows, '2026-07-30'), /совпадать с датой кривых/);
  const changedDate = Calculator.reconcileInput(flows, input.replaceAll(demoDate, '2026-07-30'));
  assert.throws(() => Scenarios.evaluate(curves, changedDate, demoDate), /Отчётная дата сделки 1/);
  const partial = Calculator.reconcileInput(flows, Calculator.exportInput([inputDeal, { ...inputDeal, id: 'SYN-00002' }]));
  assert.match(partial.warnings[0], /нет результата/);
  assert.throws(() => Scenarios.evaluate(curves, partial, demoDate), /Исправьте расхождения/);
  const liability = Calculator.reconcileInput(flows, input.replace(';ASSET;', ';LIABILITY;'));
  assert.equal(Scenarios.evaluate(curves, liability, demoDate).results[0].pv.toFixed(2), '-98119.01');
});

test('JSON uses supplied discount factors and rejects incomplete tenor grids', () => {
  const point = (tenorYears, discountFactor) => ({ tenorYears, discountFactor, bucketLabel: String(tenorYears) });
  const payload = { reportDate: '2024-01-01', curves: [
    { curveCode: 'base', points: [point(1, 0.9), point(2, 0.8)] },
    { curveCode: 'parallel_up', points: [point(1, 0.85), point(2, 0.75)] },
  ] };
  const bundle = Scenarios.fromFile(JSON.stringify(payload), 'curves.json');
  const batch = { warnings: [], deals: [{
    id: '1', payments: [
      { date: '2024-01-01', total: 10 },
      { date: '2024-12-31', total: 100 },
    ],
  }] };
  const result = Scenarios.evaluate(bundle, batch, payload.reportDate, '1');
  assert.equal(result.results[0].pv, 100);
  assert.equal(result.results[1].delta, -5);
  payload.curves[1].points.pop();
  assert.throws(() => Scenarios.fromFile(JSON.stringify(payload), 'curves.json'), /Сетка сценария/);
});

test('waterfall points and compact scale stay finite for zero, negative and small amounts', () => {
  for (const [start, end] of [[0, 0], [-1e15, -2e14], [-100, 100], [1e-11, 2e-11]]) {
    const chart = waterfall({ start, end, unit: ' ₽', bars: [{ key: 'change', label: 'Изменение', value: end - start }] });
    assert.doesNotMatch(chart, /NaN|Infinity/);
    const compactAxis = [...chart.matchAll(/class="waterfall-axis-label" x="([\d.]+)"[^>]*>([^<]*)/g)];
    assert.ok(compactAxis.length >= 2);
    assert.equal(new Set(compactAxis.map((tick) => tick[1])).size, compactAxis.length);
    assert.equal((chart.match(/class="zero"/g) ?? []).length, 2);
  }
});

test('chart gaps and absent amounts are rendered without invented points or amounts', () => {
  const plot = lineChart([{ name: 'Ставки', color: 'var(--accent)', points: [
    { x: 0, value: 1 }, { x: 1, value: 2 }, { x: 2, value: null }, { x: 3, value: 4 }, { x: 4, value: 3 },
  ] }], { unit: '%' });
  assert.equal((plot.match(/<polyline /g) ?? []).length, 2);
  assert.doesNotMatch(plot, /data-point="2"/);
  assert.match(numberMarkup('empty', undefined, ' ₽'), /data-number-value=""[^>]*>—<\/span>/);
  assert.deepEqual([1, 4, 8].map(dateCountLabel), ['1 дата', '4 даты', '8 дат']);
});

test('waterfall uses a shared currency scale without rounding a small driver to zero', () => {
  const options = { start: 30_000_000, end: 28_001_540, unit: ' ₽', metric: 'NPV', bars: [
    { key: 'drop', label: 'Снижение', value: -2_000_000 },
    { key: 'small', label: 'Прочие', value: 1540 },
  ] };
  const plot = waterfall(options);
  assert.match(plot, /NPV, млн ₽/);
  assert.match(plot, /\+0,0015/);
  assert.match(plot, /Показать от нуля/);
  assert.match(waterfall({ ...options, zeroScale: true }), /Увеличить масштаб/);
});

test('share levels and changes have distinct units on the waterfall', () => {
  const chart = waterfall({ start: 5, end: 9, unit: ' %', changeUnit: ' п. п.',
    bars: [{ key: 'a', label: 'Вклад', value: 4 }] });
  assert.match(chart, /% · вклады, п\. п\./);
  assert.match(chart, /data-tip-value="\+4,00 п\. п\."/);
  assert.match(chart, /data-tip-value="9,00 %"/);
});

test('absolute SHAP magnitudes do not imply a positive effect', () => {
  const items = [{ label: 'Вклад', value: 42 }];
  const chart = bars(items, { magnitudeOnly: true });
  assert.match(chart, /contribution-row magnitude/);
  assert.doesNotMatch(chart, /\+42/);
  assert.match(bars(items), /\+42/);
});

test('narrow ranges preserve distinct axis labels, units and missing values', () => {
  for (const [level, delta, unit] of [[30_000_000, 80, ' ₽'], [14, .001, ' %'], [-.000009, .000001, '']]) {
    const points = [{ x: 1, value: level }, { x: 2, value: level + delta }];
    const plot = lineChart([{ name: 'Ряд', points, color: 'blue' }], { yLabel: 'Оценка' + unit, unit });
    const labels = [...plot.matchAll(/class="line-y-tick"[^>]*>([^<]+)<\/text>/g)].map(match => match[1]);
    assert.ok(labels.length > 2);
    assert.equal(new Set(labels).size, labels.length);
    if (unit === ' ₽') assert.match(plot, /млн ₽/);
    const chart = waterfall({ start: level, end: level + delta, unit, bars: [{ key: 'a', label: 'Эффект', value: delta }] });
    const ticks = [...chart.matchAll(/class="waterfall-axis-label"[^>]*>([^<]+)<\/text>/g)].map(match => match[1]);
    assert.equal(new Set(ticks).size, ticks.length);
  }
  for (const value of [null, undefined, '']) assert.equal(signedDecimal(value, ' ₽'), '—');
});

test('balance study keeps warnings visible and does not promote unsupported or auxiliary interactions', () => {
  const study = { fixedChange: 0, repricing: 4, actualChange: 4, observations: 2, warnings: ['Мало данных'],
    termRatio: { start: 1, end: null } };
  const render = () => structurePanel({ report: { structureML: study } }, 'cash', false, '');
  const unavailable = render();
  assert.match(unavailable, /Недостаточно данных/);
  assert.match(unavailable, /Мало данных/);
  assert.doesNotMatch(unavailable, /Отношение средних сроков/);
  assert.doesNotMatch(unavailable, /Вклад в поправку|Оценка ·/);

  Object.assign(study, {
    labels: { a: 'Ставка', b: 'Срок', c: 'Выбытие', d: 'Доля' }, primaryKeys: ['a', 'b', 'c'],
    model: 'Ridge', tree: 'Extra Trees', scores: [], importance: [], additive: [{ treeMae: 3, additiveMae: 2 }],
    observations: 72, trainingRows: 48, controlRows: 24,
    trainedThrough: '2026-03-01', controlStart: '2026-03-02', controlThrough: '2026-05-01',
    warnings: ['Остаток показан только в рублях.'],
    local: { prediction: 1, residual: -1, principal: 0, correction: 1, correctionBaseline: 0,
      factors: [{ key: 'd', input: 5, value: 1 }] },
    interactions: [
      { a: 'a', b: 'b', strength: 10, holdoutGain: null },
      { a: 'a', b: 'c', strength: 9, holdoutGain: -3 },
      { a: 'a', b: 'd', strength: 50, holdoutGain: 8, stable: true },
    ],
  });
  const result = render();
  assert.match(result, /Устойчивые взаимодействия основных факторов на контроле не подтверждены/);
  assert.doesNotMatch(result, /Ведущие пары|% от модуля факта|NaN|undefined/);
  assert.ok(result.indexOf('только в рублях') < result.indexOf('id="study-factors"'));
  assert.doesNotMatch(result, / × /);
  study.interactions[0] = { a: 'a', b: 'b', stable: true, strength: 10, holdoutGain: 2 };
  assert.match(render(), /Ставка × Срок/);
  assert.doesNotMatch(render(), /Ставка × Доля/);
});

test('overview distinguishes offsets, uploaded observations and unexplained ML changes', () => {
  const report = { mode: 'valuation', additions: 120, exclusions: 0, change: 80, reconciliation: 0,
    factors: [{ key: 'cash_effect', value: -40 }] };
  assert.match(driverReading({ report, periods: [] }), /Новые сделки .* в рост\. Изменения платежей .* сдержали рост/);
  const ml = { ...report, mode: 'ml', residual: 0, factors: [{ key: '<rate>', value: -40 }] };
  assert.match(driverReading({ report: ml }), /Новые наблюдения .*Фактор «&lt;rate&gt;»/);
  assert.match(driverReading({ report: { ...ml, change: 280, residual: 200 } }), /Необъяснённый остаток/);
});

test('bank progress counts only applicable stages and never guesses a percentage', () => {
  const run = { started: Date.now(), upload: true, phase: 'curves', message: 'Кривые', done: 0, total: 0 };
  const full = bankProgress(run);
  assert.match(full, /Этап 3 из 5/);
  assert.doesNotMatch(full, /<progress[^>]*value=|% этапа/);
  const flows = bankProgress({...run, flowsOnly: true, phase: 'compute', message: 'Платежи', done: 2, total: 3});
  assert.match(flows, /Этап 3 из 4/);
  assert.match(flows, /66% этапа/);
  assert.doesNotMatch(flows, /Кривые|PV/);
});
