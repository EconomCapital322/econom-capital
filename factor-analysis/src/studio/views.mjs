import { bars, expandChart, gapAmount, lineChart, numberMarkup, waterfall, day, esc, exact, n, short, signed, signedDecimal, tone } from './charts.mjs';
import { snapshotDates } from './portfolio-dates.mjs';
import { balanceOverview, balanceDetails, sideValuations, structurePanel, studyMethod } from './balance.mjs';

const icon = (name) => `<svg class="icon" aria-hidden="true" focusable="false"><use href="#icon-${name}"/></svg>`;

export const pages = { analysis: 'Факторный анализ', portfolio: 'Портфель', scenarios: 'Стресс-сценарии', curves: 'Кривые доходности', data: 'Данные и источники' };
export const codes = { parallel_up: 'Общий рост ставок', parallel_down: 'Общее снижение ставок', steepener: 'Увеличение наклона кривой',
  flattener: 'Уменьшение наклона кривой', short_rate_up: 'Рост краткосрочных ставок', short_rate_down: 'Снижение краткосрочных ставок' };
export const portfolioSources = { synthetic: 'Синтетические сделки', bank: 'Банковская выгрузка', external: 'Загруженные сделки' };
const datePlural = new Intl.PluralRules('ru');
export const dateCountLabel = (count) => `${n(count)} ${({ one: 'дата', few: 'даты' })[datePlural.select(count)] ?? 'дат'}`;
const curveSources = { api: 'MOEX через API', pinned: 'Выбранный запуск MOEX', saved: 'Сохранённые кривые MOEX',
  imported: 'Импортированные кривые MOEX', fixture: 'Учебные кривые' };
const help = {
  principal: 'Остаток основного долга, который заёмщики ещё должны вернуть.',
  contract_rate: 'Годовая договорная ставка в процентах. Для плавающих ставок используется тестовый индекс и надбавка.',
  term_years: 'Срок от отчётной даты до погашения. Он определяет горизонт будущих платежей.',
  age_years: 'Время от выдачи сделки до отчётной даты.',
  payment_type: 'Схема возврата основного долга. Она определяет, как платежи распределены по датам.',
  rate_type: 'Тип договорной ставки, фиксированная или плавающая.',
  market_1y: 'Рыночная ставка для срока до года. Она общая для всех сделок на одну дату.',
  market_5y: 'Рыночная ставка для срока до пяти лет. Она общая для всех сделок на одну дату.',
};
const chartLabels = {
  principal: 'Остаток долга', contract_rate: 'Ставка сделки', term_years: 'Срок сделки',
  age_years: 'Возраст сделки', payment_type: 'Схема выплат', rate_type: 'Тип ставки',
  market_1y: 'Кривая 1 год', market_5y: 'Кривая 5 лет',
};
const featureUnits = { principal: '₽', contract_rate: '%', term_years: 'лет', age_years: 'лет', market_1y: '%', market_5y: '%',
  market_short: '%', market_long: '%', market_level: '%', market_slope: 'п.п.', market_curvature: 'п.п.' };
const exportUrl = (workspace, path) => '/api/export/' + workspace.id + '/' + path;
export const snapshotUrl = (workspace, period, scenario) => '#curves?' + new URLSearchParams({
  workspaceId: workspace.id, reportDate: period.date, runId: period.runId,
  ...(scenario && { scenario }),
});
export const titleOf = (work, key) => {
  const scenario = work.report?.scenario || work.scenario;
  if (key === 'stress_delta') return codes[scenario] ? 'ΔPV · ' + codes[scenario] : 'ΔPV стресса к базе';
  return Object.hasOwn(work.options?.labels ?? {}, key) ? work.options.labels[key] : key;
};
const unitSuffix = (unit) => unit ? ' ' + (unit === 'баллы' ? 'балл.' : unit) : '';
const unitOf = (work) => unitSuffix(work.report?.unit || (work.periods ? '₽' : ''));
const changeUnitOf = (work) => work.report?.changeUnit ? ' ' + work.report.changeUnit : unitOf(work);
const modelUnitOf = (work) => work.report?.modelUnit == null ? unitOf(work) : unitSuffix(work.report.modelUnit);
const aggregationLabels = { sum: 'Сумма', mean: 'Среднее', weighted_mean: 'Взвешенное среднее',
  ratio: 'Отношение сумм', share: 'Доля, %' };
const fmt = (value, unit) => esc(exact(value, unit));
const delta = (value, unit) => esc(signed(value, unit));
const compact = (value, unit) => esc(short(value, unit));
const endSentence = (text) => text.endsWith('.') ? text : text + '.';
const reportGap = (report, key, unit) => gapAmount(report[key], unit, report.decimal?.[key] ?? report[key]);
const gapMarkup = (gap) => gap.hint ? `<span class="gap-value" title="${esc(gap.hint)}">${esc(gap.label)}<span class="sr-only">. ${esc(gap.hint)}</span></span>`
  : esc(gap.label);
const statuses = { verified: 'Сверено с калькулятором', stable: 'Модельное объяснение устойчиво',
  caution: 'Проверьте качество модели', insufficient: 'Недостаточно данных', unavailable: 'Анализ недоступен' };
const statusBadge = (status) => `<span class="result-status ${esc(status ?? 'caution')}">${icon(['verified', 'stable'].includes(status) ? 'check' : 'info')}${statuses[status] ?? statuses.caution}</span>`;
export const reportTabs = (work) => work?.report?.mode === 'valuation'
  ? { ...(work.report.balance ? { balance: 'Баланс' } : {}),
      ...(work.report.balance && work.report.scenario === 'base' ? { structure: 'ML баланса' } : {}),
      contributions: 'Расчётный анализ', timeline: 'Динамика' }
  : { contributions: 'Вклады', importance: 'Важность', effects: 'Зависимости', interactions: 'Взаимодействия', quality: 'Качество' };
const reportUrl = (work, filename) => exportUrl(work, 'reports/' + work.report.analysisId + '/' + filename);
const stressOptions = (value) => Object.entries(codes).map(([key, label]) => option(key, label, value)).join('');
export const dateOpts = (dates, selected) => dates.map((value) => option(value, day(value), selected)).join('');
export const option = (key, label, selected) => `<option value="${esc(key)}"${key === selected ? ' selected' : ''}>${esc(label)}</option>`;
const heading = (title, note, action = '') => `<header class="page-heading"><div><h1>${title}</h1>${note ? `<p class="sub">${note}</p>` : ''}</div>${action}</header>`;
const h2 = (title, note) => `<div class="panel-head"><div><h2>${title}</h2>${note ? `<p class="note">${note}</p>` : ''}</div></div>`;
const link = (url, text) => `<a class="button small" href="${esc(url)}">${esc(text)}</a>`;
const assistantButton = `<button class="button small assistant-button" type="button" data-action="open-assistant" aria-haspopup="dialog">${icon('spark')}Спросить AI</button>`;
const uploadHistoryLink = (label, style = 'button small') => `<a class="${style}" href="#data" data-action="upload-history">${icon('upload')}${label}</a>`;
const empty = (title, body, actions = '') => `<section class="panel empty"><h2>${title}</h2><p class="sub">${body}</p>${actions ? `<div class="form-actions">${actions}</div>` : ''}</section>`;
const table = (heads, rows, label) => `${heads.length >= 3 ? `<p class="table-hint note" data-columns="${heads.length}">Таблицу можно листать вправо.</p>` : ''}
  <div class="table-wrap" tabindex="0" role="region" aria-label="${esc(label)}"><table class="datagrid" style="--columns:${heads.length}" aria-label="${esc(label)}">
  <thead><tr>${heads.map((head) => `<th scope="col" class="${head[1] ?? ''}">${head[0]}</th>`).join('')}</tr></thead>
  <tbody>${rows.join('')}</tbody></table></div>`;

function segments(action, selected, options, label, disabled = false, controls = '') {
  return `<div class="segmented motion-track" role="group" aria-label="${esc(label)}" data-motion-track="${esc(action)}">
    <span class="selection-pill" aria-hidden="true"></span>${options.map(([key, title]) =>
    `<button type="button" data-action="${action}" data-key="${key}" aria-pressed="${selected === key}"${controls ? ` aria-controls="${controls}"` : ''} ${disabled ? 'disabled' : ''}>${title}</button>`).join('')}</div>`;
}

export const metricName = (work) => {
  const { target, aggregationDetail: detail } = work.report;
  const label = titleOf(work, target);
  if (!detail) return label;
  if (['ratio', 'share'].includes(detail.kind)) return `${label} / ${titleOf(work, detail.column)}`;
  return `${detail.label} · ${label}`;
};
const metricQuestion = (work) => {
  if (work.report.target === 'npv') return 'Почему изменился NPV?';
  if (work.report.target === 'stress_delta') return 'Почему изменился эффект стресса?';
  return `Почему изменился показатель «${metricName(work)}»?`;
};

export function bridge(work) {
  const r = work.report;
  const unit = changeUnitOf(work);
  const quotient = r.aggregationDetail;
  const entry = quotient ? 'Вклад учитывает числитель и знаменатель этих наблюдений.' : 'Вклад равен их суммарному значению показателя на эту дату.';
  const exit = quotient ? 'Вклад учитывает вычитание их числителя и знаменателя.' : 'Вклад равен их начальному значению с обратным знаком.';
  const rows = [
    { key: 'added', label: work.periods ? 'Новые сделки' : 'Новые наблюдения',
      value: r.additions, description: `${n(r.added)} новых ID на конечную дату. ${entry}` },
    { key: 'removed', label: work.periods ? 'Выбывшие сделки' : 'Выбывшие наблюдения',
      value: r.exclusions, description: `${n(r.removed)} ID встречаются только на начальную дату. ${exit}` },
  ];
  rows.push(...(r.structuralEffects ?? []).map((item) => ({ ...item, key: 'structure:' + item.key,
    ...(item.key === 'representation_gap'
      ? { chartLabel: 'Округление', description: 'Поправка учитывает потерю точности при отображении крупных встречных вкладов.' }
      : { description: 'Расчётный вклад по общим наблюдениям. Он учтён отдельно от прогноза модели.' }) })));
  for (const factor of r.factors.slice(0, 4)) rows.push({
    ...factor, key: 'factor:' + factor.key, label: titleOf(work, factor.key),
    chartLabel: factor.key === 'discount_effect' && r.mode === 'valuation' ? 'Эффект кривой'
      : work.periods ? chartLabels[factor.key] : null,
  });
  const rest = r.factors.slice(4);
  if (rest.length) rows.push({
    key: 'other', label: 'Остальные факторы', chartLabel: 'Прочие', value: rest.reduce((total, item) => total + item.value, 0),
    description: 'Сумма остальных вкладов по наблюдениям, присутствующим на обе даты.',
  });
  rows.push(r.mode === 'valuation'
    ? { key: 'reconciliation', label: 'Расхождение с калькулятором', chartLabel: 'Расхождение', value: r.reconciliation,
        gap: reportGap(r, 'reconciliation', unit),
        description: 'Разница между фактическим изменением стоимости и суммой рассчитанных вкладов.' }
    : { key: 'residual', label: 'Изменение, не объяснённое моделью', chartLabel: 'Остаток модели', value: r.residual,
        gap: reportGap(r, 'residual', unit),
        description: 'Разница между фактическим изменением по общим ID и изменением прогноза модели.' });
  return rows;
}

export function factorDetails(state) {
  const { workspace: work, factor: key, generating } = state;
  const r = work.report;
  const unit = ['start', 'end'].includes(key) ? unitOf(work) : changeUnitOf(work);
  const items = bridge(work);
  const totals = [
    { key: 'start', label: 'Значение на начало периода', value: r.start, description: `Значение показателя на ${day(r.before)}.` },
    { key: 'end', label: 'Значение на конец периода', value: r.end, description: `Значение показателя на ${day(r.after)}.` },
  ];
  const modelFactor = r.factors.find((item) => 'factor:' + item.key === key);
  const item = [...items, ...totals].find((entry) => entry.key === key)
    ?? (modelFactor ? { ...modelFactor, key, label: titleOf(work, modelFactor.key) } : items[0]);
  const source = (target, title, detail = '') => `<button class="text-button" type="button" data-action="fact-source"
    data-key="${target}" data-detail="${detail}">${title}${icon('arrow')}</button>`;
  let summary = item.description ? `<p class="drawer-description">${esc(item.description)}</p>` : '';
  let body = '';
  let method = '';
  const detail = (name, content) => `<section class="factor-evidence"><h3>${name}</h3>${content}</section>`;
  if (modelFactor && r.mode === 'valuation') {
    const cash = modelFactor.key === 'cash_effect';
    const { v00, v10, v01, v11 } = r.states;
    const before = cash ? v10 - v00 : v01 - v00;
    const after = cash ? v11 - v01 : v11 - v10;
    summary = `<p class="drawer-description">${cash ? 'Вклад изменений в будущих платежах между датами, включая плановые погашения и переносы по срокам.'
      : 'Вклад изменения рыночной кривой в текущую стоимость договорных платежей.'}</p>`;
    body = detail('Два пересчёта вклада', `<dl class="drawer-dl"><dt>${cash ? 'При кривой на начало' : 'На потоках на начало'}</dt><dd>${delta(before, unit)}</dd>
      <dt>${cash ? 'При кривой на конец' : 'На потоках на конец'}</dt><dd>${delta(after, unit)}</dd></dl>
      <p class="note">Итоговый вклад равен среднему этих двух оценок.</p>`);
    if (cash && r.cashDetails) {
      const meaningful = r.cashDetails.parts.filter((part) => Math.abs(part.value) >= .005);
      body += detail('Из чего сложился вклад', `${meaningful.length ? `<dl class="drawer-dl">${meaningful.map((part) =>
        `<dt>${esc(part.label)}</dt><dd>${delta(part.value, unit)}</dd>`).join('')}</dl>` : ''}
        <p class="note">Проверено договорных условий для ${n(r.cashDetails.covered)} из ${n(r.cashDetails.common)} общих сделок.</p>`);
    } else if (cash) {
      body += `<button class="button small" type="button" data-action="diagnostics" ${generating ? 'disabled' : ''}>Разложить денежные потоки</button>`;
    }
    method = `<p class="note">По общим сделкам сначала меняют один набор условий, затем другой. Совместный эффект распределён между потоками и кривой.</p>`
      + source(cash ? '#cash-details' : '#valuation-detail', cash ? 'Детализация потоков и источник' : 'Четыре расчётных состояния');
  } else if (modelFactor) {
    const featureUnit = work.periods && Object.hasOwn(featureUnits, modelFactor.key) ? ' ' + featureUnits[modelFactor.key] : '';
    const show = (facts) => facts.kind === 'numeric'
      ? (facts.mean == null ? '—' : `${n(facts.mean)}${esc(featureUnit)}`)
      : (Object.entries(facts.levels).slice(0, 3).map(([level, count]) => `${esc(level)} · ${n(count)}`).join('<br>') || '—');
    const numeric = modelFactor.before.kind === 'numeric';
    const summaryLabel = numeric ? 'Среднее' : 'Частые категории';
    const meanChange = numeric && modelFactor.before.mean != null && modelFactor.after.mean != null
      ? `<dt>Изменение среднего</dt><dd>${delta(modelFactor.after.mean - modelFactor.before.mean, featureUnit === ' %' ? ' п.п.' : featureUnit)}</dd>` : '';
    const pairs = r.interactions.filter(pair => pair.stable).slice(0, 3).map((pair, index) => ({ ...pair, index }))
      .filter((pair) => [pair.a, pair.b].includes(modelFactor.key)).slice(0, 2);
    summary = `<p class="drawer-description">${esc((work.periods ? help[modelFactor.key] : null)
      ?? 'Вклад показывает, какую часть изменения прогноза модель относит к этому признаку.')}</p>`;
    body = detail('Значения признака', `<dl class="drawer-dl"><dt>${summaryLabel} · ${day(r.before)}</dt><dd>${show(modelFactor.before)}</dd>
      <dt>${summaryLabel} · ${day(r.after)}</dt><dd>${show(modelFactor.after)}</dd>${meanChange}</dl>`)
      + detail('Устойчивость вклада', `<p class="note">Диапазон по повторным выборкам ${delta(modelFactor.low, unit)} … ${endSentence(delta(modelFactor.high, unit))}</p>
      <p class="note">Знак совпал в ${n(modelFactor.signStability * 100)}% повторных выборок.</p>
      ${modelFactor.refits?.length ? `<p class="note">${modelFactor.refitSignMatches != null
        ? `Знак совпал в ${modelFactor.refitSignMatches} из ${modelFactor.refits.length} переобучений. ` : ''}Вклады при переобучении ${modelFactor.refits.map((value) => delta(value, unit)).join(' · ')}.</p>` : ''}
      `) + (pairs.length ? detail('Связанные пары', pairs.map((pair) => `<button class="text-button" type="button" data-action="fact-source"
        data-key="#interactions" data-detail="${pair.index}">${esc(titleOf(work, pair.a))} × ${esc(titleOf(work, pair.b))}${icon('arrow')}</button>`).join('')) : '');
    method = `<p class="note">${esc(r.model?.name ?? '')} оценивает изменение прогноза по ID, которые есть на обе даты. Это модельная связь.</p>`
      + source('#quality', 'Проверка качества модели');
  } else if (key === 'other') {
    body = detail('Состав вклада', `<dl class="drawer-dl">${r.factors.slice(4).map((factor) =>
      `<dt>${esc(titleOf(work, factor.key))}</dt><dd>${delta(factor.value, unit)}</dd>`).join('')}</dl>`);
    method = source('#quality', 'Проверка качества модели');
  } else if (key.startsWith('structure:')) {
    method = source('#analysis-methodology', 'Числитель и знаменатель', 'aggregation');
  } else {
    method = source(r.mode === 'valuation' ? '#valuation-detail' : '#quality', r.mode === 'valuation' ? 'Сверка с калькулятором' : 'Проверка качества модели');
  }
  if (r.mode === 'valuation' && ['added', 'removed', 'factor:cash_effect', 'factor:discount_effect'].includes(key)) {
    body += `<div class="factor-deals">${dealLink(key, 'Перейти к сделкам')}</div>`;
  }
  const dropdown = [totals[0], ...items, ...r.factors.slice(4).map((factor) => ({
    ...factor, key: 'factor:' + factor.key, label: titleOf(work, factor.key),
  })), totals[1]];
  const total = totals.includes(item);
  const amount = item.gap ? gapMarkup(item.gap) : total ? fmt(item.value, unit) : delta(item.value, unit);
  return `<div class="drawer-head"><span>Детали вклада</span><form method="dialog"><button class="icon-button" aria-label="Закрыть детали">${icon('close')}</button></form></div>
    <div class="drawer-body"><label class="field factor-menu">Компонент<select id="factor-select">${dropdown.map((entry) => option(entry.key, entry.label, item.key)).join('')}</select></label>
      <div class="factor-result"><h2 id="factor-title">${esc(item.label)}</h2>
        <p class="figure-value ${total || item.gap?.belowCent ? '' : tone(item.value)}">${amount}</p>
        <p class="note">${day(r.before)} — ${day(r.after)}</p>${summary}</div>
      ${body}<details class="details factor-method"><summary>Метод и источник</summary>${method}</details>
    </div>
    <footer class="drawer-footer"><button class="button primary" type="button" data-action="explain-factor" data-key="${esc(item.key)}" data-label="${esc(item.label)}">${icon('spark')}Объяснить с помощью AI</button></footer>`;
}

export function analysisChart(state) {
  const { workspace: work, factor, chart } = state;
  const r = work.report;
  if (chart === 'timeline') return reportTimeline(work, { overview: true });
  const rows = bridge(work);
  return waterfall({ start: r.start, end: r.end, active: factor,
    bars: rows.filter(row => row.key !== 'reconciliation' || (row.value && !row.gap.belowCent)),
    unit: unitOf(work), changeUnit: changeUnitOf(work), zeroScale: state.zeroScale,
    dates: [periodLabel(r.before), periodLabel(r.after)], metric: r.target === 'npv' && !r.aggregationDetail ? 'NPV' : '' });
}

const modeLabels = { valuation: 'Расчётный анализ', ml: 'Анализ зависимостей (ML)' };
export const reportChartTitles = { waterfall: 'Из чего сложилось изменение', timeline: 'Динамика показателя' };

function reportTimeline(work, { overview = false } = {}) {
  const r = work.report;
  const unit = unitOf(work);
  const history = r.timeline ?? [];
  const multipleYears = new Set(history.map(item => item.date.slice(0, 4))).size > 1;
  const points = history.map((item) => ({
    x: Date.parse(item.date), date: item.date, label: multipleYears ? day(item.date) : day(item.date).slice(0, 5), value: item.value,
    support: item.count, selected: [r.before, r.after].includes(item.date),
  }));
  return lineChart([{ name: titleOf(work, r.target), color: 'var(--chart-total)', points, area: overview }], {
    unit, title: overview ? 'Динамика показателя по отчётным датам' : 'История выбранного показателя',
    xLabel: 'Отчётная дата', yLabel: metricName(work) + (unit ? ' / ' + unit.trim() : ''),
    inspect: true, period: true, motionKey: [work.id, 'timeline', r.mode, r.target, r.scenario, ...points.map(item => item.date)].join(':'),
  });
}

const dateFormat = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
const periodLabel = (iso) => day(iso) ? dateFormat.format(new Date(iso)).replace(/\s*г\.$/, '').replace('.', '') : '';

function originLabel(work) {
  const demo = work.portfolioSource === 'synthetic' || work.periods?.some(item => item.curveSource === 'fixture');
  const label = demo ? 'Демоданные' : work.periods ? 'Снимки ZIP' : 'Таблица CSV';
  return `<button type="button" class="source-label${demo ? ' demo' : ''}" data-action="calculation-sources"
    title="Открыть источники расчёта">${label}</button>`;
}

function reportScope(work, showMode, structure) {
  const r = work.report;
  const curves = [...new Set(work.periods?.filter((item) => item.date === r.before || item.date === r.after)
    .map((item) => curveSources[item.curveSource] ?? 'Сохранённые кривые') ?? [])];
  const source = work.periods ? [portfolioSources[work.portfolioSource] ?? 'Загруженные сделки', ...curves].join(' · ')
    : work.filename ?? 'Загруженный CSV';
  return `<ul class="report-scope" aria-label="Применённые параметры">
    <li>${day(r.before)} — ${day(r.after)}</li><li title="${esc(source)}">${esc(source)}</li>
    ${showMode ? `<li data-report-mode="${modeLabels[r.mode] ?? modeLabels.ml}">${structure ? 'ML баланса' : modeLabels[r.mode] ?? modeLabels.ml}</li>` : ''}
    ${r.aggregationDetail ? `<li>${esc(r.aggregationDetail.label)}</li>` : ''}
  </ul>`;
}

function resultDifference(report, unit) {
  const valuation = report.mode === 'valuation';
  return { label: valuation ? 'Расхождение' : 'Остаток модели',
    gap: reportGap(report, valuation ? 'reconciliation' : 'residual', unit),
    hint: valuation ? 'Разница между фактическим изменением стоимости и суммой вкладов.'
      : 'Разница между наблюдаемым изменением по общим ID и изменением прогноза.' };
}

function contributionRows(work) {
  const rows = bridge(work);
  return [...rows.slice(0, 2 + (work.report.structuralEffects?.length ?? 0)), ...work.report.factors.map((factor) => ({
    ...factor, key: 'factor:' + factor.key, label: titleOf(work, factor.key),
    chartLabel: factor.key === 'discount_effect' && work.report.mode === 'valuation' ? 'Эффект кривой' : undefined,
  }))];
}

function relativeChange(report) {
  if (report.mode === 'valuation' && report.target === 'npv') {
    return Math.abs(report.start) >= .01 ? 100 * report.change / Math.abs(report.start) : null;
  }
  return report.aggregation !== 'share' && report.start > Math.max(.01, Math.abs(report.end) * 1e-9) && report.end >= 0
    ? 100 * report.change / report.start : null;
}

function contributionTable(work) {
  const r = work.report;
  const unit = unitOf(work);
  const tail = bridge(work).at(-1);
  const percent = relativeChange(r);
  const relative = percent === null ? '' : ` Изменение за период ${esc(signed(percent, ' %'))}.`;
  const rows = [{ key: 'start', label: 'На начало периода', value: r.start },
    ...contributionRows(work), tail, { key: 'end', label: 'На конец периода', value: r.end }];
  return h2('Полное разложение', `${n(r.matched)} общих, ${n(r.added)} новых, ${n(r.removed)} выбывших.${relative}`)
    + table([['Компонент'], ['Значение', 'num']], rows.map(({ key, label, value }) =>
      `<tr data-link-key="${esc(key)}"><th scope="row"><button type="button" class="ghost" data-action="factor" data-key="${esc(key)}">${esc(label)}</button></th>
        <td class="num ${key === tail.key || key === 'start' || key === 'end' ? '' : tone(value)}">${key === tail.key ? gapMarkup(tail.gap) : fmt(value, ['start', 'end'].includes(key) ? unit : changeUnitOf(work))}</td></tr>`), 'Полное разложение');
}

function rankedDrivers(work) {
  return contributionRows(work).filter(row => Number.isFinite(row.value))
    .sort((a, b) => Math.abs(b.value) - Math.abs(a.value));
}

// The direction of a net change may differ from that of the largest individual effect.
export function driverReading(work, key) {
  const r = work.report;
  const rows = rankedDrivers(work);
  if (key) {
    const total = ['start', 'end'].includes(key);
    const item = total ? { label: key === 'start' ? 'На начало периода' : 'На конец периода', value: r[key] }
      : bridge(work).find(row => row.key === key) ?? rows.find(row => row.key === key);
    if (item) {
      const amount = item.gap ? gapMarkup(item.gap) : total ? fmt(item.value, unitOf(work)) : delta(item.value, changeUnitOf(work));
      const count = key === 'added' ? r.added : key === 'removed' ? r.removed
        : r.mode === 'valuation' && key.startsWith('factor:') ? r.matched : null;
      const noun = !work.periods ? 'Наблюдений' : key.startsWith('factor:') ? 'Общих сделок' : 'Сделок';
      const detail = Number.isFinite(count) ? ' · ' + noun + ' ' + n(count) : '';
      return `${icon('info')}<p>${esc(item.label)} <strong class="driver-amount ${tone(item.value)}">${amount}</strong>${detail}</p>`;
    }
  }
  const direction = Math.sign(r.change);
  const primary = rows.find(row => direction * row.value > 0);
  const offset = rows.find(row => direction * row.value < 0);
  const model = r.mode === 'ml';
  let text;
  if (!direction) text = 'Итоговое значение за период не изменилось.';
  else if (model && (!primary || Math.abs(r.residual) > Math.abs(rows[0].value))) {
    text = 'Необъяснённый остаток превышает вклад отдельных факторов. Оцените качество модели перед интерпретацией.';
  } else if (primary) {
    const movement = direction > 0 ? 'рост' : 'снижение';
    const drivers = {
      added: work.periods ? 'Новые сделки' : 'Новые наблюдения',
      removed: work.periods ? 'Выбывшие сделки' : 'Выбывшие наблюдения',
      ...(!model && {
        'factor:cash_effect': 'Изменения платежей по действующим сделкам',
        'factor:discount_effect': 'Изменения коэффициентов дисконтирования',
      }),
    };
    if (drivers[primary.key]) text = `${drivers[primary.key]} внесли наибольший вклад в ${movement}.`;
    else text = `Модель связывает ${movement} прежде всего с фактором «${esc(primary.label)}».`;
    if (offset) text += drivers[offset.key]
      ? ` ${drivers[offset.key]} сдержали ${movement}.` : ` Фактор «${esc(offset.label)}» сдержал ${movement}.`;
  } else text = 'Сравните изменение показателя с расхождением в расчёте.';
  return `${icon('info')}<p>${text}</p>`;
}

function driverOverview(work, active) {
  const reading = `<div class="driver-reading" aria-live="polite">${driverReading(work, active)}</div>`;
  const research = `<button type="button" class="text-button" data-action="research">Подробный анализ${icon('arrow')}</button>`;
  if (work.report.balance) {
    return `<aside class="driver-overview balance-reading" aria-label="Детали вкладов">${reading}${research}</aside>`;
  }
  const rows = rankedDrivers(work);
  const max = Math.abs(rows[0]?.value) || 1;
  const change = Math.abs(work.report.change);
  const unit = changeUnitOf(work);
  return `<aside class="driver-overview" aria-label="Детали вкладов">
    ${reading}
    <div class="driver-head"><h2>Факторы</h2>${research}</div>
    <div class="driver-links">
      <div class="driver-key"><b>№</b><span>Фактор</span><strong>Вклад${unit ? ', ' + esc(unit.trim()) : ''}</strong>
        <em tabindex="0" title="Вклад со знаком в процентах от абсолютного изменения показателя. При нулевом изменении доля не определяется.">Доля изменения</em></div>
      ${rows.map(({ key, value, label, chartLabel }, index) => {
        const part = change ? 100 * value / change : null;
        return `<button class="driver-row ${tone(value)}" type="button" data-action="factor" data-key="${esc(key)}"
          aria-pressed="${active === key}" aria-haspopup="dialog">
          <b aria-hidden="true">${index + 1}</b><span>${esc(label)}${chartLabel && chartLabel !== label ? `<small>На графике: ${esc(chartLabel)}</small>` : ''}</span>
          <strong>${delta(value, unit)}</strong><em>${delta(part, ' %')}</em>
          <i aria-hidden="true" style="--share:${50 * Math.abs(value) / max}%"></i>${icon('chevron')}
        </button>`;
      }).join('')}
    </div>
  </aside>`;
}

function aggregationFields(work, prefs, target) {
  const kind = prefs.aggregation ?? 'sum';
  const field = kind === 'weighted_mean' ? 'weightColumn' : ['ratio', 'share'].includes(kind) ? 'denominatorColumn' : '';
  const label = field === 'weightColumn' ? 'Вес' : 'Знаменатель';
  const columns = (work.profile.columns ?? []).filter((col) => col.kind === 'numeric'
    && ![target, prefs.dateColumn, prefs.idColumn].includes(col.name));
  return `<label class="field">Агрегация<select name="aggregation" data-column="aggregation" aria-label="Агрегация">
    ${Object.entries(aggregationLabels).map(([key, text]) => option(key, text, kind)).join('')}</select></label>
    ${field ? `<label class="field">${label}<select name="${field}" data-column="${field}" aria-label="${label}" required>
      ${option('', 'Выберите колонку', prefs[field] ?? '')}${columns.map(({ name }) => option(name, titleOf(work, name), prefs[field])).join('')}</select></label>` : ''}`;
}

export function comparisonPanel(state) {
  const work = state.workspace;
  const r = work.report;
  const draft = state.comparison ?? {};
  const mode = draft.mode ?? r.mode ?? 'ml';
  const available = mode === 'valuation' ? ['npv', 'stress_delta'] : work.options.targets;
  const target = available.includes(draft.target ?? r.target) ? (draft.target ?? r.target) : available[0];
  const prefs = { ...work.options, ...r.settings, ...draft };
  const scenario = (Object.hasOwn(codes, draft.scenario) && draft.scenario)
    || (Object.hasOwn(codes, r.scenario) && r.scenario) || (Object.hasOwn(codes, work.scenario) && work.scenario) || 'parallel_up';
  return `<header class="drawer-head"><h2 id="settings-title">Изменить параметры</h2>
      <form method="dialog"><button class="icon-button" aria-label="Закрыть параметры">${icon('close')}</button></form></header>
    <form id="compare-form" aria-labelledby="settings-title">
      <div class="settings-fields">
        <input type="hidden" name="mode" value="${mode}">
        <p class="note">${mode === 'valuation' ? 'Для анализа структуры баланса по модели выберите NPV базы.'
          : work.periods ? 'Оценка зависимостей по отдельным сделкам.' : 'Анализ зависимостей по загруженной таблице.'}</p>
        <label class="field">${['ratio', 'share'].includes(prefs.aggregation) && mode === 'ml' ? 'Числитель' : 'Показатель'}<select id="metric" name="target">${available.map((key) =>
          option(key, key === 'stress_delta' ? 'ΔPV стресса к базе' : titleOf(work, key), target)).join('')}</select></label>
        ${mode === 'ml' ? aggregationFields(work, prefs, target) : ''}
        ${mode === 'ml' && !work.periods && prefs.aggregation !== 'share'
          ? `<label class="field">Единица измерения<input name="unit" maxlength="20" value="${esc(draft.unit ?? (r.aggregation === 'share' ? '' : prefs.unit ?? ''))}"></label>` : ''}
        <div class="form-grid settings-dates">
          <label class="field">Начальная дата<select id="from" name="before">${dateOpts(r.profile.dates, draft.before ?? r.before)}</select></label>
          <label class="field">Конечная дата<select id="to" name="after">${dateOpts(r.profile.dates, draft.after ?? r.after)}</select></label>
        </div>
        ${target === 'stress_delta' && work.periods ? `<label class="field">Стресс-сценарий<select name="scenario" id="analysis-scenario">${stressOptions(scenario)}</select></label>` : ''}
      </div>
      <footer class="drawer-footer"><button class="button primary" type="submit" ${state.generating ? 'disabled' : ''}>Рассчитать вклады</button></footer>
    </form>`;
}

export function methodologyContent(work) {
  const r = work.report;
  const description = r.mode === 'valuation'
    ? 'Знак CF зависит от стороны сделки. По общим ID одни и те же относительные бакеты оцениваются с потоками и весами обеих дат. Вес для стресса равен разнице коэффициентов дисконтирования стресса и базы.'
    : 'Модель обучается на датах раньше начала сравнения. TreeSHAP применяется к деревьям, Ridge использует коэффициенты, прогноз медианы даёт нулевые вклады. Суммы считаются по общим ID.';
  const equations = r.mode === 'valuation'
    ? ['Vᵢⱼ = Σ CFᵢ(b) × wⱼ(b)',
        'C_CF = [(V₁₀ − V₀₀) + (V₁₁ − V₀₁)] / 2',
        'C_DF = [(V₀₁ − V₀₀) + (V₁₁ − V₁₀)] / 2',
        'I = V₁₁ − V₁₀ − V₀₁ + V₀₀',
        'Изменение = новые + выбывшие + C_CF + C_DF + невязка']
    : r.aggregationDetail ? ['A = k × N / D',
        'ΔA = α × ΔN + β × ΔD',
        'α = k × (1/D₀ + 1/D₁) / 2',
        'β = −k × (N₀ + N₁) / (2 × D₀ × D₁)',
        'Изменение = новые + выбывшие + веса или знаменатель + ΔA модели + остаток']
    : ['Cⱼ = Σᵢ [SHAPⱼ(xᵢ₁) − SHAPⱼ(xᵢ₀)]',
        'ΔY_model = Σᵢ [f(xᵢ₁) − f(xᵢ₀)]',
        'Численная невязка = ΔY_model − Σⱼ Cⱼ',
        'Остаток = наблюдаемое изменение по общим ID − ΔY_model',
        'Изменение = новые + выбывшие + ΔY_model + остаток'];
  const exports = r.analysisId ? `<div class="data-actions report-downloads">
    <a class="button small" data-report-download href="${reportUrl(work, 'analysis.html')}">Отчёт HTML</a>
    ${link(reportUrl(work, 'factors.csv'), 'Вклады CSV')}
    ${r.mode === 'valuation' ? link(reportUrl(work, 'analysis.json'), 'Расчёт JSON')
      + link(reportUrl(work, 'deal-attribution.csv'), 'Сделки CSV')
      + (r.cashDetails ? link(reportUrl(work, 'cash-details.csv'), 'Потоки CSV') : '') : ''}</div>
    <label class="check"><input type="checkbox" id="report-with-summary" checked> Включить сохранённое резюме в отчёт</label>
    <p class="note">Ревизия отчёта <code class="mono">${esc(r.analysisId)}</code></p>` : '';
  const metricTotals = r.aggregationDetail;
  const valuation = r.mode === 'valuation';
  const formulas = `<details class="details" id="method-formulas"><summary>${valuation ? 'NPV, дисконтирование и метод Шепли' : 'Формулы разложения и агрегация'}</summary>
    ${valuation ? '<p>NPV = Σ CF × DF. Платежи активов учитываем со знаком плюс, пассивов со знаком минус. Индексы 0 и 1 обозначают начало и конец периода.</p>' : ''}
    <p>${description}</p><pre class="formula">${esc(equations.join('\n'))}</pre>
    ${valuation ? `<p>Метод Шепли усредняет два порядка замены потоков и весов. Каждый фактор получает половину совместного эффекта I.</p>
      <p>Для детализации изменения условий калькулятор проверяет восемь сочетаний остатка, ставки и графика со сроком. Вклады усредняются по шести порядкам замены.
        ${r.cashDetails ? `Число проверочных запусков C++ в этом расчёте — ${n(r.cashDetails.recalculations)}.` : ''}</p>` : ''}
    ${metricTotals ? `<div id="aggregation-detail">${table([['Снимок'], ['Числитель', 'num'], ['Знаменатель', 'num']],
      [['before', r.before], ['after', r.after]].map(([key, date]) => `<tr><th scope="row">${day(date)}</th>
        <td class="num">${n(Number(metricTotals[key].numerator))}</td><td class="num">${n(Number(metricTotals[key].denominator))}</td></tr>`),
      'Состав агрегированного показателя')}</div>` : ''}
    </details>`;
  const balance = !r.balance ? '' : `<details class="details" id="method-balance"><summary>Состав баланса, средние ставки и сроки</summary>
      <p>Новые ID есть только в конечном снимке, выбывшие — только в начальном. Общие присутствуют на обе даты. Вклад новых равен их конечной стоимости, выбывших — начальной с обратным знаком.</p>
      <p>Среднее по стороне = Σ (значение × |остаток|) / Σ |остаток|. Срок измеряется в днях от даты снимка до погашения. Исключаем выбывших, учитываем веса, календарный сдвиг и изменение условий общих сделок, добавляем новые.</p>
      <p>Изменения ставок даны в процентных пунктах. Процент изменения NPV рассчитан к модулю начального NPV, если он составляет хотя бы копейку.</p>
    </details>`;
  const models = `<details class="details" id="method-models"><summary>Модели, SHAP, ALE и ограничения</summary>
    ${r.balance ? `<p>Оба портфеля оцениваем на начальной кривой. Изменение чистого остатка равно изменению долга по активам за вычетом изменения по пассивам.
      Модель оценивает поправку к этой сумме. Факт минус оценка даёт необъяснённый остаток. Процент равен отношению модулей остатка и факта, если факт по модулю не меньше копейки.</p>
      <p>Рыночная переоценка конечных потоков дополняет факт при начальной кривой до полного изменения NPV. Это последовательное разложение. В расчётном анализе совместный эффект распределяется по Шепли.</p>
      <p>Одно наблюдение — переход портфеля за интервал. Используем восемь непересекающихся временных блоков минимум по десять наблюдений. Подбор идёт на прошлых периодах с расширением окна обучения. Последние два блока отложены для контроля. При разнице MAE до 1% от минимума предпочтение получают медиана, затем Ridge.</p>` : ''}
    <p>Ridge — линейная регрессия со штрафом на величину коэффициентов. Extra Trees усредняет прогнозы деревьев со случайными порогами, чтобы выявить нелинейности и взаимодействия.</p>
    <p>SHAP распределяет отклонение от базовой оценки между признаками. У Ridge это коэффициент с учётом масштаба, умноженный на отклонение от среднего обучения. У деревьев используется TreeSHAP. Для медианы все вклады нулевые.</p>
    ${r.balance ? `<p>В ML баланса SHAP на контроле измеряется в ₽ на 1 млн ₽ начальных остатков, цвет сравнивает значения внутри одного признака. Локальные вклады пересчитаны в рубли выбранного портфеля. Базовая поправка и вклады всех отобранных признаков дают поправку модели.</p>
      <p>Дополнительные признаки — конечные сроки обеих сторон, доля активов на начало, изменения долга общих активов и пассивов, оценки процентов и дисконта.</p>` : ''}
    <p>ALE накапливает средние разности прогнозов на границах интервалов и центрирует результат. Для категорий сравниваем средние вклады. Коррелирующие признаки могут делить важность. Эти связи не доказывают причинность.</p>
    <p>Парные эффекты уже распределены внутри вкладов, повторно их не складываем. Ошибки на будущих периодах могут отличаться от контрольных.</p>
    </details>`;
  const sources = `<details class="details" id="method-sources"><summary>Источники данных и воспроизводимость</summary>
    ${reportScope(work, false, false)}
    ${r.structureML ? `<p>${r.structureML.synthetic ? 'Учебные портфели оценены по одной начальной кривой на ' + day(r.before) + '.' : 'Для каждого исторического интервала использована его начальная кривая.'}</p>` : ''}
    <div class="data-actions"><a class="text-button" href="#data" data-action="calculation-sources">${work.periods ? 'Источники расчёта' : 'Профиль данных'}</a>
      <a class="text-button" href="https://github.com/EconomCapital322/econom-capital/blob/main/factor-analysis/docs/methodology.md">Полная методология</a></div>
    </details>`;
  return `<div class="methodology-intro">${formulas}${balance}
    ${valuation ? valuationDetail(work) : ''}${models}${studyMethod(r.structureML, table)}${sources}
    </div>${exports}`;
}

function analysisHeader(state) {
  const { workspace: work, view } = state;
  const tabs = [['overview', 'Обзор'], ['research', 'Исследование'], ['method', 'Методика']];
  const levels = tabs.map(([action, label]) => {
    const current = view === (action === 'research' ? 'details' : action);
    const back = action === 'overview' && !current ? ' aria-label="К обзору"' : '';
    return `<button type="button" data-action="${action}" aria-pressed="${current}"${back}>${label}</button>`;
  }).join('');
  return `<header class="overview-header">
    <div class="analysis-levels" role="group" aria-label="Факторный анализ">${levels}</div>
    <div class="overview-tools">${originLabel(work)}
      ${work.periods && work.report.mode === 'ml' ? `<button type="button" class="text-button" data-action="change-mode" data-key="valuation">К расчёту</button>
        <button type="button" class="text-button" data-action="change-mode" data-key="structure">ML баланса</button>` : ''}
      <button class="button small" type="button" data-action="edit-parameters" aria-label="Изменить параметры" title="Изменить параметры">
        ${icon('sliders')}<span>Параметры</span></button>
    </div></header>`;
}

function reportSummary(work) {
  const r = work.report;
  const unit = unitOf(work);
  const changeUnit = changeUnitOf(work);
  const numberKey = `${r.mode}:${r.target}:${r.scenario ?? 'base'}:${unit}`;
  const difference = resultDifference(r, changeUnit);
  const relative = relativeChange(r);
  const period = (key, date) => `<div><dt><span class="period-role">${key === 'start' ? 'Начало' : 'Конец'}</span><time datetime="${esc(date)}">${periodLabel(date)}</time></dt>
    <dd tabindex="0" title="${fmt(r[key], unit)}">${numberMarkup(numberKey + ':' + key, r[key], unit, 'level')}</dd></div>`;
  const check = r.mode === 'ml'
    ? `<button type="button" class="quality-link" data-action="fact-source" data-key="#quality" title="Открыть проверку качества модели">${statusBadge(r.status)}${icon('chevron')}</button>`
    : statusBadge(r.status);
  return `<section class="report-summary" aria-label="Итог сравнения">
    <div class="report-hero">
      <h2 class="hero-title" aria-label="${esc(metricName(work))}">Изменение ${esc(metricName(work))}</h2>
      <div class="hero-line"><strong class="hero-value" tabindex="0" title="${delta(r.change, changeUnit)}">${numberMarkup(numberKey + ':change', r.change, changeUnit, 'headline')}</strong>
      ${relative === null ? (r.target === 'npv' ? '<span class="relative-change" title="Начальное значение меньше копейки по модулю">— %</span>' : '') :
        `<span class="relative-change ${tone(relative)}" title="К модулю начального значения">${delta(relative, ' %')}${relative ? icon('trend') : ''}</span>`}</div>
    </div>
    <dl class="period-figures">${period('start', r.before)}${period('end', r.after)}</dl>
    <div class="result-check" role="group" aria-label="Проверка результата">${check}
      <button type="button" class="difference" data-action="factor" data-key="${r.mode === 'valuation' ? 'reconciliation' : 'residual'}" aria-haspopup="dialog" title="${difference.hint}">${difference.label} <strong>${gapMarkup(difference.gap)}</strong></button></div>
  </section>`;
}

export function analysisPage(state) {
  const { workspace: work, factor, chart, view, tab } = state;
  if (!work?.report) {
    if (work) return heading('Факторный анализ', '') + empty('Проверьте настройки таблицы',
      esc(work.setupError || 'Укажите дату, ID и показатель для анализа.'), link('#data', 'Настроить данные'));
    return heading('Факторный анализ', '') + `<section class="start-analysis report-sheet">
      <div><h2>Подготовьте историю портфеля</h2><p class="sub">Сравните две даты и разберите, как сделки, платежи и ставки повлияли на NPV.</p>
        <div class="form-actions"><a href="#portfolio" data-action="new-run" class="button primary">Создать тестовый портфель${icon('arrow')}</a>
          ${link('#data', 'Загрузить историю')}</div></div>
      <div><h2>Демонстрационный расчёт</h2><p class="sub">Синтетические сделки за семь дат и учебные кривые. Подключение к MOEX не требуется.</p>
        <button type="button" class="text-button" data-action="demo" ${state.generating ? 'disabled' : ''}>Рассчитать демопример${icon('arrow')}</button></div>
      </section>
      <section class="workflow" aria-labelledby="workflow-title"><h2 class="workflow-title" id="workflow-title">Как устроен расчёт</h2>
        <ol class="workflow-steps">
          <li><a href="#curves"><b>1</b><strong>Кривые доходности</strong><span>Ставки MOEX, базовая и шесть стрессовых кривых</span></a></li>
          <li><a href="#portfolio"><b>2</b><strong>Портфель</strong><span>Сделки и договорные платежи на отчётные даты</span></a></li>
          <li><a href="#scenarios"><b>3</b><strong>Стресс-сценарии</strong><span>PV базы и ΔPV для шести шоков ставок</span></a></li>
          <li aria-current="step"><div><b>4</b><strong>Факторный анализ</strong><span>Что изменило NPV между двумя датами</span></div></li>
        </ol></section>`;
  }
  const r = work.report;
  const header = analysisHeader(state);
  const scope = reportScope(work, view !== 'overview' || !work.periods, view === 'details' && tab === 'structure');
  if (view === 'method' || view === 'details') {
    const method = view === 'method';
    const menu = Object.entries(reportTabs(work)).map(([key, label]) =>
      `<button type="button" data-action="tab" data-key="${key}" aria-pressed="${tab === key}">${label}</button>`).join('');
    return `<div class="report-layout research-view">${heading('Факторный анализ', '')}${header}
      <section class="report-sheet research-sheet">
        <header class="report-header"><div><h2 class="report-title">${method ? 'Методика расчёта' : 'Подробный анализ'} · ${esc(metricName(work))}</h2>
          ${scope}</div>${assistantButton}</header>
        ${method ? `<section id="analysis-methodology"><div id="methodology-body">${methodologyContent(work)}</div></section>` : `
          <section id="analysis-tabs" aria-label="Детали факторного анализа">
            <div class="tabs motion-track" role="group" aria-label="Разделы аналитики" data-motion-track="report-tabs"><span class="selection-pill" aria-hidden="true"></span>${menu}</div>
            <div class="tab-body" id="tab-body">${analysisTab(state)}</div>
          </section>`}
      </section></div>`;
  }
  const charts = [['waterfall', 'Водопад'], ['timeline', 'Динамика']];
  return `<div class="report-layout">${heading('Факторный анализ', '')}${header}
    <div class="report-sheet overview-sheet">
      ${reportSummary(work)}
      <section class="attribution" id="waterfall">
        <header class="chart-head"><div class="chart-title"><h2 id="overview-chart-title">${reportChartTitles[chart]}</h2>
          ${chart === 'timeline' ? '' : `<ul class="chart-key" aria-label="Обозначения"><li><i class="key-total"></i>Значение на дату</li><li><i class="key-up"></i>Увеличили показатель</li><li><i class="key-down"></i>Уменьшили показатель</li></ul>`}</div>
          <div class="chart-tools">
          ${r.balance ? '' : segments('analysis-chart', chart, charts, 'Вид графика', false, 'bridge-chart')}
          ${expandChart('#bridge-chart')}</div></header>
        <div id="bridge-chart" data-chart-title="${reportChartTitles[chart]}" data-chart-scope="${esc(r.analysisId)}" data-view="${chart}">${analysisChart(state)}</div>
        ${driverOverview(work, factor)}
      </section>
      ${r.balance ? balanceOverview(r) : ''}
      <footer class="report-actions">${scope}${assistantButton}</footer>
    </div>
  </div>`;
}

function dealLink(key, text) {
  const group = key.startsWith('factor:') ? 'common' : key;
  const sort = { 'factor:cash_effect': 'cash', 'factor:discount_effect': 'discount' }[key] ?? 'change';
  return `<button type="button" class="text-button" data-action="balance-deals" data-side="" data-key="${group}"
    data-sort="${sort}">${text}${icon('arrow')}</button>`;
}

function calculationPanel(state) {
  const work = state.workspace;
  const r = work.report;
  const unit = unitOf(work);
  const rows = contributionRows(work);
  const max = Math.max(...rows.map(item => Math.abs(item.value))) || 1;
  const parts = rows.map(({ key, value, label }) => {
    const count = key === 'added' ? r.added : key === 'removed' ? r.removed : r.matched;
    const title = key === 'factor:discount_effect' ? 'Коэффициенты дисконтирования' : label;
    const width = Math.abs(value) * 50 / max;
    return `<div class="calculation-row ${tone(value)}">
      <button type="button" class="ghost" data-action="factor" data-key="${esc(key)}" aria-haspopup="dialog">${esc(title)}</button>
      <div class="factor-track" title="${esc(title)} · ${delta(value, unit)}"><i style="left:${value < 0 ? 50 - width : 50}%;width:${width}%"></i></div>
      <strong>${delta(value, unit)}</strong>${dealLink(key, 'Сделки · ' + n(count))}</div>`;
  });
  return `<section class="calculation" aria-label="Полное разложение">
    <header class="study-head"><h2>Изменение ${esc(metricName(work))}</h2><strong class="${tone(r.change)}">${delta(r.change, unit)}</strong></header>
    ${parts.join('')}
    <div class="calc-check">${statusBadge(r.status)}
      <button class="text-button" type="button" data-action="fact-source" data-key="#valuation-detail">Расхождение ${gapMarkup(reportGap(r, 'reconciliation', unit))}${icon('arrow')}</button></div>
    ${r.balance ? sideValuations(r, table) : ''}
    <details class="details" id="calculation-deals"><summary>Найти сделку и посмотреть платежи</summary>${instrumentPanel(work)}</details>
    <details class="details" id="calculation-cash"><summary>Детализация денежных потоков</summary>${cashFlowDetail(work, unit, state.generating)}</details>
  </section>`;
}

function cashFlowDetail(work, unit, busy) {
  const detail = work.report.cashDetails;
  if (!detail) return `<section class="diagnostic-detail" id="cash-details">
    <p class="note">Погашения, перенос сроков и изменения условий по общим сделкам.</p>
    <button type="button" data-action="diagnostics" class="button primary" ${busy ? 'disabled' : ''}>Разложить денежные потоки</button></section>`;
  const structureLabels = { ASSET: 'Активы', LIABILITY: 'Обязательства', FIXED: 'Фиксированная ставка', FLOAT: 'Плавающая ставка',
    ANN: 'Аннуитет', RGM: 'Равномерное погашение', SIMPLE: 'Основной долг в конце' };
  const structureNames = { side: 'Сторона', discriminator: 'Схема', rate_type_cd: 'Ставка' };
  return `<section class="diagnostic-detail" id="cash-details">
    <p class="note">Договорные условия проверены для ${detail.covered} из ${detail.common} общих сделок.</p>
    ${detail.message ? `<p class="status warn">${esc(detail.message)}</p><button type="button" data-action="diagnostics" class="button" ${busy ? 'disabled' : ''}>Повторить проверку в C++</button>` : ''}
    ${table([['Компонент'], ['Вклад', 'num']], detail.parts.map((part) => `<tr><th scope="row">${esc(part.label)}</th><td class="num">${delta(part.value, unit)}</td></tr>`), 'Вклады в изменение денежных потоков')}
    <p class="note">Платежи за прошедший период взяты из прежнего договорного графика. Вклад новых ID уже учтён отдельно на основном графике.</p>
    <details class="details"><summary>Изменение состава портфеля</summary><p class="note">Новых ID ${detail.newlyIssued.added}. Из них ${detail.newlyIssued.count} имеют дату выдачи в интервале. Их остаток на конец с учётом стороны сделки ${endSentence(fmt(detail.newlyIssued.signedBalance, unit))}</p>
      ${table([['Группа'], ['Сделок в начале', 'num'], ['Сделок в конце', 'num'], ['Остаток в начале', 'num'], ['Остаток в конце', 'num']],
        detail.structure.map((item) => `<tr><th scope="row">${esc(structureNames[item.field])} · ${esc(structureLabels[item.label] ?? item.label ?? '—')}</th>
        <td class="num">${item.before}</td><td class="num">${item.after}</td><td class="num">${fmt(item.signedBalanceBefore, unit)}</td><td class="num">${fmt(item.signedBalanceAfter, unit)}</td></tr>`), 'Структура портфеля')}</details>
    ${detail.excluded.length ? `<details class="details"><summary>Почему часть сделок сгруппирована</summary><ul class="inline-notes">${detail.excluded.map((item) => `<li>${esc(item.reason)} · ${item.count}</li>`).join('')}</ul></details>` : ''}
    </section>`;
}

function instrumentPanel(work) {
  const r = work.report;
  return `<section class="deal-attribution" id="deal-attribution" aria-labelledby="deal-attribution-title">
    <header class="panel-head"><div><h2 id="deal-attribution-title">Вклады по сделкам</h2>
      <p class="note">${day(r.before)} — ${day(r.after)}. Откройте сделку, чтобы посмотреть договорные платежи.</p></div>
      </header>
    <form id="deal-attribution-form" class="instrument-filter" role="search" aria-label="Найти вклад сделки">
      <label class="field">ID сделки<input name="q" type="search" maxlength="120" placeholder="Например, 120"></label>
      <label class="field">Состав<select name="group"><option value="">Все сделки</option><option value="common">Общие</option>
        <option value="added">Новые</option><option value="removed">Выбывшие</option></select></label>
      <label class="field">Сторона<select name="side"><option value="">Обе стороны</option>
        <option value="ASSET">Активы</option><option value="LIABILITY">Пассивы</option></select></label>
      <label class="field">Сортировка<select name="sort"><option value="change">По модулю изменения</option>
        <option value="cash">По модулю вклада потоков</option><option value="discount">По модулю вклада весов</option>
        <option value="id">По ID</option></select></label>
      <button class="button primary" type="submit">Найти</button>
    </form>
    <div id="deal-attribution-results" aria-busy="true"><p class="note" role="status">Загружаем вклады…</p></div></section>`;
}

export function instrumentResults(work, data) {
  if (!data.rows.length) return '<p class="note" role="status">По этому запросу сделок нет. Измените ID или состав выборки.</p>';
  const unit = unitOf(work);
  const fields = ['start', 'end', 'change', 'cash', 'discount', 'composition', 'reconciliation'];
  const metric = work.report.target === 'stress_delta' ? 'ΔPV' : 'PV';
  const labels = { common: 'Общая', added: 'Новая', removed: 'Выбывшая' };
  const sides = { ASSET: 'Актив', LIABILITY: 'Обязательство' };
  const rows = data.rows.map((row) => {
    const date = row.group === 'removed' ? work.report.before : work.report.after;
    const pair = (key, suffix) => ['Before', 'After'].map(end => {
      const value = row[key + end];
      return value == null ? '—' : fmt(Number(value), suffix);
    }).join(' → ');
    return `<tr><th scope="row"><button class="text-button" type="button" data-action="flow" data-key="${esc(row.id)}"
      data-date="${date}" aria-label="Платежи по сделке ${esc(row.id)}">${esc(row.id)}</button></th>
      <td>${sides[row.side]} · ${labels[row.group]}</td>
      <td class="num">${pair('balance', ' ₽')}</td><td class="num">${pair('rate', ' %')}</td><td class="num">${pair('days', ' дн.')}</td>
      ${fields.map((key) => `<td class="num ${key === 'change' ? tone(row[key]) : ''}" title="${esc(row[key])}">${esc(signedDecimal(row[key], unit))}</td>`).join('')}</tr>`;
  });
  return table([['ID сделки'], ['Состав'], ['Остаток, начало → конец', 'num'], ['Ставка', 'num'], ['До погашения', 'num'],
    [`${metric} в начале`, 'num'], [`${metric} в конце`, 'num'], ['Изменение', 'num'],
    ['Потоки', 'num'], ['Веса', 'num'], ['Вход / выход', 'num'], ['Невязка', 'num']],
  rows, 'Разложение изменения по сделкам') + `<div class="instrument-pagination">
    <span class="note" role="status">${n(data.total)} сделок · страница ${data.page} из ${data.pages}</span>
    <button class="button small" type="button" data-action="instrument-page" data-key="${data.page - 1}" ${data.page === 1 ? 'disabled' : ''}>Назад</button>
    <button class="button small" type="button" data-action="instrument-page" data-key="${data.page + 1}" ${data.page === data.pages ? 'disabled' : ''}>Далее</button></div>`;
}

function valuationDetail(work) {
  const r = work.report;
  const unit = unitOf(work);
  const descriptions = [['V₀₀', r.states.v00, 'Начальные потоки и веса'], ['V₁₀', r.states.v10, 'Конечные потоки, начальные веса'],
    ['V₀₁', r.states.v01, 'Начальные потоки, конечные веса'], ['V₁₁', r.states.v11, 'Конечные потоки и веса']];
  return `<details class="details" id="valuation-detail"><summary>Сверка с калькулятором и четыре пересчёта</summary>
    <p>Расхождение ${gapMarkup(reportGap(r, 'reconciliation', unit))}. Допуск ${esc(r.tolerance?.toLocaleString('ru-RU', { maximumSignificantDigits: 8 }))} ₽. Полные десятичные значения доступны в JSON.</p>
    <p class="note">Общие сделки сравниваем в одинаковых интервалах до платежа относительно каждой отчётной даты.</p>
    <div class="score-strip">${descriptions.map(([name, value, label]) => `<div class="score"><span>${name} · ${label}</span><strong>${fmt(value, unit)}</strong></div>`).join('')}</div>
    <p class="note">Совместный эффект ${delta(r.joint, unit)} уже распределён между денежными потоками и дисконтированием. ${r.target === 'stress_delta' ? 'Вес здесь равен DF выбранного стресса минус DF базы.' : 'Вес здесь равен DF базы.'}</p>
    <details class="details"><summary>Вклады по срокам и видам платежей</summary>${table([['Срок'], ['Платёж'], ['Потоки в начале', 'num'], ['Потоки в конце', 'num'],
      ['Вклад потоков', 'num'], ['Вклад весов', 'num']], r.buckets.map((row) => `<tr><td>${esc(row.bucket)}</td><td>${row.kind === 'PRINCIPAL' ? 'Основной долг' : row.kind === 'INTEREST' ? 'Проценты' : esc(row.kind)}</td>
      <td class="num">${fmt(row.cfBefore, unit)}</td><td class="num">${fmt(row.cfAfter, unit)}</td><td class="num">${delta(row.cash, unit)}</td><td class="num">${delta(row.discount, unit)}</td></tr>`), 'Эффекты по срокам')}</details>
    <ul class="inline-notes">${r.limitations.map((line) => `<li>${esc(line)}</li>`).join('')}</ul></details>`;
}

function interactionPanel(work, unit) {
  const r = work.report;
  const pairs = r.interactions.filter(item => item.stable).slice(0, 3);
  const title = 'Совместное влияние факторов';
  const empty = ['linear', 'median'].includes(r.model?.key)
    ? 'У выбранной модели нет парных эффектов. Это не исключает связи в исходных данных.'
    : 'Устойчивые взаимодействия на контроле не подтверждены.';
  const label = key => esc(titleOf(work, key));
  return `<div id="interactions">${h2(title, pairs.length
    ? 'Сила — средний модуль совместного вклада TreeSHAP на конечную дату. Он уже учтён во вкладах признаков.' : empty)}
    ${pairs.length ? table([['Пара'], ['Сила', 'num'], ['Рост MAE без пары', 'num'], ['Общих ID в оценке', 'num']],
      pairs.map((p, i) => `<tr id="interaction-${i}"><th scope="row">${label(p.a)} × ${label(p.b)}</th>
        <td class="num">${fmt(p.strength, unit)}</td><td class="num">${delta(p.holdoutGain, unit)}</td>
        <td class="num">${n(p.rows)}</td></tr>`), 'Устойчивые взаимодействия') : ''}</div>`;
}

const rSquared = new Intl.NumberFormat('ru-RU', { minimumFractionDigits: 3, maximumFractionDigits: 5 });

function qualityPanel(work, unit) {
  const r = work.report;
  const changeUnit = changeUnitOf(work);
  const aggregate = r.aggregationDetail ? 'агрегата' : 'суммы';
  const quality = `<div class="quality-status">${statusBadge(r.status)}${r.warnings.length ? `<ul class="inline-notes">${r.warnings.map((line) => `<li>${esc(line)}</li>`).join('')}</ul>` : ''}</div>`;
  if (!r.validation?.length) return `<div id="quality">${h2('Проверка качества модели', 'Для надёжной оценки пока недостаточно истории.')}${quality}</div>`;
  const thresholds = r.reliabilityThresholds;
  const sensitivity = r.stability.parameterSensitivity;
  const validation = r.validationPeriods ?? r.validation;
  const weighted = r.validationLoss === 'weighted_mae';
  const loss = weighted ? 'Взвешенная MAE' : 'MAE';
  const displayed = validation.length > 60 ? [...validation.slice(0, 30), ...validation.slice(-30)] : validation;
  const baseline = (row) => row.controlSupported === false ? (weighted ? 'Малая опора' : 'Мало наблюдений')
    : row.beatsMedian == null ? '—' : row.beatsMedian ? 'Пройдена' : 'Не пройдена';
  const scored = validation.filter((row) => row.beatsMedian != null && row.controlSupported !== false);
  const passed = scored.filter((row) => row.beatsMedian).length;
  return `<div id="quality">${h2('Проверка качества модели', `${esc(r.model.name)} обучена по ${day(r.model.trainedThrough)}. Медианный ориентир проверяется по каждой контрольной дате.`)}
    ${quality}<p class="note quality-definition">${weighted ? 'Модель и взвешенная медиана проверяются с весами каждой даты. Эффективный размер показывает, сколько равных наблюдений даёт сопоставимую опору.' :
      'MAE — среднее абсолютное отклонение прогноза от факта. Чем оно меньше, тем точнее прогноз.'}</p>
    ${scored.length ? `<p class="quality-coverage">Модель точнее медианы на <strong>${n(passed)} из ${n(scored.length)}</strong> контрольных дат${scored.length !== validation.length
      ? `<span>${n(validation.length - scored.length)} без оценки превосходства</span>` : ''}</p>` : ''}
    ${!r.validationPeriods ? '<p class="note">Ревизия создана до проверки статуса по каждой дате. Новый расчёт применяет актуальный критерий.</p>' : ''}
    ${r.aggregation === 'weighted_mean' && !r.validationLoss ? '<p class="note">В этой сохранённой ревизии MAE рассчитан по строкам. Новый расчёт учитывает веса.</p>' : ''}
    ${table([['Дата'], ['Проверка'], ['Наблюдений', 'num'], [loss, 'num'], [loss + ' медианы', 'num'],
      ...(weighted ? [['Эфф. размер', 'num']] : []), ['RMSE', 'num'], ['R²', 'num'], ['Ошибка ' + aggregate, 'num']],
      displayed.map((item) => `<tr><th scope="row">${day(item.date)}</th><td><span class="holdout-status ${item.controlSupported === false ? '' : item.beatsMedian === false
      ? 'negative' : item.beatsMedian ? 'positive' : ''}">${baseline(item)}</span></td><td class="num">${item.rows}</td>
      <td class="num">${fmt(item.mae, unit)}</td><td class="num">${fmt(item.median.mae, unit)}</td>
      ${weighted ? `<td class="num">${n(item.effectiveRows)}</td>` : ''}
      <td class="num">${fmt(item.rmse, unit)}</td><td class="num" title="${Number.isFinite(item.r2) ? String(item.r2).replace('.', ',') : ''}">${Number.isFinite(item.r2) ? rSquared.format(item.r2) : '—'}</td>
      <td class="num">${delta(item.aggregateError, changeUnit)}</td></tr>`), 'Ошибки модели разложения')}
    ${displayed.length < validation.length ? `<p class="note">Показаны первые и последние 30 дат из ${n(validation.length)}. ${link(reportUrl(work, 'quality.csv'), 'Скачать все даты CSV')}</p>` : ''}
    <p class="note">Ошибка изменения ${aggregate} по датам ${endSentence(delta(r.aggregateChangeError, changeUnit))} Необъяснённый остаток по общим наблюдениям ${endSentence(gapMarkup(reportGap(r, 'residual', changeUnit)))}</p>
    <details class="details"><summary>Выбор модели до начала сравнения</summary><p class="note">В каждой строке обучение заканчивается до проверки. Выбор сделан по среднему значению ${weighted ? 'взвешенной MAE' : 'MAE'}.</p>
      ${r.quality.length ? table([['Дата'], ['Обучено по'], ['Медиана', 'num'], ['Ridge', 'num'], ['Extra Trees', 'num']],
        r.quality.map((item) => `<tr><th scope="row">${day(item.date)}</th><td>${day(item.trainedThrough)}</td><td class="num">${fmt(item.median, unit)}</td>
        <td class="num">${fmt(item.linear, unit)}</td><td class="num">${fmt(item.extra, unit)}</td></tr>`), 'Сравнение кандидатов по MAE')
        : '<p class="note">Мало дат для отдельного сравнения кандидатов. Используется Extra Trees.</p>'}</details>
    <details class="details"><summary>Устойчивость и ограничения</summary><p class="note">${r.stability.refits} из ${r.stability.plannedRefits ?? r.stability.refits} повторных обучений по подвыборкам ID. Корреляция рейтингов ${r.stability.rankCorrelations.map(n).join(' · ')}.</p>
      ${r.stability.mode === 'quick' ? `<button class="button small" type="button" data-action="diagnostics">Выполнить углублённую проверку</button>` : ''}
      ${r.stability.trainMae != null ? `<p class="note">${loss} на обучении ${endSentence(fmt(r.stability.trainMae, unit))}
        Ошибку на отложенных датах можно сравнить с ней в таблице выше.</p>` : ''}
      ${sensitivity ? `<p class="note">Историческая MAE выбранной настройки ${fmt(sensitivity.referenceMae, unit)},
        альтернативной — ${endSentence(fmt(sensitivity.selectionMae, unit))}
        Разложение при альтернативной настройке даёт модельное изменение ${endSentence(delta(sensitivity.modelChange, changeUnit))}</p>` : ''}
      <p class="note">Численная невязка проверяет, сходятся ли вклады с изменением прогноза модели. Её значение ${endSentence(gapMarkup(reportGap(r, 'numericalGap', changeUnit)))}</p>
      ${thresholds ? `<p class="note">Пороги статуса. Остаток и ошибка изменения ${aggregate} до ${n(thresholds.residualAndAggregate * 100)}%, корреляция рейтингов от ${n(thresholds.rank)}, совпадение знака от ${n(thresholds.sign * 100)}%.${thresholds.magnitude ? ' Отклонение величины ведущих вкладов до ' + n(thresholds.magnitude * 100) + '%.' : ''}</p>` : ''}
      <ul class="inline-notes">${r.limitations.map((line) => `<li>${esc(line)}</li>`).join('')}</ul></details></div>`;
}

function effectPanel(state, work, unit) {
  const correction = work.report.modelTarget === 'fixedChangeMinusPrincipal';
  const effects = correction ? work.report.primaryKeys.map(key =>
    work.report.effects.find(item => item.key === key) ?? { key, kind: 'numeric', points: [] }) : work.report.effects;
  if (!effects.length) return h2('Как меняется связь с показателем', 'Эффекты появятся после проверки модели.');
  const primary = new Set(work.report.primaryKeys);
  const effect = effects.find((item) => item.key === state.effect)
    ?? effects.find(item => primary.has(item.key) && item.points.length) ?? effects.find(item => item.points.length) ?? effects[0];
  const numeric = effect.kind === 'numeric';
  const name = titleOf(work, effect.key);
  const xUnit = work.periods && Object.hasOwn(featureUnits, effect.key) && !name.endsWith(`, ${featureUnits[effect.key]}`)
    ? `, ${featureUnits[effect.key]}` : '';
  const y = correction ? 'Изменение оценки поправки' : 'Накопленный локальный эффект';
  const preliminary = numeric && effect.confirmed === false && effect.shape !== 'unconfirmed';
  const chart = !effect.points.length ? '' : numeric ? lineChart([{ name, color: 'var(--accent)', points: effect.points }],
    { title: y, unit, xLabel: name + xUnit, yLabel: y + (unit ? ', ' + unit.trim() : ''), inspect: true,
      domain: correction ? [0] : [] })
    : table([['Категория'], ['Средний SHAP', 'num'], ['Наблюдений', 'num']], effect.points.map(p =>
      `<tr><th scope="row">${esc(p.x)}</th><td class="num">${delta(p.value, unit)}</td><td class="num">${n(p.support)}</td></tr>`), 'Вклады по категориям');
  if (correction) {
    const shape = effect.confirmed === true && effect.shape !== 'unconfirmed'
      ? 'Подтверждённая форма · ' + effect.shapeLabel
      : preliminary ? 'Предварительная форма · ' + effect.shapeLabel : 'Форма зависимости не подтверждена';
    return `<div id="effects" class="panel-head"><div><h2>Нелинейные зависимости</h2>
      <p class="note">ALE · ${esc(work.report.tree)}. Ноль соответствует среднему эффекту.</p></div>
      <label class="field">Фактор<select id="effect-select">${effects.map(item =>
        option(item.key, titleOf(work, item.key), effect.key)).join('')}</select></label></div>
      <div id="effect-detail">${chart ? `<p class="effect-summary">${esc(shape)} · наблюдений в диапазоне ${n(effect.support)}</p>${chart}`
        : '<p class="status warn">Недостаточно данных для оценки этого фактора.</p>'}</div>`;
  }
  return `<div id="effects" class="panel-head"><div><h2>Как меняется связь с показателем</h2>
      <p class="note">${numeric ? 'ALE показывает изменение прогноза в наблюдаемом диапазоне. Ноль соответствует среднему эффекту.' :
        'Сравниваем средние вклады SHAP. Категории с менее чем тремя наблюдениями скрыты.'}</p></div>
    <label class="field">Признак<select id="effect-select">${effects.map(item =>
      option(item.key, (primary.size && !primary.has(item.key) ? 'Доп. · ' : '') + titleOf(work, item.key), effect.key)).join('')}</select></label></div>
    <div id="effect-detail">${numeric ? `<div class="effect-summary">
      <strong>${preliminary ? 'Предварительная форма · ' : ''}${esc(effect.shapeLabel ?? 'Тип зависимости не подтверждён')}</strong>
      <span>${n(effect.support ?? 0)} наблюдений${effect.range ? ' · диапазон ' + effect.range.map(n).join(' – ') : ''}
      ${effect.stability != null && effect.shape !== 'unconfirmed' ? ' · форма в ' + n(effect.stability * 100) + '% повторных выборок' : ''}</span></div>` : ''}
    ${preliminary ? '<p class="status warn">Для подтверждения формы нужны согласие переобучений, достаточная выборка и качество на отложенных датах.</p>' : ''}
    ${effect.outsideTrainingRows ? `<p class="note">За опорным интервалом обучения ${n(effect.outsideTrainingRows)} наблюдений. Они исключены из ALE.</p>` : ''}
    ${effect.dependencies?.length ? `<p class="note">Сильная связь с другими признаками · ${effect.dependencies.map(key => esc(titleOf(work, key))).join(', ')}</p>` : ''}
    ${effect.points.length ? chart : '<p class="status warn">Недостаточно наблюдений для оценки зависимости.</p>'}</div>`;
}

export function analysisTab(state) {
  const { workspace: work, tab } = state;
  const r = work.report;
  const unit = modelUnitOf(work);
  if (tab === 'balance' && r.balance) return balanceDetails(r, table);
  if (tab === 'structure' && r.balance) {
    const model = r.structureML;
    const study = model?.effects ? { ...work, options: { labels: model.labels }, report: model } : null;
    return structurePanel(work, state.studyMode, state.generating, study ? effectPanel(state, study, ' ₽ на 1 млн ₽') : '');
  }
  if (tab === 'contributions' && r.mode === 'valuation') return calculationPanel(state);
  if (tab === 'contributions') return contributionTable(work);
  if (r.mode === 'ml' && ['importance', 'interactions', 'effects'].includes(tab) && r.diagnosticsReady === false) {
    const tools = {
      importance: ['Важность признаков', 'Сравните средние абсолютные вклады SHAP.'],
      effects: ['Зависимости признаков', 'Для числовых признаков строим ALE, для категорий сравниваем средние вклады SHAP.'],
      interactions: ['Совместное влияние факторов', 'Проверьте силу взаимодействия пар признаков и устойчивость оценки при переобучении.'],
    };
    return h2(...tools[tab]) + '<p class="note">Один расчёт подготовит все три раздела. Доступность графиков зависит от модели и объёма данных.</p>'
      + `<button type="button" data-action="diagnostics" class="button primary" ${state.generating ? 'disabled' : ''}>Рассчитать детализацию</button>`;
  }
  if (tab === 'timeline') {
    return h2('Динамика ' + esc(metricName(work)), 'Заполненные точки отмечают границы выбранного периода.')
      + reportTimeline(work);
  }
  if (tab === 'importance') {
    const ranked = [...r.importance].sort((a, b) => b.meanAbsShap - a.meanAbsShap)
      .map(item => ({ label: titleOf(work, item.key), value: item.meanAbsShap }));
    return `<div id="importance">${h2('Что важно для модели', 'Средний модуль вклада SHAP по общим ID на конечную дату. Направление вклада смотрите в разложении изменения.')}
      ${bars(ranked, { unit, label: 'Глобальная важность по среднему модулю SHAP', magnitudeOnly: true })}</div>`;
  }
  if (tab === 'interactions') return interactionPanel(work, unit);
  if (tab === 'effects') return effectPanel(state, work, unit);
  if (tab === 'quality') return qualityPanel(work, unit);
  return '';
}

const researchStages = {
  factors: 'Изучаю факторный анализ',
  scenarios: 'Получаю стрессовые сценарии',
  ml: 'Исследую ML-диагностику',
  calculate: 'Проверяю вычисления',
  claims: 'Проверяю утверждения',
  answer: 'Формирую ответ',
  portfolio: 'Изучаю структуру портфеля',
  curves: 'Получаю кривые доходности',
  quality: 'Проверяю качество расчёта',
  methodology: 'Сверяю методологию',
};

export function researchStageLabel(stage) {
  return Object.hasOwn(researchStages, stage) ? researchStages[stage] : '';
}

export function deepSeekState(health, access) {
  if (!health) return 'Проверяем подключение';
  if (health.unavailable) return 'Нет связи с сервером';
  if (health.ai?.provider === 'local') return 'Выбрана локальная модель';
  if (health.ai?.provider !== 'deepseek') return 'Отключён на сервере';
  if (access === 'forbidden') return 'Только локально';
  if (health.ai.status === 'forbidden') return 'Внешние запросы запрещены';
  if (health.ai.status === 'unconfigured') return 'Не настроен на сервере';
  return health.llm ? '' : 'Сервис недоступен';
}

export function assistantStatus(state) {
  if (state.pending) return '<span class="assistant-status working"><i aria-hidden="true"></i>Готовит ответ</span>';
  const { health, answer } = state;
  const provider = health?.ai?.provider;
  let title = 'Проверенные факты';
  let tone = 'local';
  if (answer?.mode === 'llm') {
    title = answer.provider === 'deepseek'
      ? 'DeepSeek ответил'
      : 'Локальная модель ответила';
    tone = 'ready';
  } else if (answer?.status === 'forbidden' || !answer && (health?.ai?.status === 'forbidden'
      || provider === 'deepseek' && state.assistantContext?.access === 'forbidden')) {
    title = 'Внешний AI запрещён';
    tone = 'limited';
  } else if (['unavailable', 'timeout', 'authorization', 'payment', 'limited', 'model_unavailable'].includes(answer?.status)
      || !answer && health?.ai?.status === 'unavailable') {
    title = 'AI временно недоступен';
    tone = 'limited';
  } else if (!answer && health?.llm) {
    title = provider === 'deepseek' ? 'DeepSeek настроен' : 'Локальная модель';
    tone = 'ready';
  }
  return `<span class="assistant-status ${tone}"><i aria-hidden="true"></i>${title}</span>`;
}

const pageQuestions = {
  curves: ['Чем отличаются короткие и длинные ставки?', 'Что означают P, K и D?', 'Откуда взяты кривые?'],
  scenarios: ['Почему PV отличается от базы?', 'Какой сценарий самый неблагоприятный?', 'Какие сроки дали главный вклад?'],
  portfolio: ['Какие типы сделок в портфеле?', 'Как распределяются сроки?', 'Что показывают договорные потоки?'],
  data: ['Есть ли пропуски и выбросы?', 'Какие признаки исключены из-за утечки цели?', 'Достаточно ли истории?'],
};
const assistantMark = `<span class="assistant-mark" aria-hidden="true">${icon('spark')}</span>`;
const summaryRequest = 'Сформировать аналитическое резюме';

export function assistantPanel(state) {
  const { workspace: work, assistantContext: context } = state;
  const analysisQuestions = work?.report?.mode === 'valuation'
    ? [metricQuestion(work), 'Как повлияла кривая ставок?', 'Как повлияли погашения?']
    : ['Какие факторы главные?', context?.analysisFocus?.kind === 'effect'
        ? 'Какая форма зависимости у выбранного признака?' : 'Какие факторы взаимодействуют?', 'Насколько надёжен результат?'];
  if (work?.report?.balance) {
    analysisQuestions.push('Как изменились средневзвешенные ставки и сроки?', 'Какие активы и пассивы появились и выбыли?');
    if (work.report.structureML) analysisQuestions.push('Что показала модель баланса?');
  }
  const questions = context?.page === 'analysis' ? analysisQuestions : pageQuestions[context?.page];
  const header = `<div class="assistant-resize" role="separator" tabindex="0" aria-label="Ширина помощника" aria-orientation="vertical" data-assistant-resize></div>
    <div class="assistant-top">
      <header class="drawer-head assistant-head">
        <div class="assistant-brand">${assistantMark}<div><h2 id="assistant-title" tabindex="-1">Спектр AI</h2>
          ${context ? `<div id="assistant-status">${assistantStatus(state)}</div>` : ''}</div></div>
        <div class="drawer-tools">
          <button class="icon-button assistant-minimize" type="button" data-action="minimize-assistant" aria-label="Свернуть помощника" title="Свернуть">${icon('minus')}</button>
          <form method="dialog"><button class="icon-button" aria-label="Закрыть помощника">${icon('close')}</button></form>
        </div>
      </header>
      ${context ? `<div class="assistant-context">
        <span class="assistant-context-icon">${icon(context.page)}</span>
        <div><p>${esc(context.title)}</p><div class="assistant-context-meta">
          <span>${esc(context.reportLabel || pages[context.page])}</span>${context.subtitle ? `<span>${esc(context.subtitle)}</span>` : ''}
        </div></div>
      </div>` : ''}
    </div>`;
  if (!context) return header + `<div class="drawer-body assistant-empty"><h3>Выберите расчёт</h3><p class="note">${state.route === 'curves'
    ? 'Откройте готовый запуск кривых, чтобы задать вопрос о ставках.' : 'Загрузите данные или откройте готовый расчёт, чтобы задать вопрос.'}</p></div>`;
  return header + `
    <div class="drawer-body assistant" id="assistant" tabindex="-1">
      <div id="answer" role="log" aria-label="Диалог со «Спектром»" aria-live="polite">${assistantConversation(state)}</div>
      <div class="assistant-starters">
        <div class="assistant-welcome">
          <h3>Разобрать результат</h3>
        </div>
        <div class="question-list" role="group" aria-label="Быстрые вопросы">${questions.map((question) =>
          `<button type="button" data-action="question" data-key="${esc(question)}">${esc(question)}${icon('arrow')}</button>`).join('')}</div>
        <details class="assistant-limits"><summary>Как формируется ответ</summary>
          <p class="note">Ассистент опирается на готовые результаты. С вашего разрешения DeepSeek читает допустимые агрегаты и учитывает недавние реплики.
          Для загруженных данных действует политика конфиденциальности. Источники открываются из ответа.</p>
        </details>
      </div>
    </div>
    <footer class="assistant-composer">
      <form class="ask-form" id="explain-form"><label class="sr-only" for="question">Вопрос по расчёту</label>
        <div class="ask-input">
          <textarea id="question" name="question" maxlength="4000" rows="2" placeholder="Задать вопрос…">
${esc(state.question)}</textarea>
          <button class="button primary icon-button" type="submit" aria-label="Объяснить" title="Отправить вопрос" ${state.pending ? 'disabled' : ''}>${icon('arrow')}</button>
        </div>
        <details class="assistant-offline" id="assistant-offline" hidden>
          <summary>Режимы DeepSeek <span></span></summary>
          <p></p>
        </details>
        <label id="assistant-consent" class="check" hidden>
          <input type="checkbox" name="allowExternal" disabled> Разрешить запросы к DeepSeek</label>
        <p id="assistant-limits" class="note" hidden></p>
      </form>
      <div class="assistant-actions">
        <button type="button" class="text-button" data-action="new-dialogue">${icon('plus')}Новый диалог</button>
        ${context.page === 'analysis' ? `<button type="button" class="text-button" data-action="prepare-summary" aria-label="${summaryRequest}" ${state.pending ? 'disabled' : ''}>${icon('analysis')}Аналитическое резюме</button>` : ''}
      </div>
    </footer>`;
}

function userQuestion(question) {
  return `<div class="user-question"><span>Вы</span><p>${esc(question)}</p></div>`;
}

export function assistantConversation(state) {
  const { pending } = state;
  const waiting = pending ? `<div class="assistant-exchange">
    ${userQuestion(pending.summary ? summaryRequest : pending.question)}
    <div class="assistant-pending">
      <div class="assistant-byline">${assistantMark}<div><p class="assistant-author">Спектр AI</p>
        <p class="assistant-working">${pending.summary ? 'Готовлю резюме…' : 'Готовлю ответ…'}</p>
        <p data-research-stage role="status">${researchStageLabel(pending.stage)}</p></div></div>
      <button type="button" class="text-button" data-action="cancel-explanation">Отменить ожидание</button>
    </div>
  </div>` : '';
  const latest = state.turns.length - 1;
  const history = state.turns.map(({ question, answer }, index) => {
    if (pending?.regenerate && index === latest) return waiting;
    const actions = `<div class="assistant-turn-actions">
      ${!answer.error ? `<button type="button" class="text-button" data-action="copy-answer" data-key="${index}">Копировать ответ</button>` : ''}
      ${index === latest && !pending ? '<button type="button" class="text-button" data-action="regenerate-answer">Ответить заново</button>' : ''}
    </div>`;
    return `<section class="assistant-exchange">${userQuestion(question)}${explanation(answer)}${actions}</section>`;
  }).join('');
  const summary = state.assistantContext?.page === 'analysis' && state.summary
    ? `<details class="assistant-history" ${state.answer === state.summary ? 'open' : ''}><summary>${state.summary.partial ? 'Часть резюме' : 'Сохранённое резюме'}</summary>
      ${explanation(state.summary)}</details>` : '';
  const notice = state.assistantMessage ? `<p class="assistant-notice note">${esc(state.assistantMessage)}</p>` : '';
  return summary + history + (pending?.regenerate ? '' : waiting) + notice;
}

export function explanation(answer) {
  if (!answer) return '';
  const failures = { forbidden: 'Облачная обработка для этих данных отключена.', unconfigured: 'AI не настроен.',
    protected_question: 'Вопрос обработан локально.', no_verified_answer: 'Модель не нашла подтверждённого ответа.',
    authorization: 'Провайдер отклонил авторизацию.', payment: 'Провайдер отклонил запрос из-за состояния счёта.',
    limited: 'Провайдер ограничил частоту запросов.', timeout: 'Провайдер не ответил вовремя.',
    model_unavailable: 'Выбранная модель недоступна.', invalid_response: 'Не удалось проверить ответ модели.',
    unsupported_claim: 'Не удалось подтвердить вывод модели.',
    numeric_unverified: 'Числовое утверждение модели не подтверждено.', invalid_json: 'Ответ модели имеет неверный формат.',
    invalid_citations: 'Модель указала неподтверждённые источники.', review_response: 'Проверка ответа не завершилась.',
    tool_limit: 'Исследование достигло лимита шагов.',
    tool_required: 'Модель не открыла источники.', request_rejected: 'Провайдер отклонил запрос.',
    response_limit: 'Ответ модели превысил лимит.', context_limit: 'Контекст превышает лимит.',
    unavailable: 'AI временно недоступен.', busy: 'AI обрабатывает другой запрос.' };
  const mode = answer.mode === 'llm'
    ? (answer.provider === 'deepseek' ? 'Объяснение DeepSeek проверено по источникам.' : 'Факты подобраны локальной моделью.')
    : answer.partial ? 'Подтверждена только часть ответа. Добавлены проверенные сведения по вопросу.'
      : (failures[answer.status] ? failures[answer.status] + ' ' : '') + 'Показаны проверенные факты расчёта.';
  const check = answer.error || answer.empty ? '' : `<p class="checks-note${answer.mode !== 'llm' && failures[answer.status] && answer.status !== 'unconfigured' ? ' warning' : ''}">${esc(mode)}</p>`;
  const content = answer.error ? `<p class="status error">${esc(answer.error)}</p>` : answer.empty
    ? `<p class="note">${esc(answer.empty)}</p>`
    : assistantAnswerBody(answer);
  return `<article class="assistant-reply" aria-label="Ответ «Спектра»">
    <header class="assistant-byline">${assistantMark}<div><p class="assistant-author">Спектр AI</p>${check}</div></header>
    ${answer.kind === 'summary' && !answer.error && !answer.empty ? '<h3 class="assistant-summary-title">Аналитическое резюме</h3>' : ''}
    ${content}
  </article>`;
}

function assistantAnswerBody(answer) {
  const sourcesFor = (fact) => fact.sources?.length ? fact.sources : [fact];
  const sections = answer.sections ?? [{ facts: answer.facts }];
  const first = sections[0]?.facts ?? [];
  const fallbackSources = (answer.facts ?? []).flatMap(sourcesFor);
  const model = answer.presentation ?? {
    paragraphs: first.map(fact => fact.text), evidence: sections.slice(1).flatMap(section => section.facts.map(fact => fact.text)),
    sources: fallbackSources, limits: [], breakdown: [], totals: [],
  };
  const inline = (text) => esc(text).replace(/[-−+]?\d+(?:[ \u00a0\u202f]\d{3})*(?:[.,]\d+)?[ \u00a0\u202f]₽/g,
    '<span class="numeral fact-amount">$&</span>');
  const source = (ref, name = ref.title) => `<button type="button" class="ghost source" data-action="fact-source"
    aria-label="Открыть источник · ${esc(ref.title)}" data-key="${esc(ref.source)}" data-detail="${esc(ref.detail ?? '')}" data-date="${esc(ref.date ?? '')}">
    ${icon('source')}${esc(name)}</button>`;
  const sources = [...new Map(model.sources.map(ref => [JSON.stringify([ref.source, ref.detail, ref.date]), ref])).values()];
  const rows = model.breakdown.map(row => `<tr><th scope="row">${row.source ? source(row.source, row.label) : esc(row.label)}</th><td class="numeral ${row.sign > 0 ? 'positive' : row.sign < 0 ? 'negative' : ''}">${esc(row.value)}</td></tr>`).join('');
  const totals = model.totals.map(({ label, value }) =>
    `<div><dt>${esc(label)}</dt><dd class="numeral">${esc(value)}</dd></div>`).join('');
  const details = model.evidence.filter(text => !model.paragraphs.includes(text));
  const others = sources.slice(1);
  const brief = model.brief;
  const intro = brief && model.composition !== 'tool_investigation' ? model.paragraphs.slice(0, 1) : model.paragraphs;
  return `<div class="facts assistant-copy">${intro.map(text => `<p>${inline(text)}</p>`).join('')}</div>
    ${brief ? `<h4>Разложение изменения ${esc(brief.title)}</h4>` : ''}
    ${rows ? `<table class="assistant-breakdown" aria-label="${model.breakdown.some(row => row.source) ? 'Вклады по сделкам' : 'Вклады в изменение'}"><tbody>${rows}</tbody></table>` : ''}
    ${totals ? `<dl class="assistant-totals">${totals}</dl>` : ''}
    ${brief ? `<h4>Главные факторы</h4>
      <div class="assistant-drivers">${brief.drivers.map(text => `<p>${inline(text)}</p>`).join('')}</div>
      <h4>Вывод</h4><p>${inline(brief.conclusion)}</p>` : ''}
    ${model.limits.length ? `<div class="assistant-limits">${model.limits.map(text => `<p>${inline(text)}</p>`).join('')}</div>` : ''}
    ${sources.length || details.length ? `<div class="assistant-citations">
      ${brief ? '<h4>Источники данных</h4>' : ''}
      ${brief ? `<div class="assistant-source-list">${sources.map(ref => source(ref)).join('')}</div>`
        : sources.length ? source(sources[0]) : ''}
      ${details.length || (!brief && others.length) ? `<details class="assistant-evidence"><summary>${brief ? 'Проверка расчёта' : `Подробности и источники${others.length ? ` (${others.length})` : ''}`}</summary>
        ${details.map(text => `<p>${inline(text)}</p>`).join('')}
        ${!brief && others.length ? `<div class="assistant-source-list">${others.map(ref => source(ref)).join('')}</div>` : ''}</details>` : ''}
    </div>` : ''}`;
}

function termLabel(label) {
  const units = { d: 'д.', m: 'мес.', y: 'г.' };
  return label.replace(/(\d)([dmy])$/, (_, value, unit) => value + ' ' + units[unit]);
}

const discountMode = 'Стресс меняет только дисконтирование. Во всех семи сценариях график платежей одинаковый.';
const demoProjectionNote = 'Для CBKEY1M использованы ставки, восстановленные из архивной базовой кривой для демо.';

export function scenarioPage(state) {
  const { workspace: work } = state;
  const title = 'Стресс-сценарии';
  if (!work?.periods?.length) return heading(title, 'Как шесть шоков ставок меняют PV портфеля на выбранную дату.')
    + empty('Нужен портфель с рассчитанными потоками', 'Создайте тестовый портфель или загрузите архив со снимками калькулятора.',
      `<a href="#portfolio" data-action="new-run" class="button primary">Создать тестовый портфель</a>${uploadHistoryLink('Загрузить снимки')}`);
  const dates = work.periods.map((item) => item.date);
  const item = work.periods.find((item) => item.date === state.scenarioDay) ?? work.periods.at(-1);
  const stresses = item.scenarios.filter((entry) => entry.code !== 'base');
  const maxEffect = Math.max(...stresses.map(entry => Math.abs(entry.delta))) || 1;
  const worst = stresses.reduce((current, value) => current.delta <= value.delta ? current : value);
  const active = stresses.find((entry) => entry.code === state.scenarioCode) ?? worst;
  const base = item.scenarios.find((entry) => entry.code === 'base');
  const plotted = (code) => item.curves[code].map((p) => ({ x: Math.log1p(p.years), value: p.rate, label: termLabel(p.label) }));
  const curveDomain = Object.values(item.curves).flatMap((curve) => curve.map((point) => point.rate)).filter(Number.isFinite);
  const scenarioNumber = (name, value, format) => numberMarkup(`${work.id}:${item.date}:${name}`, value, ' ₽', format);
  const buckets = (item.bucketDeltas?.[active.code] ?? []).filter((entry) => Math.abs(entry.value) >= 0.01)
    .map((entry) => ({ ...entry, label: termLabel(entry.label) }));
  return heading(title, 'Как шесть шоков ставок меняют PV портфеля на выбранную дату. Выберите сценарий справа.', `<div class="page-actions">${originLabel(work)}${assistantButton}</div>`) + `
    <section class="report-sheet stress-sheet" aria-label="Чувствительность к ставкам">
    <div class="scenario-toolbar toolbar"><label class="field">Отчётная дата<select id="scenario-date">${dateOpts(dates, item.date)}</select></label>
      <span class="scope-meta">${n(item.deals)} сделок · ${esc(curveSources[item.curveSource] ?? 'Сохранённый снимок')}</span>
      <label class="field scenario-choice">Стресс-сценарий<select id="scenario-select" aria-label="Стресс-сценарий">${stressOptions(active.code)}</select></label>
      <button class="button small" type="button" data-action="compare-scenario" data-key="${esc(active.code)}"
        data-date="${esc(item.date)}">Разобрать изменение сценария</button></div>
    <dl class="scenario-values" aria-label="Оценка сценария">
      <div><dt>PV базы</dt><dd title="${fmt(base.pv, ' ₽')}">${scenarioNumber('base', base.pv)}</dd></div>
      <div><dt>PV при стрессе</dt><dd title="${fmt(active.pv, ' ₽')}">${scenarioNumber('stress', active.pv)}
        <span class="note scenario-active">${esc(codes[active.code])}</span></dd></div>
      <div><dt>ΔPV к базе</dt><dd class="${tone(active.delta)}" title="${delta(active.delta, ' ₽')}">${scenarioNumber('delta', active.delta, 'signed')}</dd></div>
    </dl>
    <div class="scenario-worst" tabindex="-1">
      ${active === worst
        ? `<span>${worst.delta < 0 ? 'Выбранный сценарий даёт наибольшее снижение PV на эту дату.' : 'У выбранного сценария минимальное изменение PV на эту дату.'}</span>`
        : `<span>${worst.delta < 0 ? 'Наибольшее снижение PV' : 'Минимальное ΔPV'}</span>
          <button class="text-button" type="button" data-action="scenario-worst" data-key="${esc(worst.code)}">
            ${esc(codes[worst.code])}<strong class="${tone(worst.delta)}">${delta(worst.delta, ' ₽')}</strong>${icon('chevron')}</button>`}
    </div>
    <div class="scenario-layout">
      <section class="rate-panel">
        <h2>Кривые ставок</h2>
        <ul class="legend"><li><i class="swatch"></i>Базовая</li><li><i class="swatch selected ${tone(active.delta)}"></i>${esc(codes[active.code])}</li></ul>
        ${lineChart([{ name: 'Базовая', color: 'var(--curve-base)', points: plotted('base') },
          { name: codes[active.code], color: active.delta < 0 ? 'var(--chart-negative)' : 'var(--chart-positive)', points: plotted(active.code), dash: '6 4', morph: true }],
          { title: 'Базовая и выбранная стрессовая кривые', unit: '%', xLabel: 'Срок (логарифмическая шкала)', yLabel: 'Доходность, % годовых', tall: true,
            domain: curveDomain, motionKey: `${work.id}:${item.date}:curves`, inspect: true })}
        <a class="text-button" href="${esc(snapshotUrl(work, item, active.code))}">Открыть использованные кривые${icon('arrow')}</a>
      </section>
      <section class="stress-picker" aria-label="Стресс для сравнения">
        <h2>Изменение PV по сценариям</h2>
        <div class="stress-list" role="group" aria-label="Выбор сценария">${stresses.map((entry) =>
          `<button type="button" data-action="scenario" data-key="${esc(entry.code)}" aria-pressed="${active.code === entry.code}">
            <span>${esc(codes[entry.code])}${entry === worst ? '<small>Наиболее неблагоприятный</small>' : ''}</span>
            <strong class="${tone(entry.delta)}">${delta(entry.delta, ' ₽')}
              <i class="stress-bar" aria-hidden="true" style="--length:${Math.abs(entry.delta) / maxEffect * 50}%"></i></strong></button>`).join('')}</div>
      </section>
    </div>
    </section>
    <details class="details technical" id="scenario-results" data-scenario-detail="results"><summary>Оценки и выгрузки для всех сценариев</summary>
      <p class="note">PV — стоимость будущих платежей на выбранную дату.</p>
      ${table([['Сценарий'], ['PV, ₽', 'num'], ['Разница с базой, ₽', 'num']], item.scenarios.map((entry) =>
        `<tr class="${entry === active ? 'is-selected' : ''}"><th scope="row">${esc(codes[entry.code] ?? entry.name)}</th>
        <td class="num">${fmt(entry.pv, ' ₽')}</td><td class="num ${tone(entry.delta)}">${delta(entry.delta, ' ₽')}</td></tr>`), 'PV всех сделок по сценариям')}
      <div class="data-actions">${link(exportUrl(work, item.date + '/discounted_deal_summary.csv'), 'PV по сделкам')}
        ${link(exportUrl(work, item.date + '/standard-result.json'), 'Снимок кривых')}</div>
    </details>
    <details class="details scenario-buckets" id="scenario-buckets" data-scenario-detail="buckets" open><summary>Вклад сроков платежей</summary>
      <p class="note">В каждом интервале сравниваются оценки платежей по двум кривым.</p>
      ${buckets.length ? expandChart('#scenario-bucket-chart') + '<div id="scenario-bucket-chart" data-chart-title="Вклад сроков платежей">' + bars(buckets, { unit: ' ₽', label: 'Вклад сроков платежей', motionKey: `${work.id}:${item.date}:buckets` }) + '</div>'
        : '<p class="note">Вклады по срокам меньше копейки или отсутствуют.</p>'}
      <p class="note">Общий эффект ${delta(active.delta, ' ₽')}. Договорные проценты за год ${fmt(item.interest12, ' ₽')}.</p>
    </details>`;
}

function input(name, label, value, limits) {
  return `<label class="field">${label}<input ${limits} name="${name}" value="${esc(value)}" required></label>`;
}

export const defaultPortfolio = {
  count: 120, monthly: 16, periods: 7, valuationDate: '2026-10-30', seed: '4317', amountMin: 200000, amountMax: 1100000,
  termMin: 1, termMax: 36, rateMin: 10, rateMax: 19, liabilityShare: 40, annuity: 60, linear: 30, bullet: 10,
  fixed: 70, floating: 30, benchmark: 14, termProfile: 'uniform',
};
const termProfiles = { uniform: 'Равномерно', short: 'Больше коротких', long: 'Больше длинных' };
const sources = { api: 'Рыночные кривые через API', saved: 'Сохранённые рыночные кривые', fixture: 'Учебные кривые (офлайн)' };
const sourceNotes = {
  api: 'Ставки MOEX на каждую отчётную дату из сервиса кривых.',
  saved: 'Сохранённые рыночные снимки на те же даты с исходными Run ID.',
  fixture: 'Синтетические кривые для проверки расчёта без подключения к MOEX.',
};

function distribution(label, entries) {
  const complete = entries.every(([, value]) => Number.isFinite(value) && value >= 0 && value <= 100)
    && Math.abs(entries.reduce((sum, [, value]) => sum + value, 0) - 100) < .00001;
  const buttons = entries.map(([name, value, field], index) => `<li>
    <button class="distribution-key" type="button" data-action="edit-portfolio" data-key="${field}" data-segment="${index}">
      <i class="series-${index}" aria-hidden="true"></i><span>${esc(name)}</span><b>${Number.isFinite(value) ? n(value) + '%' : '—'}</b>
    </button></li>`).join('');
  return `<section class="distribution"><h3>${label}</h3>
    <div class="distribution-track" aria-hidden="true">${complete ? entries.map(([, value], i) => `<i class="series-${i}" style="width:${value}%"></i>`).join('') : ''}</div>
    <ul>${buttons}</ul>${complete ? '' : '<p class="note">Допустимые доли в сумме дают 100%.</p>'}</section>`;
}

function termShares(settings) {
  const min = +settings.termMin, max = +settings.termMax;
  if (!Number.isInteger(min) || min < 1 || !Number.isInteger(max) || max > 360 || max < min) return [];
  const width = max - min + 1;
  const sections = Math.min(3, width);
  const cdf = (value) => settings.termProfile === 'short' ? Math.sqrt(value)
    : settings.termProfile === 'long' ? 1 - Math.sqrt(1 - value) : value;
  return Array.from({ length: sections }, (_, index) => {
    const low = Math.ceil(index * width / sections), high = Math.ceil((index + 1) * width / sections);
    const name = high === low + 1 ? `${min + low} мес.` : `${min + low}–${min + high - 1} мес.`;
    return [name, (cdf(high / width) - cdf(low / width)) * 100, 'termProfile'];
  });
}

export function portfolioPreview(raw) {
  const settings = { ...defaultPortfolio, ...raw };
  const values = ['count', 'monthly', 'periods'].map((key) => raw?.[key] === '' ? NaN : +settings[key]);
  const [count, monthly, periods] = values;
  const validPeriods = Number.isInteger(periods) && periods >= 4 && periods <= 12;
  const validCount = Number.isInteger(count) && count >= 20 && count <= 1500;
  const validMonthly = Number.isInteger(monthly) && monthly >= 0 && monthly <= 250;
  const planned = validCount && validMonthly && validPeriods
    ? count + monthly * (periods - 1) : null;
  const ratio = (key) => settings[key] === '' ? NaN : +settings[key];
  const terms = termShares(settings);
  const last = new Date(settings.valuationDate + 'T00:00:00Z');
  const validDate = Number.isFinite(last.getTime()) && last.toISOString().slice(0, 10) === settings.valuationDate
    && settings.valuationDate >= '2020-01-01' && settings.valuationDate <= '2099-12-31';
  const dates = validDate && validPeriods ? snapshotDates(settings.valuationDate, periods) : [];
  const dateRange = dates.length
    ? `${dates[0].slice(0, 4) === dates.at(-1).slice(0, 4) ? day(dates[0]).slice(0, 5) : day(dates[0])} — ${day(dates.at(-1))}`
    : '';
  const periodValues = [['count', 'На старте', validCount ? n(count) : '—'],
    ['monthly', 'Новых в месяц', validMonthly ? n(monthly) : '—'], ['periods', 'Отчётных дат', validPeriods ? n(periods) : '—']];
  return `<div class="portfolio-plan"><span>Запланировано уникальных сделок</span>
    <strong>${planned == null ? '—' : n(planned)}</strong>
    ${planned > 1500 ? '<p class="note">Допустимо до 1 500 сделок за весь период.</p>' : ''}
    <p class="portfolio-formula">${(([count, monthly, periods]) => `${figure(count)} на старте + ${figure(monthly)} новых в месяц, ${figure(periods)} отчётных дат`)(
      periodValues.map(([field, label, value]) => ({ field, label, value })))}</p>
    ${dates.length ? `<div class="portfolio-plan-range" role="group" aria-label="Границы календаря выдач">
      <time datetime="${dates[0]}">${day(dates[0])}</time><span aria-hidden="true">${dates.map(() => '<i></i>').join('')}</span>
      <time datetime="${dates.at(-1)}">${day(dates.at(-1))}</time></div>` : ''}</div>
    <details class="details portfolio-calendar"><summary>Календарь выдач${dateRange ? `<span>${dateRange}</span>` : ''}</summary>
    <div class="portfolio-date-list">
      ${dates.length ? `<ol aria-label="Планируемые выдачи по отчётным датам">${dates.map((date, index) =>
        `<li><time datetime="${date}">${day(date)}</time><span>${index === 0 ? 'Стартовый набор' : 'Новые сделки'}</span><b>${index === 0 ? periodValues[0][2] : periodValues[1][2]}</b></li>`).join('')}</ol>`
        : '<p class="note">Проверьте конечную дату и число отчётных дат.</p>'}
      <button type="button" class="text-button" data-action="edit-portfolio" data-key="valuationDate">Изменить конечную дату${icon('arrow')}</button>
    </div></details>
    <details class="details distribution-details" open><summary>Распределения</summary><div class="distribution-list">
      ${distribution('Сторона сделки', [['Активы', 100 - ratio('liabilityShare'), 'liabilityShare'], ['Обязательства', ratio('liabilityShare'), 'liabilityShare']])}
      ${distribution('График платежей', [['Аннуитетные', ratio('annuity'), 'annuity'], ['Дифференцированные', ratio('linear'), 'linear'], ['В конце срока', ratio('bullet'), 'bullet']])}
      ${distribution('Тип ставки', [['Фиксированная', ratio('fixed'), 'fixed'], ['Плавающая', ratio('floating'), 'floating']])}
      ${terms.length ? distribution('Сроки при генерации', terms) : '<section class="distribution"><h3>Сроки при генерации</h3><p class="note">Проверьте диапазон сроков.</p></section>'}
    </div></details>`;
}

function figure({ field, label, value }) {
  return `<button type="button" data-action="edit-portfolio" data-key="${field}" aria-label="${label}: ${value}. Изменить">${value}</button>`;
}

export function portfolioProgress(job) {
  if (!job) return '';
  const message = job.message ?? '';
  if (job.state === 'failed') return `<div class="status error portfolio-failure">
    <p role="alert">${esc(message)}</p>
    ${job.retrySettings ? '<button class="button small" type="button" data-action="retry-portfolio">Повторить расчёт</button>' : ''}
  </div>`;
  const total = job.total || 1;
  const stage = job.state === 'ready' ? 4 : /сверка выгрузок/i.test(message) ? 3
    : /дисконтирован|рассчитано/i.test(message) ? 2 : /калькулятор команды 1/i.test(message) ? 1
      : /подготовка кривых/i.test(message) ? 0 : -1;
  return `<section class="panel integration-progress" aria-label="Ход расчёта">
    <h2>${job.state === 'ready' ? 'Расчёт завершён' : 'Ход расчёта'}</h2>
    <ol>${['Кривые ставок', 'Денежные потоки', 'Дисконтирование', 'Факторные вклады'].map((label, i) =>
      `<li class="${i < stage ? 'done' : i === stage ? 'active' : ''}" ${i === stage ? 'aria-current="step"' : ''}><span>${i < stage ? icon('check') : i + 1}</span>${label}</li>`).join('')}</ol>
    <div class="progress-caption"><span>${esc(message)}</span>${job.state === 'ready' ? '' : `<span>Отчётных дат готово ${job.done || 0} из ${total}</span>`}</div>
    <progress aria-label="Готовность расчёта" max="${total}" value="${job.state === 'ready' ? total : (job.done || 0)}"></progress>
  </section>`;
}

export function holdingsDateNote(date) {
  return `${n(date.deals)} действующих сделок на ${day(date.date)}. Откройте ID, чтобы посмотреть платежи.`;
}

const bankFiles = [
    ['deal_summary', 'Итоги сделок'], ['cashflows', 'Денежные потоки'],
    ['discounted_deal_summary', 'PV по сценариям'], ['discounted_cashflows', 'Дисконтированные потоки'],
  ];

const scenarioName = code => code === 'base' ? 'Базовый' : codes[code] || code;
const bankMoney = value => Number(value).toLocaleString('ru-RU', {minimumFractionDigits: 2, maximumFractionDigits: 2}) + ' ₽';

function bankPager(page, pages, field) {
  if (!(pages > 1)) return '';
  return `<div class="bank-pager"><strong>Страница ${n(page)} из ${n(pages)}</strong>
    ${page > 2 ? `<button class="button" type="button" data-${field}="1">В начало</button>` : ''}
    <button class="button" type="button" data-${field}="${page - 1}" ${page === 1 ? 'disabled' : ''}>Назад</button>
    <button class="button" type="button" data-${field}="${page + 1}" ${page === pages ? 'disabled' : ''}>Далее</button>
    ${page < pages - 1 ? `<button class="button" type="button" data-${field}="${pages}">В конец</button>` : ''}</div>`;
}

function bankNotices(data) {
  const forecast = data.forecast || {};
  const flat = forecast.status === 'flat' || data.warnings?.FLAT_INDEX;
  const source = forecast.source === 'moex' ? 'MOEX' : 'КБД Банка России';
  return `${flat ? '<p class="status warn">Для части расчёта применён постоянный индекс. Проверьте будущие купоны FLOAT.</p>' : ''}
    ${forecast.status === 'projected' ? `<p class="note">Прогноз CBKEY1M · ${source} · ${day(data.report)}${forecast.beyondLastTenor ? ' · после последнего срока ставка постоянна' : ''}</p>` : ''}`;
}

export function bucketView(data) {
  const pv = !data.flowsOnly;
  const types = { PRINCIPAL: 'Основной долг', INTEREST: 'Проценты', SUBSIDY: 'Субсидия',
    CLOSE: 'Погашение остатка', PREPAYMENT: 'Досрочное погашение', CAPITALIZATION: 'Капитализация' };
  return bankPager(data.paymentPage, data.paymentPages, 'payment-page') +
    `<p class="note">${data.paymentPages > 1 ? 'Суммы бакетов на этой странице · ' : ''}Раскройте бакет для просмотра платежей</p>` +
    data.buckets.map(([label, amount, value, rows]) => `<details class="bank-bucket">
      <summary>${esc(label)} · ${rows.length} плат. · CF ${bankMoney(amount)}${pv ? ' · PV ' + bankMoney(value) : ''}</summary>
      ${table([['Дата'],['Платёж'],['CF'],...(pv ? [['PV']] : [])], rows.map(([date,type,cf,v]) =>
        `<tr><td>${day(date)}</td><td>${esc(types[type] || type)}</td><td>${bankMoney(cf)}</td>${pv ? `<td>${bankMoney(v)}</td>` : ''}</tr>`), 'Платежи ' + label)}
    </details>`).join('') || '<p>Нет платежей</p>';
}

function bankDeals(data, query) {
  return `<section class="bank-deals">
    <div class="bc-tools" data-native-select>
      <h3>Сделки · ${n(data.total ?? data.ids.length)}</h3>
      <label class="field">Поиск по ID<input type="search" data-deal-search maxlength="20" value="${esc(query.search || '')}" placeholder="Введите ID сделки"></label>
      ${data.report ? `<label class="field">Сторона<select data-bank="side">${[['','Все'],['ASSET','Активы'],['LIABILITY','Обязательства']].map(([k,v]) => option(k,v,query.side)).join('')}</select></label>` : ''}
      <details class="bc-columns"><summary>Столбцы</summary><div>${['Долг','Проценты','Платежи',...(!data.flowsOnly ? ['PV'] : [])].map((name,i) =>
        `<label><input type="checkbox" checked data-col="${i+1}"> ${name}</label>`).join('')}</div></details>
    </div>
    ${bankPager(data.page, data.pages, 'deal-page')}
    <div class="bc-list">
      <div class="bc-row bc-head"><span>ID сделки</span><span>Долг, ₽</span><span>Проценты, ₽</span><span>Платежи</span>${data.flowsOnly ? '' : '<span>PV, ₽</span>'}</div>
      ${data.deals.map(([key,principal,interest,count,pv]) => `<button type="button" class="bc-row bank-deal" data-key="${esc(key)}">
        <strong>№ ${esc(key)} ›</strong><span>${bankMoney(principal)}</span><span>${bankMoney(interest)}</span>
        <span>${n(count)}</span>${pv == null ? '' : `<span>${bankMoney(pv)}</span>`}</button>`).join('')}
    </div><p ${data.deals.length ? 'hidden' : ''} data-no-deals>По этим условиям сделок нет.</p></section>`;
}

function composition(data) {
  const assets = data.sides?.ASSET || 0;
  if (!data.sides) return '';
  return `<section class="bc-card"><h3>Состав портфеля</h3>
    <div class="bc-ring" style="--share:${100 * assets / data.count}%"><strong>${n(data.count)}</strong></div>
    ${[['ASSET','Активы'],['LIABILITY','Обязательства']].map(([key,title]) =>
      `<button class="bc-side" data-side="${key}">${title}<b>${n(data.sides[key] || 0)} ›</b></button>`).join('')}</section>`;
}

const paymentGroups = [['Основной долг',['PRINCIPAL','PREPAYMENT','CLOSE']],['Проценты',['INTEREST']],['Субсидии',['SUBSIDY']],['Капитализация',['CAPITALIZATION']]];

export function paymentPeriods(parts, year, quarterly) {
  const values = Array.from({length: quarterly ? 4 : 12}, () => paymentGroups.map(() => 0));
  for (const [month, amounts] of Object.entries(parts)) {
    if (!month.startsWith(year + '-')) continue;
    const slot = Math.floor((Number(month.slice(5)) - 1) / (quarterly ? 3 : 1));
    paymentGroups.forEach(([,keys], i) => {
      for (const key of keys) values[slot][i] += Number(amounts[key] ?? 0);
    });
  }
  return values;
}

export function paymentChart(parts, year, quarterly = true) {
  const years = [...new Set(Object.keys(parts).map(m => m.slice(0,4)))].sort();
  if (!years.length) return '<h3>Платежи</h3><p>Нет платежей</p>';
  year ||= years[0];
  const rows = paymentPeriods(parts, year, quarterly);
  const labels = quarterly ? ['I кв.', 'II кв.', 'III кв.', 'IV кв.'] : 'янв фев мар апр май июн июл авг сен окт ноя дек'.split(' ');
  const extent = sign => Math.max(...rows.map(values => values.reduce((s,v) => s + Math.max(0,sign*v),0)));
  const high = extent(1), low = extent(-1);
  const raw = (high + low || 1) / 4;
  const order = 10 ** Math.floor(Math.log10(raw));
  const step = [1,2,2.5,5,10].find(x => x*order >= raw) * order;
  const top = Math.ceil(high / step), bottom = Math.ceil(low / step);
  const count = top + bottom || 1;
  const [unit, scale] = step >= 1e9 ? ['млрд ₽',1e9] : step >= 1e6 ? ['млн ₽',1e6] : step >= 1e3 ? ['тыс. ₽',1e3] : ['₽',1];
  return `<div class="bc-tools"><h3>Платежи</h3>
    <div class="bc-tabs"><button type="button" data-period="month" aria-pressed="${!quarterly}">Месяцы</button><button type="button" data-period="quarter" aria-pressed="${quarterly}">Кварталы</button></div>
    <select aria-label="Год платежей" data-pay-year>${years.map(y => `<option ${year === y ? 'selected' : ''}>${esc(y)}</option>`).join('')}</select></div>
    <div class="bc-legend">${paymentGroups.map(([name],i) => `<span style="--dot:var(--bc${i})">${name}</span>`).join('')}</div>
    <small>${unit}</small>
    <div class="pay-plot">
      ${Array.from({length:count+1},(_,i) => `<span class="pay-tick" style="bottom:${100*i/count}%">${((i-bottom)*step/scale).toLocaleString('ru-RU',{maximumSignificantDigits:5})}</span>`).join('')}
      ${rows.map((values,j) => {
        let pos = bottom * step, neg = pos;
        const tip = [labels[j]+' '+year,...values.map((v,i) => paymentGroups[i][0]+' '+bankMoney(v)), 'Итого '+bankMoney(values.reduce((a,b) => a+b,0))].join('&#10;');
        return `<div class="pay-col" tabindex="0" aria-label="${tip}">
          ${values.map((v,i) => {
            const start = v < 0 ? (neg += v) : pos;
            if (v > 0) pos += v;
            return `<i style="background:var(--bc${i});bottom:${100*start/(count*step)}%;height:${100*Math.abs(v)/(count*step)}%"></i>`;
          }).join('')}
          <small>${labels[j]}</small><span class="pay-tip" aria-hidden="true">${tip}</span></div>`;
      }).join('')}
    </div>`;
}

function bankRisk(data, scenario) {
  const active = scenario === 'base' ? data.comparison.find(([k]) => k !== 'base')?.[0] : scenario;
  const base = Number(data.comparison.find(([k]) => k === 'base')?.[1]);
  const series = ['base',active].filter(k => data.rates?.[k]).map((k,i) => ({
    name: scenarioName(k), color: i ? 'var(--bc2)' : 'var(--bc0)',
    points: data.rates[k].map(([label,t,r]) => ({label, x: Math.log(Number(t)), value: Number(r)}))
  }));
  return `<div class="bc-grid">
    ${series.length ? `<section class="bc-card"><h3>Кривые доходности · ${day(data.report)}</h3>
      <div class="bc-legend">${series.map(s => `<span style="--dot:${s.color}">${esc(s.name)}</span>`).join('')}</div>
      ${lineChart(series,{title:'Ставки из снимка расчёта',unit:'%',xLabel:'Срок · логарифмическая шкала',yLabel:'Ставка, %',inspect:true,tall:true})}</section>` : ''}
    <section class="bc-card"><h3>Изменение PV к базе</h3>
    ${bars(data.comparison.filter(([k]) => k !== 'base').map(([key,,delta]) => ({label: scenarioName(key), value: Number(delta)})), {unit:' ₽',label:'Изменение PV'})}</section></div>
    <section class="bc-card bank-comparison"><h3>Сравнение сценариев</h3><p class="note">${discountMode}</p>
    ${table([['Сценарий'],['PV'],['Изменение к базе'],['Δ к |базе|, %']], data.comparison.map(([key,pv,delta]) =>
      `<tr><td><button class="text-button" data-curve="${esc(key)}">${esc(scenarioName(key))}</button></td><td>${bankMoney(pv)}</td><td>${bankMoney(delta)}</td>
      <td>${base ? (100*Number(delta)/Math.abs(base)).toLocaleString('ru-RU',{maximumFractionDigits:2})+' %' : '—'}</td></tr>`), 'Сравнение сценариев')}</section>`;
}

function bankInspection(data, query) {
  const points = data.balances?.map(([label,v]) => ({label, value:Number(v), x: label.length === 7 ?
    Date.UTC(+label.slice(0,4),+label.slice(5),0) : Date.parse(label)}));
  // Hold the previous balance until the next month with a payment.
  const steps = points?.flatMap((point,i) => i && point.x > points[i-1].x ?
    [{...points[i-1], x:point.x-1}, point] : [point]);
  return `<section class="bc-card"><h3>Сделка № ${esc(query.deal)} · ${data.side === 'LIABILITY' ? 'Обязательство' : data.side ? 'Актив' : 'Платежи'}</h3>
    ${points ? lineChart([{name:'Остаток долга',color:'var(--bc0)',points:steps}],{title:'Остаток долга',unit:' ₽',domain:[0],yLabel:'Остаток долга, ₽',xLabel:'Конец месяца',inspect:true}) : ''}
    <details><summary>Как рассчитаны платежи${data.flowsOnly ? '' : ' и PV'}</summary>
      <p>CF = сумма платежа × знак стороны (+1 для актива, −1 для обязательства). Субсидии учитываются отдельными платежами. Остаток уменьшается на погашения и увеличивается на капитализацию.</p>
      ${data.flowsOnly ? '' : `<p>PV = Σ (CF × DF). Коэффициент DF взят из кривой «${esc(scenarioName(query.scenario))}» по сроку платежа.</p>
      ${table([['Бакет'],['Ставка, %'],['DF']],(data.rates?.[query.scenario] || []).map(([label,,rate,df]) =>
        `<tr><td>${esc(label)}</td><td>${esc(rate)}</td><td>${esc(df)}</td></tr>`),'Коэффициенты дисконтирования')}`}
    </details></section><section class="bc-card"><h3>График платежей</h3>${bucketView(data)}</section>`;
}

export function bankPlot(data, width, height) {
  const items = data.comparison;
  const points = index => data.months.map(([month, cf, pv]) => ({
    x: Date.parse(month + '-01'), label: month, value: Number(index === 1 ? cf : pv),
  }));
  const series = [{name: 'CF', color: 'var(--chart-total)', points: points(1)}];
  if (!data.flowsOnly) series.push({name: 'PV', color: 'var(--chart-positive)', points: points(2)});
  return data.months.length > 1 ? lineChart(series, { title: 'Потоки по месяцам', unit: ' ₽', xLabel: 'Месяц', yLabel: 'Сумма, ₽', plotHeight: height, domain: [0], plotWidth: Math.max(280, Math.round(width)) }) :
      data.months.map(([month,cf,pv]) => `<p>${esc(month)} · CF ${bankMoney(cf)}${items.length ? ' · PV ' + bankMoney(pv) : ''}</p>`).join('');
}

const metricNumber = (value, digits = 2) => Number(value).toLocaleString('ru-RU', {minimumFractionDigits: digits, maximumFractionDigits: digits});
const metricRate = rate => rate == null ? '—' : metricNumber(rate) + ' %';
const gapMoney = amount => (Number(amount) > 0 ? '+' : '') + bankMoney(amount);

function portfolioIndicators(data) {
  const metrics = data.indicators;
  if (!metrics) return '';
  const {pv01, wal, rates, missingRates} = metrics;
  const spread = rates.ASSET != null && rates.LIABILITY != null ? metricNumber(rates.ASSET - rates.LIABILITY) + ' п.п.' : '—';
  return `<section class="bc-card econ-summary">
    <div class="econ-kpis">
      <div>PV01<strong>${pv01 == null ? '—' : gapMoney(pv01)}</strong><small>Базовая PV при +1 б.п. минус исходная PV</small></div>
      <div>WAL<strong>${wal == null ? '—' : metricNumber(wal) + ' г.'}</strong><small>Срок погашения долга · обе стороны · ACT/365</small></div>
    </div>
    <div class="econ-kpis">
      <div>Ставка активов<strong>${metricRate(rates.ASSET)}</strong></div>
      <div>Ставка обязательств<strong>${metricRate(rates.LIABILITY)}</strong></div>
      <div>Спред<strong>${spread}</strong></div>
    </div>
    <small>Ставки первого процентного платежа взвешены по остатку долга на отчётную дату.${missingRates ? ' Без ставки исключено сделок: '+missingRates+'.' : ''}</small>
  </section>`;
}

function concentrationPanel(data) {
  if (!data.concentration) return '';
  const sides = [['ASSET','Активы'],['LIABILITY','Обязательства']].filter(([key]) => data.concentration[key]);
  return `<section class="bc-card econ-ranking"><div class="bc-tools"><h3>Концентрация по PV</h3>
    <div class="bc-tabs">${sides.map(([key,label],i) => `<button data-rank="${key}" aria-pressed="${!i}">${label} · ${n(data.sides[key])}</button>`).join('')}</div></div>
    ${sides.map(([key],i) => {
      const {rows,total} = data.concentration[key];
      const share = v => Number(total) ? Math.abs(v) * 100 / Number(total) : 0;
      const percent = v => Number(total) ? metricNumber(share(v))+' %' : '—';
      const sum = rows.reduce((acc,[,v]) => acc + Math.abs(v),0);
      return `<div data-ranking="${key}" ${i ? 'hidden' : ''}>
        <h4>Топ-${rows.length} · ${percent(sum)} от суммы |PV| ${key === 'ASSET' ? 'активов' : 'обязательств'}</h4>
        <div class="econ-track"><i style="width:${share(sum)}%"></i></div>
        <div class="econ-rank-line"><span>Сделка</span><span>PV, ₽</span><span>Доля</span></div>
        ${rows.map(([id,pv]) => `<button class="econ-rank-line" data-key="${esc(id)}"><b>№${esc(id)}</b><span>${metricNumber(pv)}</span><span><i style="width:${share(pv)}%"></i>${percent(pv)}</span></button>`).join('')}
      </div>`;
    }).join('')}</section>`;
}

function gapPlot(rows, main) {
  const width = Math.max(main ? 640 : 380, rows.length * (main ? 106 : 76));
  const values = rows.flatMap(r => [+r.incoming,+r.outgoing,+(r.cumulative ?? 0)]);
  const peak = Math.max(1,...values.map(Math.abs));
  const unit = peak >= 1e6 ? 1e6 : peak >= 1e3 ? 1000 : 1;
  const tick = 10 ** Math.floor(Math.log10(peak / 3));
  const step = Math.ceil(peak / (3*tick))*tick;
  const high = Math.max(step,Math.ceil(Math.max(0,...values)/step)*step);
  const low = Math.floor(Math.min(0,...values)/step)*step;
  const y = v => 20 + 180 * (high-v)/(high-low);
  const stride = (width-64)/rows.length;
  const x = i => 60 + (i+.5)*stride;
  const points = rows.map((r,i) => x(i)+','+y(r.cumulative ?? 0));
  return `<div class="econ-scroll"><svg width="${width}" height="238" viewBox="0 0 ${width} 238" style="min-width:${width}px" aria-label="Потоки, ${unit===1e6?'млн':unit===1000?'тыс.':''} ₽">
    <text x="2" y="11">${unit===1e6?'млн':unit===1000?'тыс.':''} ₽</text>
    ${Array.from({length:Math.round((high-low)/step)+1},(_,i) => {
      const v = low+i*step;
      return `<path d="M58 ${y(v)} H${width}" stroke="currentColor" opacity="${v ? .15 : .65}" stroke-dasharray="${v ? '4 4':'none'}"/><text x="52" y="${y(v)+4}" text-anchor="end">${metricNumber(v/unit, v%unit ? 2 : 0)}</text>`;
    }).join('')}
    ${rows.map((r,i) => `<g ${main ? 'data-gap="'+i+'" role="button" tabindex="0" aria-pressed="false"' : ''}>
      <title>${r.label} · ${gapMoney(r.incoming)} / ${gapMoney(r.outgoing)}</title>
      <rect class="econ-hit" x="${x(i)-stride/2}" y="0" width="${stride}" height="235" rx="8"/>
      ${['incoming','outgoing'].map((k,j) => `<rect x="${x(i)-stride*.28}" width="${stride*.56}" y="${Math.min(y(0),y(r[k]))}" height="${Math.abs(y(r[k])-y(0))}" fill="var(--${j?'out':'in'})"/>`).join('')}
      <text x="${x(i)}" y="224" text-anchor="middle">${r.label}</text></g>`).join('')}
    ${main ? `<g pointer-events="none"><polyline points="${points.join(' ')}" fill="none" stroke="var(--bc0)" stroke-width="3"/>${rows.map((r,i) => `<circle cx="${x(i)}" cy="${y(r.cumulative)}" r="5" fill="var(--bc0)" stroke="var(--surface)" stroke-width="2"/>`).join('')}</g>` : ''}
    </svg></div>`;
}

export function gapDetail(bucket) {
  if (!bucket) return '';
  const months = bucket.months.map(([label,incoming,outgoing]) => ({label,incoming,outgoing}));
  return `<section class="bc-card"><div class="bc-tools"><h3>Бакет ${bucket.label}</h3><button class="button" data-gap="close" aria-label="Закрыть детализацию">×</button></div>
    ${months.length ? `<div class="econ-detail"><div><h4>Потоки по месяцам</h4>${gapPlot(months,false)}</div>
      <div><h4>Топ сделок по модулю потока</h4>${bucket.leaders.map(([id,v]) => `<button data-key="${esc(id)}"><b>№${esc(id)}</b><span style="color:var(--${+v>0?'in':'out'})">${gapMoney(v)}</span></button>`).join('')}</div></div>` : '<p>В этом интервале платежей нет.</p>'}
  </section>`;
}

function liquidityPanel(rows) {
  if (!rows) return '<p>Для разбивки по бакетам заново рассчитайте CSV.</p>';
  return `<div class="econ-gap"><section class="bc-card"><h3>Гэп ликвидности</h3>
    <div class="bc-legend"><span style="--dot:var(--in)">Притоки</span><span style="--dot:var(--out)">Оттоки</span><span style="--dot:var(--bc0)">Накопленный гэп</span></div>
    ${gapPlot(rows,true)}
    <p class="note">Выберите бакет на графике или в таблице, чтобы увидеть платежи и сделки.</p>
    <div class="econ-scroll"><table><thead><tr><th>Бакет</th><th>Притоки, ₽</th><th>Оттоки, ₽</th><th>Гэп, ₽</th><th>Накопленный гэп, ₽</th></tr></thead>
    <tbody>${rows.map((r,i) => `<tr data-gap="${i}"><td><button data-gap="${i}" aria-pressed="false">${r.label}</button></td>${['incoming','outgoing','net','cumulative'].map(k => `<td>${metricNumber(r[k])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
    </section><div class="econ-drill" aria-live="polite"></div></div>`;
}

function issueTable(issues) {
  return table([['ID сделки'], ['Этап'], ['Поле'], ['Причина']], issues.map(issue =>
        `<tr><th scope="row">${esc(issue.dealId || '—')}</th><td>${issue.stage === 'normalization' ? 'Проверка CSV' : 'Расчёт'}</td>
        <td>${esc(issue.field || '—')}</td><td>${esc(issue.reason)} <code>${esc(issue.code)}</code></td></tr>`), 'Ошибки сделок');
}

function bankHelp() {
  return `<details class="bc-guide"><summary>Как пользоваться калькулятором</summary>
    <p>Выберите CSV до <span id="bank-limit">1 ГиБ</span> в UTF-8 (можно с BOM). Разделитель — точка с запятой, запятая или табуляция.
    Сверьте заголовки с примером. Одна строка — один договор в RUB. У всех договоров одна отчётная дата.
    ID — уникальное целое число в диапазоне знакового 64-битного числа. 001 и 1 обозначают одну сделку.</p>
    <p>Обязательные столбцы — deal_id, currency_id, report_dttm, deal_dttm, maturity_dttm, current_principal_amt,
    discriminator, rate_type_cd, interest_rate и day_convention_cd. Даты указывайте в формате ГГГГ-ММ-ДД.</p>
    <p>Для SIMPLE, ANN и RGM укажите ставку FIXED или FLOAT. Для FLOAT проверьте индекс и даты пересмотра.
    Нажмите «Рассчитать CSV». Обычно применяются базовая и шесть стрессовых кривых.
    Для расчёта без дисконтирования откройте подсказку о недоступности кривых и отметьте режим без PV.</p>
    <p>Дождитесь итогов. В разделе «Сделки» найдите ID и откройте график и платежи.
    При частичном расчёте показатели охватывают только принятые сделки. Скачайте ошибки и отклонённые строки,
    исправьте их и загрузите заново. Номер записи считается с единицы после заголовка.</p>
    <p>CF — платёж, DF — коэффициент дисконтирования, PV — приведённая стоимость потоков.
    ΔPV показывает изменение к базе при шоке ставок. WAL — средневзвешенный срок возврата долга.
    PV01 характеризует чувствительность стоимости к изменению ставки на один базисный пункт.
    Бакеты группируют платежи по сроку. Гэп ликвидности — разница притоков и оттоков.</p>
    <p>«Скачать» открывает таблицы Parquet и потоковый CSV. Для Excel разделите большой файл на части в ZIP.
    CSV защищает текст от запуска формул апострофом. Для точных исходных значений выбирайте Parquet.
    Результаты сохраняются на сервере до ручного удаления. В этом браузере откройте историю и подтвердите удаление.</p>
  </details>`;
}

function diagnostics(data, id) {
  const groups = Object.entries(data.reasonCounts || {}).map(([code,count]) => esc(code) + ' × ' + n(count));
  return `<section class="bc-card" role="status">
    <h3>${data.count ? 'Портфель рассчитан частично' : 'Портфель не рассчитан'}</h3>
    <p>Загружено ${n(data.totalDeals)} · Рассчитано ${n(data.count)} · Отклонено ${n(data.rejectedDeals)} · Принято ${(100*data.count/data.totalDeals).toLocaleString("ru-RU",{maximumFractionDigits:2})}%</p>
    <p>${data.count ? 'Финансовые итоги учитывают только рассчитанные сделки.' : 'Исправьте договоры и загрузите CSV повторно.'}</p>
    ${data.errorCounts ? `<p>Проверка CSV · ${n(data.errorCounts.normalization || 0)} · Расчёт · ${n(data.errorCounts.calculation || 0)}</p>` : ''}
    <p>${groups.join(' · ')}</p>
    <a class="button" download href="/api/portfolio/${id}/errors.csv">Скачать ошибки CSV</a>
    ${data.hasSource ? `<a class="button" download href="/api/portfolio/${id}/rejected.csv">Отклонённые строки CSV</a>
      <a class="button" download href="/api/portfolio/${id}/rejected.parquet">Отклонённые строки Parquet</a>` : ''}
    <details ${data.count ? '' : 'open'}><summary>Причины отказов · ${data.issues.length} из ${n(data.rejectedDeals)}</summary>
    ${issueTable(data.issues)}</details></section>`;
}

function exportOptions(files, data, id, deal) {
  const options = entries => entries.map(([value,label]) =>
    `<option value="${esc(value)}">${esc(label)}</option>`).join('');
  return `<div class="bc-filters" data-export-id="${id}" data-native-select>
    <label>Таблица<select name="table">${options(files)}</select></label>
    <label>Формат<select name="format"><option value="csv">CSV</option><option value="parquet">Parquet</option>
      <option value="zip">CSV по частям (ZIP)</option></select></label>
    <label hidden>Строк в части<select name="rows" disabled>${options(['1000000','500000','100000'].map(x=>[x,n(Number(x))]))}</select></label>
    <label>ID сделки<input name="deal" placeholder="Все" pattern="-?[0-9]{1,19}" value="${esc(deal || '')}"></label>
    <label hidden>Сценарий<select name="scenario" disabled><option value="">Все</option>
      ${options(Object.entries({base:'Базовый',...codes}))}</select></label>
    <label hidden>Бакет<select name="bucket" disabled><option value="">Все</option>
      ${options((data.exportBuckets || []).map(x=>[x,x]))}</select></label>
    <a download class="button primary" href="/api/portfolio/${id}/deal_summary.csv">Скачать выборку</a>
    <small role="status"></small></div>`;
}

export function bankView(data, query, id) {
  if (data.calculationStatus === 'rejected') return diagnostics(data,id) +
    '<button class="button" data-bc="new">Новый расчёт</button>';
  const { deal, scenario } = query;
  const files = bankFiles.slice(0, data.flowsOnly ? 2 : 4);
  const items = data.comparison;
  const select = (name, label, options) => `<label class="field">${label}<select data-bank="${name}">${options}</select></label>`;
  const months = data.months.map(row => row[0]);
  const detail = Boolean(deal);
  const tabs = detail ? [['detail','Проверка сделки'],['flows','Потоки']] :
    [['overview','Обзор'],['list','Сделки'],['gap','Гэп ликвидности']];
  if (items.length) tabs.push(['risk','PV по сценариям']);
  const tab = tabs.some(([key]) => key === query.tab) ? query.tab : tabs[0][0];
  const row = detail && data.deals.find(r => String(r[0]) === deal);
  const metrics = detail ? [['Долг',bankMoney(row[1])],['Проценты',bankMoney(row[2])],['Субсидии',data.subsidy == null ? '—' : bankMoney(data.subsidy)]] :
    [['Сделок',n(data.count ?? data.ids.length)],['Платежей',data.flows == null ? '—' : n(data.flows)],['Отчётная дата',data.report ? day(data.report) : '—']];
  if (items.length) metrics.push(['PV · '+scenarioName(scenario),bankMoney(items.find(([k]) => k === scenario)[1])]);
  return `<div class="bc-tools"><h2>${detail ? 'Сделка № '+esc(deal) : 'Итоги расчёта'}</h2>
    ${detail ? '<button class="button" data-bc="list">← К сделкам</button>' : ''}
    <button class="button primary" data-bc="export">Скачать ↓</button>
    <button class="button" data-bc="new">Новый расчёт</button></div>
    ${data.elapsedSeconds != null ? `<small>Обработка · ${data.elapsedSeconds.toLocaleString("ru-RU")} с · Рассчитано ${n(data.count)} из ${n(data.totalDeals)}${items.length ? ' · Сценарных строк '+n(data.flows*items.length) : ''}</small>` : ''}
    ${data.rejectedDeals ? diagnostics(data,id) : ''}
    <div class="bc-metrics">${metrics.map(([k,v]) => `<div>${esc(k)}<strong>${v}</strong></div>`).join('')}</div>
    ${bankNotices(data)}
    <div class="bc-tools" data-native-select><nav class="bc-tabs">${tabs.map(([k,label]) =>
      `<button data-bc="${k}" aria-pressed="${tab === k}">${label}</button>`).join('')}</nav>
      ${items.length ? select('scenario','Сценарий PV',items.map(([key]) => option(key,scenarioName(key),scenario)).join('')) : ''}
    </div>
    ${tab === 'gap' ? liquidityPanel(data.liquidity) : ''}
    ${tab === 'overview' ? `${portfolioIndicators(data)}<div class="bc-grid bc-overview"><section class="bc-card pay-card">${paymentChart(data.components ?? {})}</section>${composition(data)}</div>${concentrationPanel(data)}` : ''}
    ${tab === 'list' ? bankDeals(data,query) : ''}
    ${tab === 'risk' ? bankRisk(data,scenario) : ''}
    ${tab === 'detail' ? bankInspection(data,query) : ''}
    ${tab === 'flows' ? `
    <section class="flow-panel" data-native-select><h3>Потоки по месяцам · ₽</h3>
    <div class="flow-period">
      <label class="field">С месяца<select data-start>${months.map(m => option(m,m,months[0])).join('')}</select></label>
      <label class="field">По месяц<select data-end>${months.map(m => option(m,m,months.at(-1))).join('')}</select></label>
      <button type="button" class="button" data-reset>Весь период</button>
      <button type="button" class="button" data-enlarge aria-pressed="false">Развернуть</button>
    </div>
    <p class="note">CF · чистые платежи с учётом стороны сделки${items.length ? ' · PV · приведённая стоимость' : ''}</p>
    <div class="bank-plot"></div><p class="note">Потяните нижний край графика, чтобы изменить высоту.</p></section>
    ` : ''}
    <details class="bc-export"><summary>Скачать полные таблицы портфеля</summary>
      ${data.report ? exportOptions(files,data,id,deal) : ''}
      <p class="note">Полные таблицы без фильтров</p>
      ${data.hasSource ? `<a class="button" download href="/api/portfolio/${id}/source.parquet">Исходные записи Parquet</a>
      <a class="button" download href="/api/portfolio/${id}/source.csv">Исходные записи CSV</a>` : ''}
      ${files.map(([key,label]) => `<div class="bank-downloads"><strong>${label}</strong>
        ${(data.report ? ['parquet', 'csv'] : ['csv']).map(ext =>
          `<a class="button" download aria-label="${label} · ${ext === 'csv' ? 'CSV' : 'Parquet'}" href="/api/portfolio/${id}/${key}.${ext}">↓ ${ext === 'csv' ? 'CSV' : 'Parquet'}</a>`).join('')}</div>`).join('')}</details>`;
}

const bankSample = 'deal_id;currency_id;report_dttm;deal_dttm;maturity_dttm;current_principal_amt;discriminator;rate_type_cd;interest_rate;day_convention_cd;accrued_interest;side\n' +
  Array.from({length:80}, (_,i) => {
    const id = i + 1;
    return `${id};RUB;2026-04-30;2025-01-01;${2027+id%4}-${String(id%12+1).padStart(2,'0')}-15;${50000+id*8200};SIMPLE;FIXED;${(.1+id%7/100).toFixed(2)};ACT/365;0;${id%5 ? 'ASSET' : 'LIABILITY'}`;
  }).join('\n');

export function bankElapsed(started) {
  const seconds = Math.max(0, Math.floor((Date.now() - started) / 1000));
  return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
}

export function bankProgress(run) {
  const steps = [['upload', run.upload ? 'Загрузка' : 'Подготовка'], ['validate', 'Проверка']];
  if (!run.flowsOnly) steps.push(['curves', 'Кривые']);
  steps.push(['compute', run.flowsOnly ? 'Платежи' : 'Платежи и PV'], ['index', 'Итоги']);
  const { phase, done, total, message } = run;
  const current = steps.findIndex(([key]) => key === phase);
  const measured = Number.isSafeInteger(total) && total > 0 && Number.isSafeInteger(done) && done >= 0 && done <= total;
  return `<section class="integration-progress bc-progress" aria-label="Ход расчёта портфеля">
    <div class="progress-caption"><strong>Этап ${current + 1} из ${steps.length}</strong>
      <span role="timer">Прошло <b data-bank-time>${bankElapsed(run.started)}</b></span></div>
    <h2>${esc(message)}</h2>
    <ol>${steps.map(([, title], i) => `<li class="${i < current ? 'done' : i === current ? 'active' : ''}"
      ${i === current ? 'aria-current="step"' : ''}><span>${i < current ? icon('check') : i + 1}</span>${title}</li>`).join('')}</ol>
    <progress aria-label="Готовность текущего этапа" ${measured ? `max="${total}" value="${done}"` : ''}></progress>
    ${measured ? `<div class="progress-caption"><span>${phase === 'validate' ? 'Строк' : 'Сделок'} обработано ${n(done)} из ${n(total)}</span>
      <strong>${Math.floor(100 * done / total)}% этапа</strong></div>` : ''}
    ${run.reconnecting ? '<p class="note">Связь прервалась. Восстанавливаем статус. Повторно загружать файл не нужно.</p>' : ''}
  </section>`;
}

function bankCalculator(state) {
  const work = state.workspace;

  const disabled = state.bankBusy || state.generating ? 'disabled' : '';
  return `<section class="panel bank-calculator">
    ${bankHelp()}
    <div class="bc-start" ${state.bankBusy ? 'hidden' : ''}>
    <div class="bc-grid">
      <div class="bc-card">
        <h2>Расчёт по CSV</h2>
        <form id="bank-upload">
          <div class="bc-drop">
            <div class="bc-paper" aria-hidden="true">CSV</div><strong>Перетащите CSV сюда</strong>
            ${filePicker('bankfile','Файл сделок','.csv,text/csv')}
          </div>
          <div class="bc-tools"><a class="text-button" download="example.csv" href="data:text/csv;charset=utf-8,${encodeURIComponent(bankSample)}">↓ Скачать пример CSV</a>
          <button type="button" class="text-button" data-bc="sample">Взять пример</button>
          <button type="submit" class="button primary" disabled>Рассчитать CSV</button></div>
        </form>
        ${work?.source === 'imported' ? `<form id="bank-current"><button type="submit" class="button" ${disabled}>Рассчитать ${esc(work.filename)}</button></form>` : ''}
      </div>
      <aside><section class="bc-card bc-recent"><h3>Последние расчёты</h3>
        <small id="bc-space"></small>
        ${(state.syntheticHistory ?? []).map(item => `<button type="button" class="bc-history" data-synthetic-id="${esc(item.id)}">
          <strong>Тестовый портфель · ${esc(item.id.slice(0, 6))}</strong><small>${day(item.date)} · сделок ${n(item.count)} ›</small></button>`).join('')}
        ${state.bankHistory?.length ? state.bankHistory.map(item => `<div class="bc-saved"><button class="bc-history" data-history-id="${esc(item.id)}">
          <strong>${esc(item.name)}</strong><small>${esc(item.date)} · сделок ${n(item.count)} ›</small></button>
          <button type="button" class="text-button" data-remove-run="${esc(item.id)}">Удалить</button></div>`).join('') :
          state.syntheticHistory?.length ? '' : '<p class="note">Здесь появятся расчёты из этого браузера.</p>'}
      </section>
      <section class="bc-card"><h3>Как это работает</h3>
        <ol><li>Определим дату из файла</li><li>Подберём кривые доходности</li><li>Рассчитаем потоки и PV</li></ol>
        <details ${state.flowsOnly ? 'open' : ''}><summary>Если кривые недоступны</summary>
          <label class="check"><input type="checkbox" id="flows-only" ${state.flowsOnly ? 'checked' : ''} ${disabled}> Только денежные потоки без дисконтирования и PV</label>
        </details>
      </section></aside>
    </div></div>
    <div id="bank-feedback" role="status">${state.bankBusy ? bankProgress(state.bankRun) : esc(state.bankError || '')}
      ${state.bankIssues?.length ? issueTable(state.bankIssues) : ''}
    </div>

    <div id="bank-results"></div>
  </section>`;
}

export function portfolioPage(state) {
  const work = state.workspace;
  const last = work?.periods?.at(-1);
  const settings = { ...defaultPortfolio, ...work?.settings, ...state.draft };
  const selected = last && state.portfolioTab === 'holdings' ? 'holdings' : 'builder';
  const subtitle = selected === 'holdings'
    ? portfolioSources[work.portfolioSource] ?? 'Загруженные сделки'
    : 'Банковский CSV или тестовые сделки';
  const actions = selected === 'holdings'
    ? `<div class="page-actions"><button type="button" class="button" data-action="portfolio-tab" data-key="builder">Вернуться к расчёту CSV</button>${assistantButton}</div>`
    : '';
  const title = heading('Портфель', esc(subtitle), actions);
  const progress = `<div id="portfolio-progress" aria-live="polite">${portfolioProgress(state.portfolioJob)}</div>`;
  if (selected === 'holdings') {
    const date = work.periods.find((period) => period.date === state.portfolioDay) ?? last;
    const pin = state.curveSelection;
    const toUpdate = pin && work.periods.find((period) => period.date === pin.reportDate);
    const selection = toUpdate ? `<div class="curve-selection" aria-label="Выбранные кривые">
      <p>${toUpdate.runId === pin.runId ? 'Этот запуск уже применён' : 'Выбран новый запуск кривых'} · ${day(pin.reportDate)}</p>
      ${toUpdate.runId !== pin.runId ? `<p class="note">Текущая оценка относится к прежнему снимку. Переоценка применит выбранные коэффициенты к тем же платежам за эту дату и сохранит новую ревизию.</p>
        <button class="button" type="button" data-action="curve-revalue" ${state.generating ? 'disabled' : ''}>Переоценить портфель</button>` : ''}
      <button class="text-button" type="button" data-action="curve-clear">Снять выбор</button></div>` : '';
    return title + progress + selection + `<section class="panel holdings" id="portfolio-holdings" data-date="${date.date}"><header class="panel-head holdings-head"><div><h2>Состав портфеля</h2>
      <p class="note" data-holdings-date>${holdingsDateNote(date)}</p>
      ${work.periods.some(p => p.projection?.source === 'demo_reconstructed') ? `<p class="note">${demoProjectionNote}</p>` : ''}</div>
      <div class="data-actions">${link(exportUrl(work, date.date + '/calculator_input.csv'), 'CSV для калькулятора')}
        <a class="button small" href="#data">Данные</a>
        <a class="button small" data-holding-curves href="${esc(snapshotUrl(work, date))}">Кривые оценки</a>
        <a class="button small" href="#analysis" data-action="overview">Открыть факторный анализ</a></div></header>
      <div class="holdings-periods" role="group" aria-label="Снимки портфеля по датам и PV базы">${work.periods.map((period) => {
        const pv = period.scenarios.find(scenario => scenario.code === 'base')?.pv;
        return `<button class="holding-date" type="button" data-action="holding-date" data-key="${period.date}" aria-pressed="${period.date === date.date}">
          <time datetime="${period.date}">${day(period.date)}</time>
          <span>${n(period.deals)} сделок</span>
          <b title="PV базы · ${fmt(pv, ' ₽')}">PV ${compact(pv, ' ₽')}</b></button>`;
      }).join('')}</div>
      <div id="holding-overview"></div>
      <section class="holdings-ledger" aria-labelledby="holdings-ledger-title"><h3 id="holdings-ledger-title">Реестр сделок</h3>
      <form class="toolbar deal-search" id="deal-search"><label class="field">Дата<select id="portfolio-date">${dateOpts(work.periods.map((p) => p.date), date.date)}</select></label>
        <label class="field">ID сделки<input type="search" name="query" value="${esc(state.dealQuery ?? '')}" placeholder="Например, 120"></label>
        <button class="button primary" type="submit">Найти</button>
        <button class="button" type="button" data-action="deal-reset">Сбросить</button>
        <div class="deal-filters" role="group" aria-label="Фильтры сделок">
          ${[['side', 'Сторона сделки'], ['payment_type', 'Схема платежей'], ['rate_type', 'Тип ставки']].map(([key, label]) =>
            `<label class="field">${label}<select name="${key}" aria-label="${label}" data-deal-filter="${key}"><option value="">Все</option></select></label>`).join('')}
          <label class="field">Порядок<select id="deal-sort" aria-label="Порядок сделок">${[
            ['principal', 'По остатку'], ['pv', 'По PV'], ['term', 'По ближайшему сроку'],
          ].map(([key, label]) => option(key, label, state.dealSort)).join('')}</select></label>
        </div></form>
      <div class="deal-results"><p class="note" data-holdings-loading role="status" hidden></p>
        <div id="deal-table" aria-live="polite"></div></div></section>
      <details class="details"><summary>Результаты калькулятора</summary><div class="data-actions">
        ${link(exportUrl(work, date.date + '/deal_summary.csv'), 'Сводка по сделкам')}
        ${link(exportUrl(work, date.date + '/cashflows.csv'), 'Платежи CSV')}
        ${link(exportUrl(work, date.date + '/discounted_deal_summary.csv'), 'PV по сделкам')}
      </div></details></section>`;
  }
  const ranges = [
    ['amountMin', 'Сумма от, ₽', 'number" min="0.01" max="10000000000" step="0.01'], ['amountMax', 'Сумма до, ₽', 'number" min="0.01" max="10000000000" step="0.01'],
    ['termMin', 'Срок от, мес.', 'number" min="1" max="360'], ['termMax', 'Срок до, мес.', 'number" min="1" max="360'],
    ['rateMin', 'Ставка от, %', 'number" min="0" max="100" step="0.01'], ['rateMax', 'Ставка до, %', 'number" min="0" max="100" step="0.01'],
  ];
  // The generator only stores deal settings. Read the actual source from the valued dates.
  const previous = last?.curveSource;
  const uniform = ['fixture', 'saved'].includes(previous) && work.periods.every(period => period.curveSource === previous);
  const curve = settings.curveSource ?? (uniform ? previous : 'api');
  return title + `${last ? '<button type="button" class="button small" data-action="portfolio-tab" data-key="holdings">Открыть портфель факторного анализа</button>' : ''}` +
    bankCalculator(state) + progress + `<details id="demo-builder"><summary>Создать тестовый портфель</summary>
    <p class="note">Генератор создаёт вымышленные сделки на несколько дат для сравнения. Настройки не влияют на расчёт вашего CSV.</p>
    <div class="portfolio-layout">
    <form class="panel builder" id="generate-form">
      <section><h2>Размер и период</h2>
        <div class="form-grid">
          ${input('count', 'Сделок на старте', settings.count, 'type="number" min="20" max="1500"')}
          ${input('monthly', 'Новых сделок в месяц', settings.monthly, 'type="number" min="0" max="250"')}
          ${input('periods', 'Число отчётных дат', settings.periods, 'type="number" min="4" max="12"')}
          ${input('valuationDate', 'Конечная отчётная дата', settings.valuationDate, 'type="date" min="2020-01-01" max="2099-12-31"')}
        </div>
        <p class="note">Предыдущие даты приходятся на последние будни месяца.</p>
      </section>
      <section><h2><label for="portfolio-curve-source">Источник кривых</label></h2>
        <div class="field curve-source"><select id="portfolio-curve-source" name="curveSource" aria-describedby="curve-note">
          ${Object.entries(sources).map(([key, title]) => option(key, title, curve)).join('')}</select></div>
        <p class="note">Для плавающих кредитов будущий CBKEY1M рассчитывается по исходным ставкам на дату оценки. Семь сценариев дисконтируют один и тот же поток.</p>
        <p class="note" id="curve-note">${sourceNotes[curve] ?? sourceNotes.api}</p>
        ${state.curveSelection ? `<div id="pinned-curve" class="curve-selection" ${curve !== 'api' ? 'hidden' : ''}>
          <p class="note">Закреплён выбранный запуск на ${day(state.curveSelection.reportDate)}. Остальные даты используют собственные стандартные кривые.</p>
          <button class="text-button" type="button" data-action="curve-clear">Снять выбор</button></div>` : ''}
      </section>
      <details class="details builder-advanced"><summary>Дополнительные параметры сделок</summary>
        <fieldset><legend>Суммы и сроки</legend><div class="form-grid">
          ${ranges.slice(0, 4).map(([name, label, rule]) => input(name, label, settings[name], `type="${rule}"`)).join('')}
          <label class="field">Распределение сроков<select name="termProfile">
            ${Object.entries(termProfiles).map(([key, label]) => option(key, label, settings.termProfile)).join('')}</select></label></div></fieldset>
        <fieldset><legend>Процентные ставки</legend><div class="form-grid">
          ${ranges.slice(4).map(([name, label, rule]) => input(name, label, settings[name], `type="${rule}"`)).join('')}
          ${[['fixed', 'Фиксированная ставка, %'], ['floating', 'Плавающая ставка, %'], ['benchmark', 'Тестовый плавающий индекс, %']]
            .map(([key, label]) => input(key, label, settings[key], 'type="number" min="0" max="100" step="0.01"')).join('')}</div></fieldset>
        <fieldset><legend>Графики выплат</legend><div class="form-grid">
          ${[['annuity', 'Аннуитетных, %'], ['linear', 'Дифференцированных, %'], ['bullet', 'С телом в конце, %']]
            .map(([key, label]) => input(key, label, settings[key], 'type="number" min="0" max="100" step="0.01"')).join('')}</div></fieldset>
        <fieldset><legend>Состав и воспроизводимость</legend><div class="form-grid">
          ${input('liabilityShare', 'Доля обязательств, %', settings.liabilityShare, 'type="number" min="0" max="100" step="0.01"')}
          ${input('seed', 'Код генерации', settings.seed, 'type="text" maxlength="64"')}</div></fieldset>
        <p class="note">Доли схем платежей и типов ставки в каждой группе должны давать 100%.</p>
      </details>
      <div class="form-actions"><button class="button primary" type="submit" ${state.generating ? 'disabled' : ''}>Создать тестовый портфель${icon('arrow')}</button>
        ${uploadHistoryLink('Загрузить снимки ZIP', 'text-button')}</div>
    </form>
    <aside class="panel portfolio-preview" aria-label="Параметры будущего портфеля"><div id="portfolio-preview">${portfolioPreview(settings)}</div></aside>
  </div></details>`;
}

export function portfolioCurveNote(source) {
  return sourceNotes[source] ?? sourceNotes.api;
}

export function holdingsOverview(overview, periods) {
  const { principal, distributions } = overview;
  const sides = distributions.side;
  const names = [['Активы', 'ASSET'], ['Обязательства', 'LIABILITY']];
  const groups = [['Тип ставок', 'rate_type'], ['Схема платежей', 'payment_type'], ['Срок до погашения', 'terms']];
  return `<dl class="holdings-metrics">${names.map(([name, type]) => `<div><dt>${name} · ${n(sides[name] ?? 0)} сделок</dt>
    <dd title="${fmt(Number(principal[type] ?? NaN), ' ₽')}">${compact(Number(principal[type] ?? NaN), ' ₽')}</dd></div>`).join('')}
    <div><dt>История</dt><dd>${dateCountLabel(periods.length)}</dd></div></dl>
    <p class="note">Остаток основного долга по действующим сделкам на выбранную дату.</p>
    <details class="details"><summary>Структура по ставкам, платежам и срокам</summary><div class="holding-distributions">
      ${groups.map(([title, code]) => `<div><h3>${title}</h3><dl>${Object.entries(distributions[code]).map(([label, count]) =>
        `<div><dt>${esc(label)}</dt><dd>${n(count)}</dd></div>`).join('')}</dl></div>`).join('')}</div></details>`;
}

export function dealTable(data) {
  if (!data.rows.length) return '<p class="note">Сделок с такими параметрами нет. Измените поиск или сбросьте фильтры.</p>';
  const cols = [['ID'], ['Остаток', 'num'], ['Ставка, %', 'num'], ['Срок, лет', 'num'], ['График'], ['Сторона'], ['PV базы', 'num']];
  const lines = data.rows.map((row) => `<tr><th scope="row"><button class="ghost" type="button" aria-haspopup="dialog" data-action="flow" data-key="${esc(row.deal_id)}">${esc(row.deal_id)}</button></th>
    <td class="num">${exact(Number(row.principal || NaN), ' ₽')}</td><td class="num">${n(Number(row.contract_rate || NaN))}</td><td class="num">${n(Number(row.term_years || NaN))}</td>
    <td>${esc(row.payment_type)}</td><td>${row.side === 'LIABILITY' ? 'Обязательство' : 'Актив'}</td><td class="num">${exact(+row.npv, ' ₽')}</td></tr>`);
  const count = Math.ceil(data.size / data.pageSize);
  return table(cols, lines, 'Найденные сделки') + `<div class="pagination">
    <button class="button small" data-action="deal-page" data-key="${data.page - 1}" ${data.page ? '' : 'disabled'}>Назад</button>
    <span>${data.page + 1} из ${count} · ${data.size} сделок</span>
    <button class="button small" data-action="deal-page" data-key="${data.page + 1}" ${data.page + 1 < count ? '' : 'disabled'}>Дальше</button></div>`;
}

export function flowDialog(data, workspace) {
  const labels = { INTEREST: 'Проценты', PRINCIPAL: 'Основной долг' };
  const c = data.contract ?? {};
  const unit = c.currency_id === 'RUB' ? ' ₽' : c.currency_id ? ' ' + c.currency_id : '';
  const dateLabel = (value) => value ? day(value) : '';
  const contract = [
    ['Сторона', c.side === 'ASSET' ? 'Актив' : c.side === 'LIABILITY' ? 'Обязательство' : c.side],
    ['Валюта', c.currency_id], ['Дата выдачи', dateLabel(c.deal_dttm)], ['Дата погашения', dateLabel(c.maturity_dttm)],
    ['Остаток основного долга', c.current_principal_amt ? exact(+c.current_principal_amt, unit) : ''],
    [c.rate_type_cd === 'FLOAT' ? 'Договорная надбавка' : 'Договорная ставка', c.interest_rate ? n(+c.interest_rate * 100) + '%' : ''],
    ['Индекс плавающей ставки', c.rate_type_cd === 'FLOAT' && c.base_indicator_rate ? n(+c.base_indicator_rate * 100) + '%' : ''],
    ['Тип ставки', c.rate_type_cd === 'FIXED' ? 'Фиксированная' : c.rate_type_cd === 'FLOAT' ? 'Плавающая' : c.rate_type_cd],
    ['Схема погашения', Object.hasOwn({ ANN: 1, RGM: 1, SIMPLE: 1 }, c.discriminator) ?
      ({ ANN: 'Аннуитет', RGM: 'Равномерное', SIMPLE: 'По договорному графику' })[c.discriminator] : c.discriminator],
    ['PV базы', data.prices?.base ? exact(+data.prices.base, unit) : ''],
  ].filter(([, value]) => value);
  const rows = data.rows.map((row) => `<tr><td>${day(row.payment_date)}</td><td>${esc(Object.hasOwn(labels, row.cash_flow_type) ? labels[row.cash_flow_type] : row.cash_flow_type)}</td>
    <td class="num">${fmt(+row.amount, unit)}</td><td class="num">${row.rate_used ? n(+row.rate_used * 100) + '%' : '—'}</td></tr>`);
  const stress = Object.entries(data.prices ?? {}).filter(([key]) => Object.hasOwn(codes, key));
  const principal = data.totals?.total_principal;
  const interest = data.totals?.total_interest;
  const total = principal != null && interest != null ? `<p class="note">Основной долг ${fmt(+principal, unit)} · Проценты ${fmt(+interest, unit)}
    · Всего ${fmt(+principal + +interest, unit)}</p>` : '';
  const cashByType = new Map(Object.keys(labels).map((type) => [type, new Map()]));
  for (const row of data.rows) {
    const days = cashByType.get(row.cash_flow_type);
    const date = Date.parse(row.payment_date), amount = Number(row.amount);
    if (days && Number.isFinite(date) && Number.isFinite(amount)) days.set(date, (days.get(date) ?? 0) + amount);
  }
  const payments = [...cashByType].map(([type, days]) => ({ name: labels[type], color: type === 'PRINCIPAL' ? 'var(--accent)' : 'var(--chart-positive)',
    points: [...days].map(([x, value]) => ({ x, value, label: day(new Date(x).toISOString().slice(0, 10)) })) }));
  const paymentChart = payments.some(({ points }) => points.length) ? `<h3>График договорных платежей</h3>
    <ul class="legend"><li><i class="swatch"></i>Основной долг</li><li><i class="swatch interest"></i>Проценты</li></ul>
    ${lineChart(payments, { title: 'Договорные платежи по датам', unit, connect: false, xLabel: 'Дата платежа' })}` : '';
  return `<header class="drawer-head"><div><h2 id="inspector-title">Платежи по сделке № ${esc(data.id)}</h2><p class="note">${day(data.date)} · ${data.rows.length} строк калькулятора</p></div>
    <form method="dialog"><button class="button small">Закрыть</button></form></header>
    <div class="drawer-body"><dl class="contract-details">${contract.map(([title, value]) => `<div><dt>${title}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl>
    ${stress.length ? `<details class="details"><summary>PV по стрессовым сценариям</summary>${table([['Сценарий'], ['PV', 'num']],
      stress.map(([key, value]) => `<tr><th scope="row">${codes[key]}</th><td class="num">${fmt(+value, unit)}</td></tr>`), 'PV по стрессовым сценариям')}</details>` : ''}
    ${total}${paymentChart}
    ${table([['Дата'], ['Вид платежа'], ['Сумма','num'], ['Ставка','num']], rows, 'Платежи по сделке')}
    <p class="note">${link(exportUrl(workspace, data.date + '/cashflows.csv'), 'Денежные потоки всего портфеля')}</p></div>`;
}


function filePicker(name, title, accepts) {
  return `<div class="file-field"><span class="field" id="${name}-label">${title}</span>
    <label class="file-picker"><input class="sr-only" id="${name}" type="file" name="${name}" accept="${accepts}" aria-labelledby="${name}-label" aria-describedby="${name}-selected" required>
      <span class="file-pick-label" aria-hidden="true">Выбрать файл</span><span class="file-name" id="${name}-selected">Файл не выбран</span>
    </label><p class="note negative" id="${name}-warning" data-file-warning role="alert" hidden></p></div>`;
}

export function servicesList(health) {
  if (!health) return '<li>Проверяем сервисы…</li>';
  if (health.unavailable) return '<li>Состояние неизвестно</li>';
  const provider = health.ai?.provider === 'local' ? 'Локальная модель' : 'DeepSeek';
  return Object.entries({ calculator: 'Калькулятор', curves: 'Кривые ставок', llm: provider }).map(([key, label]) => {
    const status = key === 'llm' && provider === 'DeepSeek'
      ? deepSeekState(health) || 'Настроен' : health[key] ? 'Подключено' : 'Недоступно';
    return `<li><span>${label}</span><span class="service-state ${health[key] ? 'available' : 'unavailable'}">${status}</span></li>`;
  }).join('');
}

export function uploadBox(format) {
  return format === 'csv' ? `<div class="upload-box">
      <p class="note">Для одной даты откройте <a href="#portfolio">Портфель → Расчёт по CSV</a>. Для анализа зависимостей нужны две даты. Одна строка на ID и дату, до 6 МБ и 20 000 строк.</p>
      <form id="import-form" class="upload-form">${filePicker('csvfile', 'Файл истории', '.csv,.tsv,text/csv')}
      <button class="button primary" type="submit" disabled>Загрузить CSV</button></form>
      <a class="text-button" href="/api/example.csv">Скачать учебный CSV</a></div>`
      : `<div class="upload-box">
      <p class="note">Платежи, PV и кривые на совпадающие даты. От двух дат, архив до 16 МБ.</p>
      <form id="history-form" class="upload-form">${filePicker('history', 'Архив снимков', '.zip,application/zip')}
      <button class="button primary" type="submit" disabled>Загрузить ZIP</button>
      <label class="check"><input type="checkbox" name="bank"> Банковская выгрузка</label></form></div>`;
}

export function dataPage(state) {
  const work = state.workspace;
  const integrated = Boolean(work?.periods);
  const format = state.sourceFormat;
  const choice = segments('source-format', format, [['csv', 'Таблица CSV'], ['zip', 'Снимки ZIP']], 'Формат загрузки');
  const importer = `<section class="panel data-import" aria-labelledby="data-import-title">
    <header class="panel-head"><div><h2 id="data-import-title">Загрузка</h2></div></header>
    ${choice}${uploadBox(format)}
  </section>`;
  const source = integrated ? portfolioSources[work.portfolioSource] ?? 'Снимки портфеля' : work?.filename ?? 'Загруженная таблица';
  const title = heading('Данные и источники', work?.profile ? esc(source) : 'Импорт истории для факторного анализа', work?.profile ? assistantButton : '');
  const connections = `<details class="details technical" id="data-services"><summary>Подключения</summary>
    <ul id="services" class="service-list" aria-live="polite">${servicesList(state.health)}</ul></details>`;
  if (!work?.profile) return title + importer + connections;

  const columns = work.profile.columns ?? [];
  const opts = work.options;
  const prefs = { ...opts, ...work.report?.settings, ...state.mapping };
  const targets = integrated ? opts.targets : columns.filter((col) => col.kind === 'numeric' && col.missing === 0
    && ![prefs.dateColumn, prefs.idColumn].includes(col.name)).map((col) => col.name);
  const component = prefs.aggregation === 'weighted_mean' ? prefs.weightColumn
    : ['ratio', 'share'].includes(prefs.aggregation) ? prefs.denominatorColumn : null;
  const exclude = new Set([prefs.dateColumn, prefs.idColumn, prefs.target, component]);
  const audited = state.preview?.featureAudit ?? work.report?.featureAudit ?? [];
  const audits = new Map(audited.map((item) => [item.name, item]));
  const candidates = columns.filter((col) => !exclude.has(col.name) && col.kind !== 'date' && (!integrated || opts.candidateFeatures.includes(col.name)));
  const picked = new Set(prefs.features ?? work.report?.settings?.features ?? candidates.filter((col) => col.distinct > 1).map((col) => col.name));
  const dateFields = columns.filter((col) => col.kind === 'date' && !col.missing).map((col) => col.name);
  const dates = state.preview?.dates ?? opts.dates ?? work.profile.dates ?? [];
  const ids = state.preview?.distinctIds ?? work.profile.distinctIds ?? work.uniqueDeals;
  const bad = columns.filter((col) => col.missing > 0 || col.outliers > 0).length;
  const factorCount = state.preview?.featureCount ?? work.report?.selectedFeatures?.length;
  const needsColumn = ['weighted_mean', 'ratio', 'share'].includes(prefs.aggregation);
  const ready = Boolean(prefs.dateColumn && prefs.idColumn && prefs.target && (!needsColumn || component && component !== prefs.target));
  const field = (name, label, keys) => `<label class="field">${label}<select name="${name}" data-column="${name}" aria-label="${label}">
    ${option('', 'Выберите колонку', prefs[name])}${keys.map((key) => option(key, titleOf(work, key), prefs[name])).join('')}</select></label>`;
  const kinds = { numeric: 'Числовой', category: 'Категория', date: 'Дата' };
  const columnRows = columns.map((col) => `<tr><th scope="row">${esc(titleOf(work, col.name))}</th><td>${kinds[col.kind]}</td>
    <td class="num">${n(col.missing)}</td><td class="num">${n(col.distinct)}</td><td class="num">${n(col.outliers)}</td>
    <td class="num">${col.kind === 'numeric' ? n(col.min) + ' … ' + n(col.max) : '—'}</td>
    <td>${col.quartiles ? col.quartiles.map(n).join(' / ') : (col.top_levels ?? []).map(([label, count]) =>
      `${esc(label)} · ${n(count)}`).join(', ') || '—'}</td></tr>`);
  const sourceNames = [...new Set(work.periods?.map((item) => curveSources[item.curveSource] ?? 'Сохранённые кривые') ?? [])];
  const hashes = (work.periods ?? []).flatMap((period) => Object.entries(period.fileSha256 ?? {}).map(
    ([file, sha]) => `<tr><td>${day(period.date)}</td><th scope="row">${esc(file)}</th><td class="mono">${esc(sha)}</td></tr>`));
  const evidence = integrated ? `<details class="details sources technical" id="data-sources"><summary>Источники расчёта</summary>
    <div class="panel-head"><p class="note">${esc(portfolioSources[work.portfolioSource] ?? 'Загруженные сделки')}. Источник кривых — ${esc(sourceNames.join(', '))}.</p>
    ${link(exportUrl(work, 'history.zip'), 'Скачать историю ZIP')}</div>
    ${table([['Дата'], ['Сделок', 'num'], ['Строк платежей', 'num'], ['Источник кривых'], ['Выгрузки']],
      work.periods.map((period) => `<tr><th scope="row">${day(period.date)}</th><td class="num">${n(period.deals)}</td><td class="num">${n(period.flowRows)}</td>
        <td>${esc(curveSources[period.curveSource] ?? 'Сохранённый снимок')}${period.projection?.source === 'demo_reconstructed' ? `<p class="note">${demoProjectionNote}</p>` : ''}</td>
        <td class="table-links"><a href="${exportUrl(work, period.date + '/calculator_input.csv')}">Вход</a> <a href="${esc(snapshotUrl(work, period))}">Кривые</a>
        <a href="${exportUrl(work, period.date + '/cashflows.csv')}">Потоки</a> <a href="${exportUrl(work, period.date + '/discounted_deal_summary.csv')}">PV</a></td></tr>`), 'Источники расчёта')}
    <details class="details"><summary>Идентификаторы расчётов и контрольные суммы</summary>
      <p class="note">Workspace ID <code>${esc(work.id)}</code> · Методика ${esc(work.method)}</p>
      ${table([['Дата'], ['Run ID'], ['SHA-256'], ['P / K / D, п. п.']],
      work.periods.map((period) => `<tr><th scope="row">${day(period.date)}</th><td class="mono">${esc(period.runId)}</td>
        <td class="mono">${esc(period.sha256)}</td><td>${period.curveParameters
          ? ['p', 'k', 'd'].map((key) => n(period.curveParameters[key])).join(' / ') : 'В снимке JSON'}</td></tr>`), 'Идентификаторы исходных снимков')}
      ${hashes.length ? `<details class="details"><summary>SHA-256 каждого файла снимка</summary>
        ${table([['Дата'], ['Файл внутри ZIP'], ['SHA-256']], hashes, 'Контрольные суммы исходных файлов')}</details>` : ''}</details></details>` : '';
  const preview = work.profile.preview?.length ? `<details class="details"><summary>Предпросмотр строк</summary>${table(columns.map((col) => [esc(col.name)]),
    work.profile.preview.map((row) => `<tr>${columns.map((col) => `<td>${esc(row[col.name])}</td>`).join('')}</tr>`), 'Предпросмотр таблицы')}</details>` : '';
  const metrics = [['Строк', work.profile.rows], ['Дат', dates.length], ['Уникальных ID', ids], ['Колонок с замечаниями', bad]];
  const quality = `<section class="panel data-quality" id="data-quality">
    <header class="panel-head"><div><h2>Качество исходных данных</h2><p class="note">${integrated
      ? 'Снимки прошли проверку формата калькулятора и кривых.' : esc(work.filename ?? 'Загруженная таблица')}</p></div>
      ${link(exportUrl(work, 'dataset.csv'), 'Экспорт таблицы')}</header>
    <div class="quality-grid">${metrics.map(([name, value]) => `<div><strong>${n(value)}</strong><span>${name}</span></div>`).join('')}</div>
    ${preview}<details class="details"><summary>Технический профиль колонок</summary>
      <p class="note">Замечания включают пропуски и выбросы. Выбросы отмечены по межквартильному размаху.</p>
      ${table([['Колонка'], ['Тип'], ['Пропуски', 'num'], ['Уникальных', 'num'], ['Выбросы', 'num'], ['Диапазон', 'num'],
        ['Q1 / медиана / Q3 или категории']], columnRows, 'Профиль колонок')}
    </details></section>`;
  const mapping = `<details class="details data-mapping technical" id="data-setup" ${!work.report || state.mapping ? 'open' : ''}>
      <summary>${integrated ? 'Дополнительный анализ по сделкам' : 'Настройка анализа зависимостей'}</summary>
      ${integrated ? '<p class="note">Здесь модель изучает отдельные договоры. Для восьми факторов баланса откройте «Факторный анализ».</p>' : ''}
      <header class="panel-head"><p class="note">${candidates.length} потенциальных факторов${factorCount != null ? `, ${factorCount} отобрано` : ''}.</p>
      <span id="mapping-verified" class="result-status verified" ${state.preview ? '' : 'hidden'}>Структура проверена</span></header>
      <form id="mapping-form">
        <div class="mapping-step" ${ready ? 'data-ready' : ''}><h3>Колонки и период</h3><div class="form-grid">
          ${integrated ? '' : field('dateColumn', 'Дата', dateFields) + field('idColumn', 'ID', columns.map((col) => col.name))}
          ${field('target', ['ratio', 'share'].includes(prefs.aggregation) ? 'Числитель' : 'Целевой показатель', targets)}
          ${aggregationFields(work, prefs, prefs.target)}
          ${integrated || prefs.aggregation === 'share' ? '' : `<label class="field">Единица измерения<input name="unit" maxlength="20" value="${esc(prefs.unit ?? '')}" placeholder="Например, рубли"></label>`}
          <label class="field">Начальная дата<select name="before">${option('', 'Предпоследняя', prefs.before)}${dateOpts(dates, prefs.before ?? work.report?.before)}</select></label>
          <label class="field">Конечная дата<select name="after">${option('', 'Последняя', prefs.after)}${dateOpts(dates, prefs.after ?? work.report?.after)}</select></label></div>
          <p class="note">${needsColumn ? 'Заполните целевой показатель и выбранную колонку для каждой строки.' : 'Выберите целевой показатель и даты для сравнения.'}</p></div>
        <div class="mapping-step"><h3>Факторы</h3>
          <p class="note">Для обучения используются прошлые даты. Исключите признаки, рассчитанные на основе целевого показателя или будущих данных.</p>
          <details class="details" ${state.preview ? 'open' : ''}><summary>Проверить или изменить факторы</summary>
            <div class="criteria feature-list" role="group" aria-label="Признаки модели">${candidates.map((col) => {
              const audit = audits.get(col.name);
              return `<label class="check"><input type="checkbox" name="feature" value="${esc(col.name)}" ${picked.has(col.name) ? 'checked' : ''}>
                <span>${esc(titleOf(work, col.name))}${audit?.reason ? `<small>${esc(audit.reason)}</small>` : ''}</span></label>`;
            }).join('')}</div></details></div>
        <div class="form-actions"><button class="button" type="button" data-action="check-mapping" ${!ready || state.generating ? 'disabled' : ''}>Проверить структуру</button>
          <button class="button primary" type="submit" ${!ready || state.generating ? 'disabled' : ''}>Рассчитать вклады</button></div>
      </form></details>`;
  return title + `<div class="report-sheet data-workbench">${importer}${quality}</div>
    <section class="data-catalog" aria-labelledby="data-catalog-title">
      <h2 id="data-catalog-title">Настройка и источники</h2>${mapping}${evidence}${connections}</section>`;
}
