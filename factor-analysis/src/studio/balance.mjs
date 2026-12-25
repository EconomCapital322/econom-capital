import { day, esc, exact, n, signed, signedDecimal, tone } from './charts.mjs';
import { factorBars, pairChart, qualityChart, swarmChart } from './balance-charts.mjs';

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
        <strong title="Остаток долга ${group === 'added' ? 'на конец' : 'на начало'} периода">${exact(cohort.balance, ' ₽')}</strong></div>`;
    };
    const delta = (label, item, unit, diff) => `<div title="${level(item.start, unit)} → ${level(item.end, unit)}">
      <span>${label}</span><strong>${difference(item.change, diff)}</strong></div>`;
    return `<section class="balance-side">
      <header><h3>${title}</h3><strong class="${tone(side.valuation.change)}">
        <span>Δ${report.scenario === 'base' ? 'NPV' : 'PV стресса'}</span> ${signedDecimal(side.decimal.change, ' ₽')}</strong></header>
      <div class="balance-factors">
        ${event('added', 'Новые сделки')}${event('removed', 'Выбывшие сделки')}
        ${delta('Изменение ставки', rate, ' %', ' п. п.')}${delta('Изменение срока', days, ' дн.', ' дн.')}
      </div></section>`;
  });
  return `<section class="balance-overview" aria-label="Изменение структуры баланса">
    <header><h2>Структура баланса</h2><div class="balance-actions">
      <button class="text-button" type="button" data-action="fact-source" data-key="#balance-detail">Состав и средние</button>
      <button class="text-button" type="button" data-action="change-mode" data-key="structure">
        ${report.scenario === 'base' ? 'ML баланса' : 'ML баланса по базовой кривой'} →</button></div></header>
    <div class="balance-grid">${rows.join('')}</div>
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

function movements(side, key, table) {
  const groups = [['added', 'Новые'], ['removed', 'Выбывшие'], ['common', 'Общие']];
  const rows = groups.map(([group, label]) => {
    const value = field => group === 'common' ? side.common[field].end : side[group][field];
    return `<tr><th scope="row">${drill(key, group, label)}</th>${cell(n(value('count')))}${cell(exact(value('balance'), ' ₽'))}
      ${cell(level(value('rate'), ' %'))}${cell(exact(value('days'), ' дн.'))}</tr>`;
  });
  return table([['Состав'], ...['Сделки', 'Остаток', 'Ставка', 'Срок'].map(numberHead)], rows, sides[key] + ' · состав');
}

export function balanceDetails(report, table) {
  const content = Object.entries(sides).map(([key, title]) => {
    const side = report.balance[key];
    const gaps = Object.entries({ missingBalances: 'нет остатка', zeroBalances: 'нулевой остаток',
      rateMissing: 'нет ставки', daysMissing: 'нет срока' }).flatMap(([field, label]) => {
      const [start, end] = side.coverage[field];
      return start || end ? [`${label} · ${start} → ${end}`] : [];
    });
    return `<section class="balance-detail" id="balance-${key}"><h3>${title}</h3>
      ${valuesTable(side.metrics, title + ' · показатели', report, table)}
      ${gaps.length ? `<p class="status warn">${gaps.join('. ')}. При пропуске у сделки с весом среднее недоступно.</p>` : ''}
      ${movements(side, key, table)}
      <details class="details" id="balance-means-${key}"><summary>Изменение средневзвешенных показателей</summary>
        ${meanChanges(side, title, table)}
        ${!side.decomposition.rate || !side.decomposition.days ? '<p class="note">Для разложения нужны общие сделки с известными условиями и ненулевым весом на обе даты.</p>' : ''}
      </details>
      <details class="details" id="balance-common-${key}"><summary>Состав и общие сделки · ${n(side.common.count.end)}</summary>
        ${valuesTable(side.common, title + ' · общие договоры', report, table)}
        <p class="note">За период открыто ${side.added.opened} новых договоров. Из выбывших достигли срока ${side.removed.matured},
          выбыли раньше ${side.removed.beforeMaturity}. Причину нужно сверить с операциями.</p>
        <p class="note">Плановое погашение долга ${exact(side.principal.scheduled, ' ₽')}. Отклонение от плана ${signed(side.principal.deviation, ' ₽')}.</p>
        <button type="button" class="text-button" data-action="fact-source" data-key="#side-valuations">Вклады в изменение ${metricLabel(report)} →</button>
      </details></section>`;
  });
  return `<section id="balance-detail">
    <h2>Состав, ставки и сроки</h2>
    <p class="note">Ставка и срок взвешены по остатку долга. Выбывшие сделки показаны на начало периода, новые и общие — на конец.</p>
    <div class="balance-comparison">${content.join('')}</div></section>`;
}

export function sideValuations(report, table) {
  const parts = [['additions', 'Новые'], ['exclusions', 'Выбывшие'], ['commonChange', 'Общие'],
    ['scheduled', 'Платежи по начальному графику'], ['calendar', 'Сдвиг платежей по срокам'],
    ['revision', 'Пересмотр будущих потоков'], ['discount', 'Рыночная переоценка общих сделок']];
  const row = ([key, title]) => `<tr><th scope="row">${title}</th>${Object.keys(sides).map(side =>
    cell(signedDecimal(report.balance[side].decimal[key], ' ₽'))).join('')}</tr>`;
  const headings = [['Состав'], numberHead('Активы'), numberHead('Пассивы')];
  return `<details class="details" id="side-valuations"><summary>Изменение ${metricLabel(report)} по сторонам баланса</summary>
    ${table(headings, [...parts.slice(0, 3), ['change', 'Итого']].map(row), 'Вклады по сторонам')}
    <h3>Из чего состоит вклад общих сделок</h3>
    ${table([['Компонент'], ...headings.slice(1)], parts.slice(3).map(row), 'Общие сделки по сторонам')}</details>`;
}

function factorTable(study, keys, caption, table) {
  const { local, labels } = study;
  const importance = new Map(study.importance.map(item => [item.key, item]));
  const factors = new Map(local.factors.map(item => [item.key, item]));
  const contribution = local.correction == null ? 'Вклад в прогноз, ₽' : 'Вклад в поправку, ₽';
  return table([['Фактор'], ...['Значение', contribution, 'Средний |SHAP|', 'Знак совпал'].map(numberHead)],
    keys.map(key => {
      const item = factors.get(key);
      const global = importance.get(key);
      const input = key.endsWith('_rate') ? formatRate(item?.input) : exact(item?.input);
      return `<tr id="study-factor-${esc(key)}"><th scope="row">${esc(labels[key] ?? key)}</th>${cell(input)}${cell(signed(item?.value))}
        ${cell(exact(global?.meanAbsShap))}
        ${cell(item && local.refits ? item.signMatches + ' из ' + local.refits : '—')}</tr>`;
    }), caption);
}

export function studyMethod(study, table) {
  if (!study?.local) return '';
  const { local } = study;
  const rows = [...study.scores, ...Object.values(study.benchmarks ?? {})];
  const primary = new Set(study.primaryKeys);
  const helpers = local.factors.map(row => row.key).filter(key => !primary.has(key));
  const tests = study.scores[0].tests.map((test, i) => {
    const metrics = ['mae', 'rmse', 'r2', 'bias', 'aggregateError', 'observedTotal', 'predictedTotal'];
    return `<h3>Контроль ${i + 1} · до ${day(test.through)} · ${n(test.rows)} наблюдений</h3>
      ${table([['Модель'], ...['MAE', 'RMSE', 'R²', 'Смещение', 'Ошибка суммы', 'Факт', 'Оценка'].map(numberHead)],
        rows.map(row => `<tr><th scope="row">${esc(row.name)}</th>${metrics.map(field =>
          cell(field === 'r2' ? formatRate(row.tests[i][field]) : exact(row.tests[i][field]))).join('')}</tr>`),
        'Полные метрики · контроль ' + (i + 1))}`;
  });
  return `<details class="details" id="study-context"><summary>Поправка ${esc(study.model)} и вспомогательные признаки</summary>
    <p>Базовая поправка ${signed(local.correctionBaseline, ' ₽')} и вклады всех отобранных признаков дают ${signed(local.correction, ' ₽')}.
      С учётом изменения чистого остатка ${signed(local.principal, ' ₽')} оценка составляет ${signed(local.prediction, ' ₽')}.</p>
    <p class="note">Объём новых и выбывших сделок дан в процентах от начальных остатков обеих сторон. Среднее |SHAP| указано в ₽ на 1 млн ₽. Знак сравнивается при повторном обучении. Прочерк в столбце вклада означает, что признак исключён при отборе.</p>
    ${factorTable(study, [...primary], 'Основные факторы баланса', table)}
    <h3>Вспомогательные признаки · ${n(helpers.length)}</h3>
    ${helpers.length ? factorTable(study, helpers, 'Вспомогательные признаки', table) : ''}
    <p class="note">Движение общих договоров учитывает погашения. Проценты оценены по остатку, ставке и сроку в годах. Дисконт рассчитан при возврате долга в конце срока.</p>
    </details>
    <details class="details" id="study-quality"><summary>Подбор и полные результаты проверки моделей</summary>
      <p>Обучение до ${day(study.trainedThrough)} · ${study.trainingRows} наблюдений.
        Контроль ${day(study.controlStart)} — ${day(study.controlThrough)} · ${study.controlRows}. Исключено ${study.excluded ?? 0}.</p>
      <p class="note">Ошибки и суммы в ₽ на 1 млн ₽ начальных остатков. R² безразмерен. Для подбора использованы только прошлые периоды, для контроля — полное изменение при начальной кривой.</p>
      ${table([['Модель'], ...['MAE подбора', 'MAE · контроль 1', 'MAE · контроль 2'].map(numberHead)],
        rows.map(row => `<tr><th scope="row">${esc(row.name)}</th>${cell(exact(row.selectionMae))}
          ${row.tests.map(test => cell(exact(test.mae))).join('')}</tr>`), 'Сравнение моделей структуры')}
      ${tests.join('')}
      ${study.additive?.length ? `<p class="note">MAE аддитивного ориентира для проверки пар по периодам · ${study.additive.map(r => exact(r.additiveMae)).join(' и ')}.</p>` : ''}
      ${study.warnings.map(text => `<p class="note">${esc(text)}</p>`).join('')}
    </details>
    <details class="details" id="study-support"><summary>Проверка нелинейности и взаимодействий</summary>
      <p>Опора ALE ограничена диапазоном обучения и границами Тьюки. Повторные выборки и переобучения проверяют устойчивость формы. В ML баланса форма остаётся предварительной.</p>
      ${table([['Признак'], ['Наблюдений'], ['Диапазон'], ['Совпадение формы'], ['Вне опоры']],
        study.effects.map(effect => `<tr><th scope="row">${esc(study.labels[effect.key])}</th>
          ${cell(n(effect.support))}${cell(effect.range?.map(n).join(' … ') ?? '—')}
          ${cell(effect.stability == null ? '—' : exact(100 * effect.stability, ' %'))}${cell(n(effect.outsideTrainingRows))}</tr>`), 'Опора и устойчивость ALE')}
      <p>Проверяем вариацию в обоих периодах и отсутствие сильной корреляции. Сила пары должна достигать 2% стандартного отклонения цели и меняться не более чем вдвое при переобучении. В обоих периодах Extra Trees должен обойти аддитивный ориентир, а исключение пары увеличить MAE. Показываем до трёх сильнейших прошедших проверку пар.</p>
    </details>`;
}

export function structurePanel(work, mode, busy, effects) {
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
  if (!local) return `<section id="structure-study" class="balance-study">
    <h2>Недостаточно данных</h2><p>${source} Пригодных наблюдений — ${study.observations}. Исключено — ${study.excluded ?? 0}.</p>
    <p>При начальной кривой ${signed(study.fixedChange, ' ₽')}. Переоценка конечных потоков ${signed(study.repricing, ' ₽')}.
      Фактическое изменение NPV ${signed(study.actualChange, ' ₽')}.</p>
    ${study.warnings.map(text => `<p class="status warn">${esc(text)}</p>`).join('')}</section>`;
  const relative = local.residualPercent == null ? '' : exact(local.residualPercent) + '% от модуля факта';
  const totals = [['Факт при начальной кривой', study.fixedChange], ['Оценка · ' + esc(study.model), local.prediction],
    ['Необъяснённый остаток', local.residual, relative], ['Переоценка по новой кривой', study.repricing]];
  const amount = ([name, value, note]) => `<div><dt>${name}</dt><dd>${signed(value, ' ₽')}${note ? ` <small>${note}</small>` : ''}</dd></div>`;
  const shap = mode === 'shap';
  const helpers = local.factors.filter(item => !study.primaryKeys.includes(item.key));
  const warnings = study.warnings.filter(text => !text.startsWith('Учебная кривая'));
  // Show material residual and direction warnings before general modelling caveats.
  const alert = warnings.find(text => text.includes('ошиблась в направлении'))
    ?? warnings.find(text => text.includes('Остаток') || text.includes('остаток превышает')) ?? warnings[0];
  return `<section id="structure-study" class="balance-study">
    <dl class="study-totals">${totals.map(amount).join('')}</dl>
    <dl class="study-bridge" aria-label="Как получена оценка">
      ${amount(['Изменение чистого остатка', local.principal])}
      ${amount(['Поправка модели', local.correction])}
      ${amount(['Оценка при начальной кривой', local.prediction])}
    </dl>
    ${warnings.length ? `<div class="status warn">${esc(alert)}${warnings.length > 1 ?
      ` <button type="button" class="text-button" data-action="fact-source" data-key="#study-quality">Все ограничения (${n(warnings.length)})</button>` : ''}</div>` : ''}
    <section class="study-part" id="study-factors">
      <header class="study-head"><h2>Факторы баланса</h2>
        <div class="segmented" role="group" aria-label="Анализ факторов">
          <button type="button" data-action="study-mode" data-key="cash" aria-pressed="${!shap}">Денежные вклады</button>
          <button type="button" data-action="study-mode" data-key="shap" aria-pressed="${shap}">SHAP-анализ</button>
        </div></header>
      ${shap ? swarmChart(study, busy) : factorBars(study)}
      <p class="note">В расчёте также учтены вспомогательные признаки (${helpers.length}).
        <button class="text-button" type="button" data-action="fact-source" data-key="#study-context">Полное разложение поправки →</button></p>
    </section>
    <section class="study-part" id="study-dependencies">${effects}</section>
    <section class="study-part" id="study-pairs"><h2>Взаимодействия факторов</h2>${pairChart(study)}</section>
    <section class="study-part" id="study-mae">
      <header class="study-head"><h2>Качество моделей</h2>
        <button type="button" class="text-button" data-action="fact-source" data-key="#study-quality">Все метрики →</button></header>
      ${qualityChart(study)}</section>
  </section>`;
}
