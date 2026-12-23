import { day, esc, exact, n, short, signed, signedDecimal, tone } from './charts.mjs';

const sides = { ASSET: 'Активы', LIABILITY: 'Пассивы' };
const metrics = [
  ['count', 'Сделки', '', ''], ['balance', 'Остаток', ' ₽', ' ₽'],
  ['rate', 'Ставка', ' %', ' п. п.'], ['days', 'До погашения', ' дн.', ' дн.'],
];
const cell = (value) => `<td class="num">${value}</td>`;
const numberHead = (label) => [label, 'num'];
const metricLabel = (report) => report.scenario === 'base' ? 'NPV' : 'ΔPV';
const precise = new Intl.NumberFormat('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
const level = (value, unit) => (unit === ' %' || unit === ' п. п.') && Number.isFinite(value)
  && (value === 0 || Math.abs(value) >= .00005) ? precise.format(value || 0) + unit : exact(value, unit);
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
        <span title="${exact(cohort.balance, ' ₽')}">${short(cohort.balance, ' ₽')}</span></div>`;
    };
    const row = (label, item, unit, diff) => `<div><span>${label}</span>
      <span>${level(item.start, unit)} → ${level(item.end, unit)}</span><strong>${difference(item.change, diff)}</strong></div>`;
    return `<section class="balance-side"><header><h3>${title}</h3>
        <strong class="${tone(side.valuation.change)}" title="Изменение ${metricLabel(report)} по стороне">
          <span>Изменение ${metricLabel(report)}</span> ${signedDecimal(side.decimal.change, ' ₽')}</strong></header>
      <div class="balance-events">${event('added', 'Новые')}${event('removed', 'Выбывшие')}</div>
      <div class="balance-means">${row('Ставка', rate, ' %', ' п. п.')}${row('До погашения', days, ' дн.', ' дн.')}</div>
    </section>`;
  });
  return `<section class="balance-overview" aria-label="Изменение структуры баланса">
    <header><h2>Структура баланса</h2><button class="text-button" type="button" data-action="fact-source"
      data-key="#balance-detail">Разобрать состав и средние →</button></header>
    <div class="balance-grid">${rows.join('')}</div>
    <p class="note">Суммы новых и выбывших сделок показаны по остатку долга. Ставка и оставшийся срок взвешены по остатку на каждую дату.</p>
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
      <details class="details" open><summary>Изменение средневзвешенных показателей</summary>
        ${meanChanges(side, title, table)}
        <p class="note">Сначала исключаем выбывшие сделки, затем сравниваем общие и добавляем новые. Для разложения нужна ненулевая общая группа на обе даты.</p>
      </details>
      <details class="details"><summary>Общие сделки · ${n(side.common.count.end)}</summary>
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

function modelTables(study, table) {
  const { local, labels } = study;
  const benchmarks = study.benchmarks ?? {};
  const scores = table([['Модель'], ...['MAE подбора', 'MAE · контроль 1', 'MAE · контроль 2'].map(numberHead)],
    [...study.scores, ...Object.values(benchmarks)].map(row => `<tr><th scope="row">${esc(row.name)}</th>${cell(exact(row.selectionMae))}
      ${row.tests.map(test => cell(exact(test.mae))).join('')}</tr>`), 'Сравнение моделей структуры');
  const scoresByKey = new Map(study.importance.map(item => [item.key, item]));
  const primary = new Set(study.primaryKeys ?? local.factors.map(item => item.key));
  const factors = table([['Признак'], ...['Значение', 'Вклад в поправку, ₽', 'Знак совпал', 'Средний |SHAP|', 'Рост MAE'].map(numberHead)],
    [...local.factors].sort((a, b) => Number(primary.has(b.key)) - Number(primary.has(a.key))).map(item => {
      const global = scoresByKey.get(item.key);
      const input = item.key.endsWith('_rate') ? level(item.input, ' п. п.') : exact(item.input);
      const label = (primary.has(item.key) ? '' : 'Контекст · ') + labels[item.key];
      return `<tr><th scope="row">${esc(label)}</th>${cell(input)}${cell(signed(item.value))}
        ${cell(item.signMatches + ' из ' + local.refits)}${cell(exact(global.meanAbsShap))}${cell(signed(global.value))}</tr>`;
    }), 'Вклады и глобальная важность структуры');
  const relative = local.residualPercent == null ? '' : `, или ${exact(local.residualPercent)}% от модуля факта`;
  return `<h3>Оценка при начальной кривой · ${esc(study.model)}</h3>
    <dl class="study-bridge">${[['Изменение чистого остатка', local.principal], ['Поправка модели', local.correction],
      ['Оценка изменения NPV', local.prediction]].map(([title, value]) =>
        `<div><dt>${title}</dt><dd class="${tone(value)}">${signed(value, ' ₽')}</dd></div>`).join('')}</dl>
    <p>Необъяснённый остаток ${signed(local.residual, ' ₽')}${relative}. Это разница между фактом при начальной кривой и оценкой.</p>
    <p class="note">К изменению долга по активам за вычетом пассивов прибавляем оценку влияния процентов и дисконтирования.
      Базовая поправка ${signed(local.correctionBaseline, ' ₽')}. Вклады ниже объясняют отклонение от неё.</p>
    <h3>Качество на прошлых периодах</h3>
    <p class="note">Обучение до ${day(study.trainedThrough)} · ${study.trainingRows} наблюдений.
      Контроль с ${day(study.controlStart)} по ${day(study.controlThrough)} · ${study.controlRows}.
      Средняя абсолютная ошибка (MAE) полной оценки в рублях на 1 млн ₽ начальных остатков обеих сторон.
      Все модели, включая медиану, оценивают поправку. Два последних ориентира обходятся без неё.</p>${scores}
    <h3>Что влияет на поправку</h3>
    <p class="note">Вклады пересчитаны в рубли портфеля. Для проверки знака последовательно исключали блоки обучения.
      Последние два столбца показывают глобальную важность на контроле в рублях на 1 млн ₽.
      Объёмы новых и выбывших сделок и движение остатков общих договоров выражены в процентах от начальной суммы остатков обеих сторон.
      Сначала показаны основные факторы, затем признаки контекста.</p>
    <p class="note">Два приближения учитывают, на какой срок размещены деньги. Для процентов берём остаток × годовую ставку × срок в годах.
      Для дисконта предполагаем возврат долга в конце срока. Оба изменения рассчитаны за вычетом пассивов и отдельно к оценке не прибавляются.</p>${factors}`;
}

function modelPairs(study, table) {
  const pairTable = (items, caption) => table([['Пара'], ...['Сила', 'При переобучении', 'Рост MAE без пары'].map(numberHead)],
    items.map(item => `<tr><th scope="row">${esc(study.labels[item.a])} × ${esc(study.labels[item.b])}
    ${item.correlated ? ' · сильная корреляция' : ''}</th>${cell(exact(item.strength))}
    ${cell(exact(item.refitMin) + ' – ' + exact(item.refitMax))}${cell(signed(item.holdoutGain))}</tr>`), caption);
  const priority = study.interactions.filter(item => item.priority);
  return `<h3>Взаимодействия TreeSHAP</h3>
    <p class="note">Сила — средний модуль совместного эффекта на поправку на контроле. Положительный прирост ошибки при его исключении поддерживает связь.
      Единица — рубли на 1 млн ₽. Парные эффекты уже распределены по признакам.</p>
    ${priority.length ? pairTable(priority, 'Приоритетные пары факторов баланса') : ''}
    <details class="details"><summary>Все пары · ${study.interactions.length}</summary>
      ${pairTable(study.interactions, 'Все взаимодействия структуры')}
    </details>`;
}

export function structurePanel(work, table, busy, effects) {
  const study = work.report.structureML;
  const synthetic = work.source === 'integrated' && work.portfolioSource === 'synthetic';
  const source = synthetic
    ? 'Для всех учебных портфелей и выбранного портфеля зафиксирована одна базовая кривая на ' + day(work.report.before) + '. Потоки рассчитывает C++.'
    : 'Для каждого непересекающегося интервала загруженной истории сохранена его собственная начальная кривая.';
  const intro = `<h2>Изменение NPV при фиксированной кривой</h2>
    <p>Один портфель за один интервал даёт одно наблюдение. Для обеих дат используем дисконт-факторы начала интервала.
      ${source}</p>`;
  if (!study) return `<section id="structure-study" class="balance-study">${intro}
    <button type="button" class="button primary" data-action="study" ${busy ? 'disabled' : ''}>
      ${synthetic ? 'Рассчитать учебные портфели' : 'Проверить историю и обучить модель'}</button></section>`;
  const warnings = study.warnings.map(text => `<p class="status warn">${esc(text)}</p>`).join('');
  return `<section id="structure-study" class="balance-study">${intro}
    <dl class="study-totals">${[['При начальной кривой', study.fixedChange], ['Переоценка конечных потоков', study.repricing],
      ['Фактическое изменение NPV', study.actualChange]].map(([label, amount]) =>
        `<div><dt>${label}</dt><dd class="${tone(amount)}">${signed(amount, ' ₽')}</dd></div>`).join('')}</dl>
    <p class="note">Это последовательная оценка того же изменения NPV. Она включает движение состава, погашения и течение времени.
      Модель исследует связи между наблюдаемыми изменениями. Причинность требует отдельной проверки.</p>
    ${study.termRatio ? `<p>Отношение среднего срока активов к среднему сроку пассивов ·
      ${exact(study.termRatio.start)} → ${exact(study.termRatio.end)}. В модели оба срока учитываются отдельно.</p>` : ''}
    ${study.status === 'insufficient' ? '<h3>Недостаточно данных</h3>' : ''}
    <p>Пригодных наблюдений — ${study.observations}. Исключено — ${study.excluded ?? 0}.</p>${warnings}
    ${study.local ? `${modelTables(study, table)}
      <h3>Исследование нелинейности · ${esc(study.tree)}</h3>
      <p class="note">Графики показывают поведение поправки у лучшей древесной модели по прошлым периодам. Формы и пары предварительные.
        На контроле MAE дерева и аддитивной модели по блокам — ${study.additive.map(row =>
          exact(row.treeMae) + ' и ' + exact(row.additiveMae)).join(' · ')} ₽ на 1 млн ₽.</p>
      ${effects}${modelPairs(study, table)}` : ''}
  </section>`;
}
