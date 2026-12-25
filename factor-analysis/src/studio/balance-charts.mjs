import { day, esc, exact, n, short, signed, tone } from './charts.mjs';

const names = {
  asset_added: 'Новые активы', asset_removed: 'Выбывшие активы',
  asset_rate: 'Изменение ставки активов', asset_days: 'Изменение срока активов',
  liability_added: 'Новые пассивы', liability_removed: 'Выбывшие пассивы',
  liability_rate: 'Изменение ставки пассивов', liability_days: 'Изменение срока пассивов',
};
const label = (study, key) => names[key] ?? study.labels[key] ?? key;
const unit = ' ₽ на 1 млн ₽';
const inputFormat = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 5 });

function inputLabel(key, value) {
  if (!Number.isFinite(value)) return '—';
  const suffix = key.endsWith('_rate') ? ' п. п.' : key.endsWith('_days') ? ' дн.' : ' %';
  return inputFormat.format(value) + suffix;
}

function axis(maximum, caption) {
  const edge = maximum ? short(maximum) : '';
  return `<div class="factor-axis" aria-hidden="true"><span>Фактор</span>
    <div><span>${edge && '−' + edge}</span><span>0</span><span>${edge && '+' + edge}</span></div>
    <span>${caption}</span></div>`;
}

export function factorBars(study) {
  const byKey = new Map(study.local.factors.map(row => [row.key, row]));
  const rows = study.primaryKeys.map(key => byKey.get(key));
  const maximum = Math.max(0, ...rows.map(item => Math.abs(item?.value ?? 0)));
  const factors = study.primaryKeys.map((key, index) => {
    const row = rows[index];
    const value = row?.value;
    const width = maximum && row ? Math.abs(value) * 50 / maximum : 0;
    const hint = row ? `${label(study, key)} ${inputLabel(key, row.input)} · вклад ${signed(value, " ₽")}` : 'Признак исключён при отборе';
    return `<div class="factor-row ${tone(value)}" id="contribution-${esc(key)}" data-factor="${esc(key)}"
        tabindex="0" title="${esc(hint)}">
      <span>${esc(label(study, key))}</span>
      <span class="factor-track" aria-hidden="true"><i style="width:${width}%;left:${value < 0 ? 50 - width : 50}%"></i></span>
      <strong>${signed(value, ' ₽')}</strong></div>`;
  }).join('');
  return `<p class="note">Вклады в поправку ${esc(study.model)} для выбранного портфеля, ₽. Полное изменение NPV включает и другие составляющие.</p>
    <div class="factor-chart cash-chart" role="group" aria-label="Денежные вклады в поправку">${axis(maximum, 'Вклад, ₽')}${factors}</div>`;
}

export function swarmChart(study, busy) {
  const controls = study.controlShap;
  if (!controls) return `<p>В этой ревизии сохранена только средняя важность.</p>
    <button class="button small" data-action="study" ${busy ? 'disabled' : ''}>Пересчитать ML для SHAP</button>`;
  const importance = new Map(study.importance.map(row => [row.key, row.meanAbsShap]));
  const keys = [...study.primaryKeys].sort((a, b) => (importance.get(b) ?? -1) - (importance.get(a) ?? -1));
  const maximum = Math.max(0, ...keys.flatMap(key => controls.features[key]?.values.map(Math.abs) ?? []));
  const periods = controls.periods.flatMap((p, index) => Array(p.rows).fill('Контроль ' + (index + 1) + ' · ' + day(p.through)));
  const factors = keys.map(key => {
    const series = controls.features[key];
    const title = esc(label(study, key));
    if (!series) return `<div class="factor-row"><span>${title}</span><span class="note">Исключён при отборе</span><strong>—</strong></div>`;
    const low = Math.min(...series.inputs), high = Math.max(...series.inputs);
    const points = series.values.map((value, i) => {
      const input = series.inputs[i];
      const intensity = high === low ? 50 : 100 * (input - low) / (high - low);
      const x = maximum ? 50 + 50 * value / maximum : 50;
      const hint = `${periods[i]} · № ${i + 1}. ${label(study, key)} ${inputLabel(key, input)}. SHAP ${signed(value, unit)}`;
      return `<i class="swarm-point" tabindex="${i === 0 ? 0 : -1}" role="img" aria-label="${esc(hint)}"
        data-tooltip="${esc(hint)}" data-shap="${value}" data-input="${input}" style="left:${x}%;--high:${intensity}%"></i>`;
    }).join('');
    return `<div class="factor-row" data-factor="${esc(key)}"><span>${title}</span>
      <div class="factor-track swarm-track" role="group" aria-label="${title} · стрелки для просмотра точек">${points}</div>
      <strong>${exact(importance.get(key))}</strong></div>`;
  }).join('');
  return `<div class="swarm-key"><p class="note">${esc(study.model)} · ${n(study.controlRows)} наблюдений на контроле. Одна точка — один портфель за интервал.</p>
    <div>Значение признака <span>Низкое</span><i></i><span>Высокое</span></div></div>
    <div class="factor-chart swarm-chart" role="group" aria-label="Знаковые SHAP на контрольной выборке">
      ${axis(maximum, 'Среднее |SHAP|')}${factors}
    </div>
    <p class="swarm-caption">Влияние на оценку поправки, ₽ на 1 млн ₽ начальных остатков</p>
    <p class="note">Слева — отрицательное влияние, справа — положительное. Чем больше среднее |SHAP|, тем важнее фактор для модели. SHAP не доказывает причинность.</p>`;
}

// Stack neighbours vertically without jittering their signed SHAP coordinate.
export function layoutSwarm(track, width) {
  const dots = [...track.children].sort((a, b) => parseFloat(a.style.left) - parseFloat(b.style.left));
  const lanes = [];
  const step = width < 410 ? 6 : 8;
  for (const dot of dots) {
    const x = parseFloat(dot.style.left) * width / 100;
    let lane = 0;
    while (x - lanes[lane] < step) lane++;
    lanes[lane] = x;
    const offset = (lane % 2 ? 1 : -1) * Math.ceil(lane / 2);
    dot.style.setProperty('--lane', offset);
  }
  const pitch = Math.min(step, 112 / Math.max(1, lanes.length));
  track.style.setProperty('--diameter', Math.max(3, pitch - .5) + 'px');
  track.style.setProperty('--pitch', pitch + 'px');
  track.style.height = Math.max(36, (lanes.length + 1) * pitch + 4) + 'px';
}

export function pairChart(study) {
  const primary = new Set(study.primaryKeys);
  const pairs = study.interactions.filter(p => p.stable && primary.has(p.a) && primary.has(p.b))
    .sort((a, b) => b.strength - a.strength).slice(0, 3);
  if (!pairs.length) return '<p class="note">Устойчивые взаимодействия основных факторов на контроле не подтверждены.</p>';
  const maximum = pairs[0].strength || 1;
  return `<p class="note">${esc(study.tree)} · средняя сила связи, ₽ на 1 млн ₽. Парные эффекты уже учтены во вкладах.</p>
    <div class="pair-bars" role="group" aria-label="Ведущие пары основных факторов">${pairs.map(p =>
      `<div class="quality-row" tabindex="0" title="Рост MAE без пары ${signed(p.holdoutGain, unit)}">
        <span>${esc(label(study, p.a))} × ${esc(label(study, p.b))}</span>
        <span class="quality-track"><i style="width:${100 * p.strength / maximum}%"></i></span>
        <strong>${exact(p.strength)}</strong></div>`).join('')}</div>`;
}

export function qualityChart(study) {
  const models = new Map(study.scores.map(score => [score.key, score]));
  const candidates = [
    ['Ridge', models.get('linear')], ['Extra Trees', models.get('extra')],
    ['Медиана поправки', models.get('median')], ['Чистый остаток без ML', study.benchmarks?.principal],
  ].filter(([, model]) => model);
  if (!candidates.length) return '<p class="note">Контрольные метрики недоступны.</p>';
  const maximum = Math.max(...candidates.flatMap(([, model]) => model.tests.map(t => t.mae))) || 1;
  const periods = candidates[0][1].tests.map((test, i) => {
    const start = study.controlShap?.periods[i]?.before;
    const best = Math.min(...candidates.map(([, model]) => model.tests[i].mae));
    const winners = candidates.filter(([, model]) => model.tests[i].mae === best).map(([name]) => name);
    return `<div class="quality-period"><h4>Контроль ${i + 1} <span>${start ? day(start) + ' — ' : 'до '}${day(test.through)} · ${n(test.rows)} набл.</span></h4>
      ${candidates.map(([name, model]) => {
        const { mae } = model.tests[i];
        return `<div class="quality-row${mae === best ? ' is-best' : ''}" tabindex="0"
          title="${esc(name)} · MAE ${exact(mae, unit)}">
          <span>${esc(name)}</span><span class="quality-track"><i style="width:${100 * mae / maximum}%"></i></span>
          <strong>${exact(mae)}</strong></div>`;
      }).join('')}
      <p class="note">Лучшая точность · <b>${esc(winners.join(', '))}</b></p></div>`;
  });
  return `<p class="note">Средняя абсолютная ошибка (MAE), ₽ на 1 млн ₽ начальных остатков. Чем меньше, тем точнее.</p>
    <p class="study-sample">Обучение до ${day(study.trainedThrough)} · ${n(study.trainingRows)} наблюдений. Контроль · ${n(study.controlRows)}.</p>
    <div class="quality-periods">${periods.join('')}</div>`;
}
