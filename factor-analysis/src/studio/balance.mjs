import { day, esc, exact, n, signed, signedDecimal, tone } from './charts.mjs';

const sides = { ASSET: 'Активы', LIABILITY: 'Пассивы' };
const metrics = [
  ['count', 'Сделки', '', ''], ['balance', 'Остаток', ' ₽', ' ₽'],
  ['rate', 'Ставка', ' %', ' п. п.'], ['days', 'До погашения', ' дн.', ' дн.'],
];
const cell = (value) => `<td class="num">${value}</td>`;
const numberHead = (label) => [label, 'num'];
const metricLabel = (report) => report.scenario === 'base' ? 'NPV' : 'ΔPV';
const precise = new Intl.NumberFormat('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
const formatRate = (value, unit = '') => Number.isFinite(value) && (value === 0 || Math.abs(value) >= .00005)
  ? precise.format(value || 0) + unit : exact(value, unit);
const level = (value, unit) => unit === ' %' || unit === ' п. п.' ? formatRate(value, unit) : exact(value, unit);
const difference = (value, unit) => (value > 0 ? '+' : '') + level(value, unit);
const drill = (side, group, text) => `<button type="button" class="text-button" data-action="balance-deals"
  data-side="${side}" data-key="${group}" aria-label="${sides[side]} · ${text}">${text}</button>`;

export function balanceOverview(report) {
  const rows = Object.entries(sides).map(([key, title]) => {
    const side = report.balance[key];
    const { rate, days } = side.metrics;
    const event = (group, label) => {
      const cohort = side[group];
      return `<div>${drill(key, group, label + ' · ' + n(cohort.count))}
        <strong>${exact(cohort.balance, ' ₽')}</strong></div>`;
    };
    const row = (label, item, unit, diff) => `<div><span>${label}</span>
      <span>${level(item.start, unit)} → ${level(item.end, unit)}</span><strong>${difference(item.change, diff)}</strong></div>`;
    return `<section class="balance-side"><header><h3>${title}</h3>
        <strong class="${tone(side.valuation.change)}">
          <span>Изменение ${metricLabel(report)}</span> ${signedDecimal(side.decimal.change, ' ₽')}</strong></header>
      <div class="balance-factors">
        ${event('added', 'Новые сделки')}${event('removed', 'Выбывшие сделки')}
        ${row('Ставка', rate, ' %', ' п. п.')}${row('До погашения', days, ' дн.', ' дн.')}
      </div>
    </section>`;
  });
  return `<section class="balance-overview" aria-label="Изменение структуры баланса">
    <header><h2>Структура баланса</h2><div class="balance-actions">
      <button class="text-button" type="button" data-action="fact-source" data-key="#balance-detail">Состав и средние</button>
      <button class="text-button" type="button" data-action="change-mode" data-key="structure">
        ${report.scenario === 'base' ? 'ML баланса' : 'ML баланса по базовой кривой'} →</button></div></header>
    <div class="balance-grid">${rows.join('')}</div>
    <p class="note">У новых сделок показан остаток на конец периода, у выбывших — на начало. Ставка и срок до погашения взвешены по остатку долга.</p>
  </section>`;
}

function valuesTable(values, title, report, table) {
  return table([['Показатель'], ...[day(report.before), day(report.after), 'Изменение', 'К началу'].map(numberHead)],
    metrics.map(([key, label, unit, diff]) => {
      const item = values[key];
      const levels = key === 'count' ? n : level;
      const delta = key === 'count' ? (item.change > 0 ? '+' : '') + n(item.change) : difference(item.change, diff);
      return `<tr><th scope="row">${label}</th>${cell(levels(item.start, unit))}${cell(levels(item.end, unit))}
        ${cell(delta)}${cell(difference(item.relative, ' %'))}</tr>`;
    }), title);
}

function meanChanges(side, title, table) {
  const parts = [['removed', 'Выбытие'], ['weights', 'Перераспределение остатков общих сделок'],
    ['calendar', 'Течение времени'], ['terms', 'Изменение условий общих сделок'], ['added', 'Пополнение']];
  const column = (key, part, unit) => cell(difference(side.decomposition[key]?.[part], unit));
  return table([['Этап'], numberHead('Ставка'), numberHead('До погашения')],
    parts.map(([part, label]) => `<tr><th scope="row">${label}</th>${column('rate', part, ' п. п.')}${column('days', part, ' дн.')}</tr>`),
    title + ' · изменение средних');
}

function movements(side, key, report, table) {
  const events = [['added', 'Новые', 'additions'], ['removed', 'Выбывшие', 'exclusions']];
  const rows = events.map(([group, label, component]) => {
    const item = side[group];
    return `<tr><th scope="row">${drill(key, group, label)}</th>${cell(n(item.count))}${cell(exact(item.balance, ' ₽'))}
      ${cell(level(item.rate, ' %'))}${cell(exact(item.days, ' дн.'))}${cell(signedDecimal(side.decimal[component], ' ₽'))}</tr>`;
  });
  const common = side.common;
  rows.push(`<tr><th scope="row">${drill(key, 'common', 'Общие')}</th>${cell(n(common.count.end))}
    ${cell(exact(common.balance.end, ' ₽'))}${cell(level(common.rate.end, ' %'))}${cell(exact(common.days.end, ' дн.'))}
    ${cell(signedDecimal(side.decimal.commonChange, ' ₽'))}</tr>`);
  return table([['Состав'], ...['Сделки', 'Остаток', 'Ставка', 'Срок', 'Вклад в ' + metricLabel(report)].map(numberHead)],
    rows, sides[key] + ' · состав') +
    `<p class="note">Выбывшие показаны на начало, остальные — на конец. Среди новых открыто в периоде по дате договора — ${side.added.opened}.
      Среди выбывших срок наступил у ${side.removed.matured}, до погашения исчезли из снимка ${side.removed.beforeMaturity}.
      Причина досрочного выбытия требует подтверждения по операциям.</p>`;
}

export function balanceDetails(report, table) {
  const content = Object.entries(sides).map(([key, title]) => {
    const side = report.balance[key];
    const gaps = Object.entries({ missingBalances: 'нет остатка', zeroBalances: 'нулевой остаток',
      rateMissing: 'нет ставки', daysMissing: 'нет срока' }).flatMap(([field, label]) => {
      const [start, end] = side.coverage[field];
      return start || end ? [`${label} · ${start} → ${end}`] : [];
    });
    const parts = [['scheduled', 'Платежи по начальному графику'], ['calendar', 'Сдвиг оставшихся платежей по срокам'],
      ['revision', 'Пересмотр будущих потоков'], ['discount', 'Рыночная переоценка общих сделок']];
    return `<section class="balance-detail"><h3>${title}</h3>
      ${valuesTable(side.metrics, title + ' · показатели', report, table)}
      ${gaps.length ? `<p class="status warn">${gaps.join('. ')}. Нулевые остатки имеют нулевой вес. При пропуске у сделки с весом среднее недоступно.</p>` : ''}
      ${movements(side, key, report, table)}
      <details class="details" id="balance-means-${key}"><summary>Изменение средневзвешенных показателей</summary>
        ${meanChanges(side, title, table)}
        <p class="note">Сначала исключаем выбывшие сделки, затем сравниваем общие и добавляем новые. Для разложения нужна ненулевая общая группа на обе даты.</p>
      </details>
      <details class="details" id="balance-common-${key}"><summary>Общие сделки · ${n(side.common.count.end)}</summary>
        ${valuesTable(side.common, title + ' · общие договоры', report, table)}
        <p class="note">Плановое погашение долга — ${exact(side.principal.scheduled, ' ₽')}. Остаток к плану — ${signed(side.principal.deviation, ' ₽')}.
          Для выделения фактических досрочных погашений нужны данные об операциях.</p>
        ${table([['Компонент'], numberHead('Вклад в ' + metricLabel(report))], parts.map(([part, label]) =>
          `<tr><th scope="row">${label}</th>${cell(signedDecimal(side.decimal[part], ' ₽'))}</tr>`), title + ' · изменение оценки общих сделок')}
      </details></section>`;
  });
  return `<section id="balance-detail"><h2>Состав, ставки и сроки</h2>
    <p class="note">Вес сделки равен модулю остатка долга. Срок измеряется в днях до погашения. Изменения средних уже отражают движение состава.
    Денежные вклады по группам входят в общую сверку один раз. Прочерк означает, что показателя нет или база сравнения непригодна.</p>
    ${content.join('')}</section>`;
}

function factorTable(study, keys, caption, table) {
  const { local, labels } = study;
  const importance = new Map(study.importance.map(item => [item.key, item]));
  const factors = new Map(local.factors.map(item => [item.key, item]));
  const contribution = local.correction == null ? 'Вклад в прогноз, ₽' : 'Вклад в поправку, ₽';
  return table([['Фактор'], ...['Значение', contribution, 'Средний |SHAP|', 'Рост MAE', 'Знак совпал'].map(numberHead)],
    keys.map(key => {
      const item = factors.get(key);
      const global = importance.get(key);
      const input = key.endsWith('_rate') ? formatRate(item?.input) : exact(item?.input);
      return `<tr><th scope="row">${esc(labels[key] ?? key)}</th>${cell(input)}${cell(signed(item?.value))}
        ${cell(exact(global?.meanAbsShap))}${cell(signed(global?.value))}
        ${cell(item && local.refits ? item.signMatches + ' из ' + local.refits : '—')}</tr>`;
    }), caption);
}

function pairTable(study, pairs, caption, table) {
  return table([['Пара'], ...['Сила связи', 'При переобучении', 'Изменение MAE без пары'].map(numberHead)],
    pairs.map(item => `<tr><th scope="row">${esc(study.labels[item.a])} × ${esc(study.labels[item.b])}
    ${item.priority ? ' · Задана заранее' : ''}${item.correlated ? ' · сильная корреляция' : ''}</th>${cell(exact(item.strength))}
    ${cell(exact(item.refitMin) + ' – ' + exact(item.refitMax))}${cell(signed(item.holdoutGain))}</tr>`), caption);
}

function primaryPairs(study, pairs, table) {
  // Rank only comparable pairs. Removing an informative interaction increases held-out error.
  const leading = pairs.filter(p => p.holdoutGain > 0 && p.strength > 0)
    .sort((a, b) => b.strength - a.strength).slice(0, 3);
  const other = pairs.filter(p => !leading.includes(p));
  return `<h3>Взаимодействия основных факторов</h3>
    <p class="note">TreeSHAP · ${esc(study.tree)}. Выделяем до трёх пар, без которых выросла ошибка на контроле.
      Сила связи — средний модуль парного эффекта. Единица измерения для всех столбцов — ₽ на 1 млн ₽.
      Эти связи не доказывают причинность. Прибавлять их к вкладам нельзя.</p>
    ${leading.length ? pairTable(study, leading, 'Ведущие пары основных факторов', table)
      : '<p class="status warn">Нет пар основных факторов, для которых исключение парного эффекта показало рост ошибки на контроле.</p>'}
    ${other.length ? `<details class="details"><summary>Остальные пары основных факторов · ${n(other.length)}</summary>
      ${pairTable(study, other, 'Остальные пары основных факторов', table)}</details>` : ''}`;
}

function qualityPanel(study, table) {
  const rows = [...study.scores, ...Object.values(study.benchmarks ?? {})];
  return `<details class="details" id="study-quality"><summary>Качество модели и сравнение с ориентирами</summary>
    <p class="note">Обучение до ${day(study.trainedThrough)} · ${study.trainingRows} наблюдений.
      Контроль с ${day(study.controlStart)} по ${day(study.controlThrough)} · ${study.controlRows}.
      Средняя абсолютная ошибка (MAE) приведена в ₽ на 1 млн ₽ начальных остатков. Меньше — точнее.</p>
    ${table([['Модель'], ...['MAE подбора', 'MAE · контроль 1', 'MAE · контроль 2'].map(numberHead)],
      rows.map(row => `<tr><th scope="row">${esc(row.name)}</th>${cell(exact(row.selectionMae))}
        ${row.tests.map(test => cell(exact(test.mae))).join('')}</tr>`), 'Сравнение моделей структуры')}
    <p class="note">В подборе участвовали только прошлые периоды. На двух контрольных блоках сравнивается полное изменение NPV при начальной кривой.</p>
  </details>`;
}

function amounts(rows, className) {
  return `<dl class="${className}">${rows.map(([label, amount, note]) =>
    `<div><dt>${label}</dt><dd>${signed(amount, ' ₽')}${note ? ` <small>${note}</small>` : ''}</dd></div>`).join('')}</dl>`;
}

function termRatio(study) {
  const ratio = study.termRatio;
  return ratio ? `<p class="note">Отношение средних сроков активов и пассивов · ${exact(ratio.start)} → ${exact(ratio.end)}.</p>` : '';
}

function modelResearch(study, table, effects, source) {
  const { local } = study;
  const primary = new Set(study.primaryKeys ?? local.factors.map(item => item.key));
  const helpers = local.factors.map(item => item.key).filter(key => !primary.has(key));
  const mainPair = pair => primary.has(pair.a) && primary.has(pair.b);
  // Keep the pre-specified comparisons easy to find in the collapsed tables.
  const pairs = [...study.interactions].sort((a, b) => Number(!!b.priority) - Number(!!a.priority));
  const auxiliaryPairs = pairs.filter(pair => !mainPair(pair));
  const correction = local.correction != null;
  return `<h3>Основные факторы баланса</h3>
    <p class="note">${correction ? 'Вклад в поправку за период указан в рублях. Полная поправка учитывает и вспомогательные признаки.' : 'Вклад в прогноз за период указан в рублях.'}
      Средний |SHAP| и рост ошибки (MAE) при перестановке показывают важность на контроле в ₽ на 1 млн ₽.
      Знак проверен при повторном обучении.</p>
    ${factorTable(study, [...primary], 'Основные факторы баланса', table)}
    <p class="note">Объём сделок дан в процентах от начальных остатков обеих сторон. Прочерк означает, что оценка недоступна.</p>
    ${primaryPairs(study, pairs.filter(mainPair), table)}
    <details class="details" id="study-dependencies"><summary>Зависимости и нелинейность · ${esc(study.tree)}</summary>
      <p class="note">Проверяем, описывает ли дерево ${correction ? 'поправку' : 'изменение NPV'} точнее аддитивной модели.
        MAE в ₽ на 1 млн ₽ по контрольным блокам (дерево / аддитивная модель) — ${study.additive.map(row =>
          exact(row.treeMae) + ' / ' + exact(row.additiveMae)).join(' · ')}. Меньше — точнее.</p>
      ${effects}
    </details>
    ${qualityPanel(study, table)}
    <details class="details" id="study-context"><summary>Расчёт оценки и вспомогательные признаки · ${n(helpers.length)}</summary>
      <p class="note">${source} Пригодных наблюдений — ${study.observations}. Исключено — ${study.excluded ?? 0}.</p>
      ${correction ? `<p>К изменению остатков активов за вычетом пассивов прибавляем поправку на проценты и дисконтирование.
        В неё входят базовая поправка ${signed(local.correctionBaseline, ' ₽')} и вклады всех признаков.</p>
        ${amounts([['Изменение чистого остатка', local.principal], ['Поправка модели', local.correction]], 'study-bridge')}`
        : `<p>Базовый прогноз ${signed(local.baseline, ' ₽')} и вклады всех признаков дают оценку изменения NPV.</p>`}
      <p>Переоценка конечных потоков ${signed(study.repricing, ' ₽')} вместе с изменением при начальной кривой даёт полное изменение NPV ${signed(study.actualChange, ' ₽')}.</p>
      ${termRatio(study)}
      ${helpers.length ? factorTable(study, helpers, 'Вспомогательные признаки', table) : ''}
      ${correction ? `<p class="note">Движение общих договоров учитывает погашения. Проценты приближённо равны произведению остатка, ставки и срока в годах.
        Дисконт рассчитан при условии возврата долга в конце срока. Эти признаки уже учтены в поправке.</p>` : ''}
      ${auxiliaryPairs.length ? `<details class="details"><summary>Пары со вспомогательными признаками · ${n(auxiliaryPairs.length)}</summary>
        ${pairTable(study, auxiliaryPairs, 'Пары со вспомогательными признаками', table)}</details>` : ''}
    </details>`;
}

export function structurePanel(work, table, busy, effects) {
  const study = work.report.structureML;
  const synthetic = work.source === 'integrated' && work.portfolioSource === 'synthetic';
  const source = synthetic
    ? 'Учебные портфели и выбранный портфель оценены по одной базовой кривой на ' + day(work.report.before) + '.'
    : 'Каждый интервал загруженной истории оценён по своей начальной кривой.';
  const title = 'Изменение NPV при начальной кривой';
  if (!study) return `<section id="structure-study" class="balance-study"><h2>${title}</h2>
    <p>Оценим, как состав, ставки и сроки активов и пассивов связаны с изменением NPV. Одно наблюдение — портфель за один интервал.</p>
    <p class="note">${source}</p>
    <button type="button" class="button primary" data-action="study" ${busy ? 'disabled' : ''}>
      ${synthetic ? 'Рассчитать учебные портфели' : 'Проверить историю и обучить модель'}</button></section>`;
  const { local } = study;
  const relative = local?.residualPercent == null ? '' : exact(local.residualPercent) + '% от модуля факта';
  const totals = local ? [['Факт при начальной кривой', study.fixedChange], ['Оценка · ' + esc(study.model), local.prediction],
    ['Необъяснённый остаток', local.residual, relative]] : [['При начальной кривой', study.fixedChange],
    ['Переоценка конечных потоков', study.repricing], ['Фактическое изменение NPV', study.actualChange]];
  return `<section id="structure-study" class="balance-study">
    ${local ? '' : `<h2>Недостаточно данных</h2><p>${source} Пригодных наблюдений — ${study.observations}. Исключено — ${study.excluded ?? 0}.</p>`}
    ${amounts(totals, 'study-totals')}
    ${study.warnings.length ? `<div class="status warn">${study.warnings.map(text => `<p>${esc(text)}</p>`).join('')}</div>` : ''}
    ${local ? modelResearch(study, table, effects, source) : termRatio(study)}
  </section>`;
}
