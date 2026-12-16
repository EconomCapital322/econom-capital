const numberFormat = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });
const exactFormat = new Intl.NumberFormat('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const scaleFormat = new Intl.NumberFormat('ru-RU', { notation: 'compact', maximumFractionDigits: 1 });
const headlineFormat = new Intl.NumberFormat('ru-RU', { notation: 'compact', minimumFractionDigits: 2, maximumFractionDigits: 2 });
const preciseScale = new Intl.NumberFormat('ru-RU', { maximumSignificantDigits: 2 });
const smallFormat = new Intl.NumberFormat('ru-RU', { notation: 'scientific', maximumFractionDigits: 2 });
const axisFormat = new Intl.NumberFormat('ru-RU', { maximumSignificantDigits: 12, useGrouping: false });
const pointFormat = new Intl.NumberFormat('ru-RU', { maximumSignificantDigits: 5 });
const scaleUnits = [[1e12, 'трлн'], [1e9, 'млрд'], [1e6, 'млн'], [1e3, 'тыс.']];
const unsignedZero = (value) => value === 0 ? 0 : value;
let nextPlot = 0;

export function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
}
export const n = (value) => Number.isFinite(value) ? numberFormat.format(unsignedZero(value)) : '—';
export const exact = (value, unit = '') => Number.isFinite(value)
  ? (Math.abs(value) > 0 && Math.abs(value) < .005 ? smallFormat : exactFormat).format(unsignedZero(value)) + unit : '—';
export const short = (value, unit = '') => Number.isFinite(value)
  ? (Math.abs(value) > 0 && Math.abs(value) < .05 ? smallFormat : scaleFormat).format(unsignedZero(value)) + unit : '—';
export const signed = (value, unit = '') => (value > 0 ? '+' : '') + exact(value, unit);
export function signedDecimal(value, unit = '') {
  if (value == null || String(value).trim() === '') return '—';
  const approximate = Number(value);
  if (!Number.isFinite(approximate)) return '—';
  const formatter = approximate !== 0 && Math.abs(approximate) < .005 ? smallFormat : exactFormat;
  return (approximate > 0 ? '+' : '') + formatter.format(approximate === 0 ? 0 : value) + unit;
}
export const tone = (value) => value > 0 ? 'positive' : value < 0 ? 'negative' : '';
export const day = (iso) => /^\d{4}-\d{2}-\d{2}$/.test(iso ?? '') ? iso.split('-').reverse().join('.') : '';

export function gapAmount(value, unit, decimal = value) {
  const belowCent = ['₽', 'RUB'].includes(unit.trim()) && Math.abs(value) > 0 && Math.abs(value) < .01;
  return {
    label: belowCent ? '< 0,01' + unit : signed(value, unit),
    hint: belowCent ? 'Точное значение ' + String(decimal).replace('.', ',') + unit : '',
    belowCent,
  };
}

export function displayNumber(value, unit, format) {
  if (unit === ' ₽') unit = '\u00a0₽';
  if (format === 'signed') return signed(value, unit);
  if (format === 'headline' && Number.isFinite(value) && Math.abs(value) >= .005) {
    return (value > 0 ? '+' : '') + headlineFormat.format(unsignedZero(value)) + unit;
  }
  if (format === 'headline') return signed(value, unit);
  if (format === 'level') return Number.isFinite(value) && Math.abs(value) >= .005
    ? headlineFormat.format(unsignedZero(value)) + unit : exact(value, unit);
  if (format === 'change') return (value > 0 ? '+' : '') + short(value, unit);
  return short(value, unit);
}

export function numberMarkup(key, value, unit, format = 'compact') {
  const amount = Number.isFinite(value) ? value : '';
  const formatted = displayNumber(value, unit, format);
  const label = format === 'headline' || format === 'level' ? formatted.replace(/^-/, '−') : formatted;
  const parts = label.match(/^([+−-]?\d[\d.,\u00a0\u202f ]*?)(\s+[^\d.,\s].*)$/u);
  const text = parts ? esc(parts[1]) + '<span class="metric-unit">' + esc(parts[2]) + '</span>' : esc(label);
  return `<span class="motion-number" data-number-key="${esc(key)}" data-number-value="${amount}">${text}</span>`;
}
const wrap = (text, maxLength = 14) => {
  const str = String(text);
  if (str.length <= maxLength) return [str];
  const at = str.lastIndexOf(' ', maxLength);
  return at > 0 ? [str.slice(0, at), str.slice(at + 1, at + maxLength) + (str.length - at > maxLength ? '…' : '')]
    : [str.slice(0, maxLength - 1) + '…'];
};

function nice(value, floor = 0.01) {
  const magnitude = Math.pow(10, Math.floor(Math.log10(Math.max(floor, Math.abs(value)))));
  return ([1, 2, 2.5, 5, 10].find((t) => t * magnitude >= value) ?? 10) * magnitude;
}

// Axis precision follows the grid, including narrow windows around a large level.
function axisLabel(value, step) {
  if (Math.abs(value) < step * 1e-8) return '0';
  return axisFormat.format(value).replace(/^-/, '−');
}

export function waterfall({ start, end, bars, active, unit = '', changeUnit = unit, zeroScale = false, dates = [], metric = '' }) {
  if (![start, end, ...bars.map(item => item.value)].every(Number.isFinite)) {
    return '<p class="note">Для разложения нужны значения обеих дат и всех вкладов.</p>';
  }
  // Stretch the plot independently of the labels. SVG text stays in screen pixels.
  const w = 1030, h = 300, l = 76, r = 10, t = 30, b = 249;
  const xPct = x => 100 * x / w + '%';
  const yPct = y => 100 * y / h + '%';
  const values = [{ key: 'start', label: 'Начало', value: start, total: true }];
  let current = start;
  for (const bar of bars) {
    values.push({ ...bar, from: current, to: current + bar.value });
    current += bar.value;
  }
  values.push({ key: 'end', label: 'Конец', value: end, total: true });
  const extrema = [start, end, ...values.filter((v) => !v.total).flatMap((v) => [v.from, v.to])];
  const observedLow = Math.min(...extrema), observedHigh = Math.max(...extrema);
  const observedSpan = observedHigh - observedLow;
  const magnitude = Math.max(Math.abs(observedLow), Math.abs(observedHigh));
  const canZoom = (observedLow > 0 || observedHigh < 0) && observedSpan > 0 && observedSpan < 0.35 * magnitude;
  const zoom = canZoom && !zeroScale;
  // Only abbreviate when the common scale keeps adjacent ticks distinguishable.
  const scale = ['₽', 'RUB'].includes(unit.trim()) && changeUnit === unit
    ? scaleUnits.find(([d]) =>
      magnitude >= d && (!zoom || observedSpan >= .06 * d)) : null;
  const divisor = scale?.[0] ?? 1;
  const levelUnit = [scale?.[1], unit.trim()].filter(Boolean).join(' ');
  const units = changeUnit === unit ? levelUnit : `${levelUnit} · вклады, ${changeUnit.trim()}`;
  const axisUnit = [metric, units].filter(Boolean).join(', ');
  const low = zoom ? observedLow : Math.min(0, observedLow);
  const high = zoom ? observedHigh : Math.max(0, observedHigh);
  const span = high - low || Math.max(1, Math.abs(high) * 0.03);
  const step = nice(span / 5, 1e-12);
  const tickLabel = value => axisLabel(value / divisor, step / divisor);
  const min = low === 0 ? 0 : Math.floor((low - 0.07 * span) / step) * step;
  const max = high === 0 ? (min === 0 ? step : 0) : Math.ceil((high + 0.06 * span) / step) * step;
  const baseline = zoom ? (observedLow > 0 ? min : max) : 0;
  const y = (a) => b - ((a - min) / (max - min)) * (b - t);
  const band = (w - l - r) / values.length;
  const barWidth = Math.min(98, band * .64);
  const ticks = Array.from({ length: Math.round((max - min) / step) + 1 }, (_, i) => {
    const value = min + i * step;
    return `<line class="${Math.abs(value) < step / 10 ? 'zero' : 'grid'}" x1="${xPct(l)}" x2="${xPct(w - r)}" y1="${yPct(y(value))}" y2="${yPct(y(value))}"/>
      <text x="${xPct(l - 9)}" y="${yPct(y(value))}" dy="4" text-anchor="end">${esc(tickLabel(value))}</text>`;
  }).join('');
  const barState = (entry) => entry.total ? 'total' : entry.value === 0 || entry.gap ? 'residual' : entry.value > 0 ? 'up' : 'down';
  const figureText = entry => {
    if (entry.gap?.belowCent) return '< 0,01' + unit;
    const value = entry.value / divisor;
    if (!scale && zoom && entry.total) return axisLabel(value, step);
    if (!scale) return displayNumber(entry.value, '', entry.total ? 'level' : 'headline').replace(/^-/, '−');
    const small = value && Math.abs(value) < .005;
    const format = !small ? exactFormat : Math.abs(value) < .0001 ? smallFormat : preciseScale;
    return (!entry.total && value > 0 ? '+' : '') + format.format(unsignedZero(value)).replace(/^-/, '−');
  };
  const waterfallId = ++nextPlot;
  const barControl = (entry, id) => {
    const figure = entry.gap?.hint || (entry.total ? exact(entry.value, unit) : signed(entry.value, changeUnit));
    return `<g tabindex="0" role="button" aria-pressed="${active === entry.key}" data-key="${esc(entry.key)}" data-action="factor"
      data-tip-title="${esc(entry.label)}" data-tip-value="${esc(figure)}" aria-labelledby="${id}-label ${id}-value" aria-describedby="${id}-exact">
      <desc id="${id}-exact">${esc(entry.label)} · ${esc(figure)}</desc>`;
  };
  const drawings = values.map((entry, i) => {
    const id = `waterfall-${waterfallId}-wide-${i}`;
    const x = l + (i + 0.5) * band;
    const top = y(entry.total ? Math.max(entry.value, baseline) : Math.max(entry.from, entry.to));
    const bottom = y(entry.total ? Math.min(entry.value, baseline) : Math.min(entry.from, entry.to));
    const date = dates[entry.key === 'start' ? 0 : 1];
    const label = entry.total && date ? [entry.label, date]
      : wrap(entry.chartLabel ?? entry.label, Math.max(6, Math.min(18, Math.floor(band / 11.6))));
    const level = yPct(y(entry.total ? entry.value : entry.to));
    const tail = i < values.length - 1
      ? `<line class="connector" x1="${xPct(x + barWidth / 2)}" x2="${xPct(x + band - barWidth / 2)}" y1="${level}" y2="${level}"/>`
      : '';
    return `${tail}${barControl(entry, id)}
      <rect class="bar-hit" x="${xPct(x - band / 2 + 2)}" y="6%" width="${xPct(band - 4)}" height="93%" rx="4"/>
      <rect class="bar-${barState(entry)} waterfall-bar" data-morph-key="${esc(entry.key)}" x="${xPct(x - barWidth / 2)}" y="${yPct(top)}" width="${xPct(barWidth)}" height="${yPct(bottom - top)}" rx="3"/>
      ${bottom - top < 1 ? `<circle class="bar-${barState(entry)}" cx="${xPct(x)}" cy="${yPct(top)}" r="2" aria-hidden="true"/>` : ''}
      <text id="${id}-label" class="group-label" x="${xPct(x)}" y="${yPct(b)}" dy="20" text-anchor="middle">${esc(label[0])}${label[1] ? ` <tspan x="${xPct(x)}" dy="16">${esc(label[1])}</tspan>` : ''}</text>
      <text id="${id}-value" class="value" x="${xPct(x)}" y="${yPct(top)}" dy="-8" text-anchor="middle">${esc(figureText(entry))}</text></g>`;
  }).join('');
  const mobileWidth = 400, left = 145, right = 305, top = 38, rowHeight = 38;
  const plotEnd = top + values.length * rowHeight;
  const xAt = (value) => left + (value - min) / (max - min) * (right - left);
  const zero = xAt(baseline);
  const compactTicks = [[min, 'start'], [max, 'end']];
  if (zero - left > 56 && right - zero > 56) compactTicks.push([0, 'middle']);
  const compactAxis = compactTicks.map(([value, anchor]) =>
    `<text class="waterfall-axis-label" x="${xAt(value)}" y="${plotEnd + 2}" text-anchor="${anchor}">${esc(tickLabel(value))}</text>`).join('');
  const mobile = values.map((entry, index) => {
    const id = `waterfall-${waterfallId}-compact-${index}`;
    const y = top + index * rowHeight;
    const x1 = xAt(entry.total ? baseline : entry.from), x2 = xAt(entry.total ? entry.value : entry.to);
    const label = wrap(entry.chartLabel ?? entry.label, 15);
    return `${index === values.length - 1 ? '' : `<line class="connector" x1="${x2}" x2="${x2}" y1="${y + 6}" y2="${y + rowHeight - 6}"/>`}
      ${barControl(entry, id)}<rect class="bar-hit" x="1" y="${y - 16}" width="${mobileWidth - 2}" height="32" rx="4"/>
      <text id="${id}-label" class="group-label" x="5" y="${label[1] ? y - 3 : y + 4}">${esc(label[0])}${label[1] ? ` <tspan x="5" dy="12">${esc(label[1])}</tspan>` : ''}</text>
      <rect class="bar-${barState(entry)} waterfall-bar" data-morph-key="${esc(entry.key)}" x="${Math.min(x1, x2)}" y="${y - 6}" width="${Math.abs(x1 - x2)}" height="12" rx="3"/>
      ${Math.abs(x1 - x2) < 1 ? `<circle class="bar-${barState(entry)}" cx="${x2}" cy="${y}" r="2" aria-hidden="true"/>` : ''}
      <text id="${id}-value" class="value" x="${mobileWidth - 5}" y="${y + 4}" text-anchor="end">${esc(figureText(entry))}</text></g>`;
  }).join('');
  const aria = 'Водопад изменения показателя. Выберите вклад, чтобы открыть детали';
  const label = axisUnit ? `<text x="0" y="12" class="axis-unit">${esc(axisUnit)}</text>` : '';
  const caption = canZoom
    ? `<div class="waterfall-caption">
      <button type="button" class="text-button" data-action="waterfall-scale" title="${zoom ? 'Увеличенная шкала' : 'Шкала от нуля'}">${zoom ? 'Показать от нуля' : 'Увеличить масштаб'}</button></div>`
    : '';
  return `<div class="waterfall-frame${values.length > 7 ? ' many-bars' : ''}"><svg class="chart chart-waterfall" data-chart-shape="wide" role="group" aria-label="${aria}">${label}${ticks}${drawings}</svg>
    <svg class="chart chart-waterfall-compact" data-chart-shape="compact" role="group" aria-label="${aria}" viewBox="0 0 ${mobileWidth} ${plotEnd + 7}">
      ${label}<line class="zero" x1="${zero}" x2="${zero}" y1="10" y2="${plotEnd - 13}"/>
      ${compactAxis}${mobile}</svg></div>${caption}`;
}

export function bars(items, { unit = '', label = 'Вклады факторов', motionKey = '', magnitudeOnly = false } = {}) {
  const values = items.filter((item) => Number.isFinite(item.value));
  if (!values.length) return '<p class="note">Недостаточно наблюдений для графика.</p>';
  const maximum = Math.max(0, ...values.map((item) => item.value));
  const minimum = Math.min(0, ...values.map((item) => item.value));
  const span = maximum - minimum || 1;
  const x = (value) => 100 * (value - minimum) / span;
  const zero = minimum === maximum ? 50 : x(0);
  const rows = values.map((item) => {
    const start = x(Math.min(0, item.value));
    const width = 100 * Math.abs(item.value) / span;
    return `<div class="contribution-row ${magnitudeOnly ? 'magnitude' : tone(item.value)}"${motionKey ? ` data-plot-match="${esc(item.label)}"` : ''} title="${esc(item.label)} · ${esc(magnitudeOnly ? exact(item.value, unit) : signed(item.value, unit))}">
      <span class="contribution-name">${esc(item.chartLabel ?? item.label)}</span>
      <span class="contribution-track" aria-hidden="true"><i ${motionKey ? `data-morph-key="${esc(item.label)}"` : ''} style="--start:${start}%;--width:${width}%"></i></span>
      <strong class="contribution-value">${esc((!magnitudeOnly && item.value > 0 ? '+' : '') + short(item.value, unit))}</strong>
    </div>`;
  }).join('');
  return `<div class="contribution-chart bar-chart"${motionKey ? ` data-chart-scope="${esc(motionKey)}"` : ''} role="group" aria-label="${esc(label)}" style="--zero:${zero}%">${rows}</div>`;
}

export function divergingBars(items, { active, unit = '' } = {}) {
  const rows = items.filter((item) => Number.isFinite(item.value)).sort((a, b) => Math.abs(b.value) - Math.abs(a.value));
  if (!rows.length) return '<p class="note">За этот период вклады не рассчитаны.</p>';
  const limit = Math.max(...rows.map((item) => Math.abs(item.value)));
  const max = limit ? nice(limit, 1e-12) : 1;
  const tick = short(max, unit);
  return `<div class="contribution-chart" role="group" aria-label="Вклады факторов относительно нуля">
    <div class="contribution-axis" aria-hidden="true"><span>Компонент</span><span><b>${limit ? '−' + esc(tick) : ''}</b><b>0</b><b>${limit ? '+' + esc(tick) : ''}</b></span><span>Вклад</span></div>
    ${rows.map((item) => {
      const amount = item.gap?.label ?? signed(item.value, unit);
      const start = item.value < 0 ? 50 - 50 * Math.abs(item.value) / max : 50;
      const width = 50 * Math.abs(item.value) / max;
      const color = item.gap || !item.value ? 'neutral' : tone(item.value);
      return `<button type="button" class="contribution-row ${color}" data-action="factor" data-key="${esc(item.key)}"
        aria-pressed="${active === item.key}" data-tip-title="${esc(item.label)}" data-tip-value="${esc(item.gap?.hint || amount)}">
        <span class="contribution-name">${esc(item.chartLabel ?? item.label)}</span>
        <span class="contribution-track" aria-hidden="true"><i data-morph-key="${esc(item.key)}" style="--start:${start}%;--width:${width}%"></i></span>
        <strong class="contribution-value">${esc(amount)}</strong>
      </button>`;
    }).join('')}
  </div>`;
}

const chartIcon = (id) => `<svg class="icon" aria-hidden="true"><use href="#icon-${id}"/></svg>`;
export const expandChart = (target = '') => `<button type="button" class="icon-button chart-expand" data-chart-command="expand"
  ${target ? `data-chart-target="${target}"` : ''} aria-label="Развернуть график" title="Развернуть график">${chartIcon('expand')}</button>`;

export function lineChart(series, { unit = '', title = '', axes = [], connect = true, xLabel = '', yLabel = '', tall = false,
  domain = [], motionKey = '', inspect = false, period = false, plotWidth = 736, plotHeight = null } = {}) {
  const valid = (point) => Number.isFinite(point?.value) && Number.isFinite(point.x);
  const points = series.flatMap((entry) => entry.points).filter(valid);
  if (points.length < 2) return '<p class="note">Недостаточно точек для графика.</p>';
  const w = plotWidth, l = 92, r = 21, t = 23, b = plotHeight ? plotHeight - 34 : tall ? 251 : 190, h = b + 34;
  const clipId = 'chart-clip-' + ++nextPlot;
  const dates = period ? [...new Map(points.filter((p) => day(p.date)).map((p) => [p.date, p])).values()] : [];
  const rangeId = clipId + '-range';
  const xMin = Math.min(...points.map((p) => p.x)), xMax = Math.max(...points.map((p) => p.x));
  const yMin = Math.min(...domain, ...points.map((p) => p.value)), yMax = Math.max(...domain, ...points.map((p) => p.value));
  const span = yMax - yMin || Math.max(1, Math.abs(yMax) * 0.08);
  const step = nice(span / 4, 1e-12);
  const magnitude = Math.max(Math.abs(yMin), Math.abs(yMax));
  const scale = yLabel && ['₽', 'RUB'].includes(unit.trim()) && yLabel.endsWith(unit.trim())
    ? scaleUnits.find(([divisor]) => magnitude >= divisor) : null;
  const divisor = scale?.[0] ?? 1;
  const caption = scale ? yLabel.slice(0, -unit.trim().length) + scale[1] + ' ' + unit.trim() : yLabel;
  const padded = Math.floor((yMin - 0.08 * span) / step) * step;
  const low = yMin >= 0 ? Math.max(0, padded) : padded;
  const high = Math.ceil((yMax + 0.08 * span) / step) * step;
  const x = (value) => l + (value - xMin) / (xMax - xMin || 1) * (w - l - r);
  const y = (value) => b - (value - low) / (high - low) * (b - t);
  const grid = Array.from({ length: Math.round((high - low) / step) + 1 }, (_, i) => {
    const value = low + step * i;
    const label = axisLabel(value / divisor, step / divisor) + (yLabel ? '' : unit);
    return `<line class="${Math.abs(value) < step / 10 ? 'zero' : 'grid'}" x1="${l}" x2="${w - r}" y1="${y(value)}" y2="${y(value)}"/>
      <text class="line-y-tick" x="${l - 8}" y="${y(value) + 4}" text-anchor="end">${esc(label)}</text>`;
  }).join('');
  const explicitAxis = axes.filter((point) => Number.isFinite(point.x));
  const axis = (explicitAxis.length ? explicitAxis : [...new Map(points.map((point) => [point.x, point])).values()]).sort((a, b) => a.x - b.x);
  const marks = [axis[0]];
  const end = axis.at(-1);
  for (const point of axis.slice(1, -1)) {
    if (x(point.x) - x(marks.at(-1).x) >= 77 && x(end.x) - x(point.x) >= 77) marks.push(point);
  }
  if (end !== axis[0]) marks.push(end);
  const ticks = (inspect ? axis : marks).map((p) => {
    const name = String(p.label ?? pointFormat.format(unsignedZero(p.x)));
    const text = name.length > 13 ? name.slice(0, 12) + '…' : name;
    return `<text x="${x(p.x)}" y="${b + 21}" text-anchor="${p === axis[0] ? 'start' : p === end ? 'end' : 'middle'}"
      ${inspect ? `data-axis-x="${x(p.x)}"${marks.includes(p) ? '' : ' visibility="hidden"'}` : ''}><title>${esc(name)}</title>${esc(text)}</text>`;
  }).join('');
  const traces = series.map((entry) => {
    const runs = [[]];
    const pointRadius = plotHeight && entry.points.length > w / 6 ? 0.6 : connect ? (entry.points.length > 12 ? 2.5 : 3.4) : 3.6;
    for (const point of entry.points) {
      if (valid(point)) runs.at(-1).push(`${x(point.x)},${y(point.value)}`);
      else if (runs.at(-1).length) runs.push([]);
    }
    const area = entry.area && connect ? runs.filter((run) => run.length > 1).map((run) =>
      `<polygon class="line-area" fill="${entry.color}" points="${run[0].split(',')[0]},${b} ${run.join(' ')} ${run.at(-1).split(',')[0]},${b}"/>`).join('') : '';
    return `<g stroke="${entry.color}" data-series="${esc(entry.name)}"${entry.morph ? ' data-morph-line' : ''}>
      ${area}
      ${connect ? runs.filter((run) => run.length > 1).map((run) => `<polyline fill="none" stroke-width="${entry.dash ? 2 : 2.6}" stroke-linejoin="round" stroke-dasharray="${entry.dash ?? 'none'}" points="${run.join(' ')}"/>`).join('') : ''}
      ${entry.points.filter(valid).map((p) => `<circle cx="${x(p.x)}" cy="${y(p.value)}" r="${p.selected ? 5 : pointRadius}" fill="${p.selected || !connect ? entry.color : 'var(--surface)'}" stroke-width="${connect ? 1.5 : 0}"
        data-point="${p.x}" data-label="${esc(p.date ? day(p.date) : p.label ?? axisFormat.format(unsignedZero(p.x)))}"${p.date ? ` data-date="${esc(p.date)}"` : ''} data-value="${esc(exact(p.value, unit) + (p.support ? ' · ' + n(p.support) + ' строк' : ''))}"/>`).join('')}</g>`;
  }).join('');
  const svg = `<svg class="chart line-chart" role="img" aria-label="${esc(title)}" data-crosshair${motionKey ? ` data-chart-scope="${esc(motionKey)}"` : ''} viewBox="0 0 ${w} ${h}">
    ${grid}<g class="line-x-axis">${ticks}</g>${inspect ? `<defs><clipPath id="${clipId}"><rect x="${l - 6}" y="${t - 6}" width="${w - l - r + 12}" height="${b - t + 12}"/></clipPath></defs>
      <g clip-path="url(#${clipId})"><rect data-plot-hit x="${l}" y="${t}" width="${w - l - r}" height="${b - t}" fill="transparent"/>
      ${dates.length > 1 ? `<g data-period-mark visibility="hidden" aria-hidden="true" pointer-events="none">
        <rect y="${t}" width="0" height="${b - t}"/><path/>
      </g>` : ''}
      <g data-plot data-left="${l}" data-right="${w - r}">${traces}</g></g>` : traces}
    <g class="chart-cursor" aria-hidden="true"><line x1="0" x2="0" y1="${t}" y2="${b}"/></g></svg>`;
  const rangeOptions = (selected) => dates.map((p) => `<option value="${p.date}"${p.date === selected ? ' selected' : ''}>${day(p.date)}</option>`).join('');
  const tools = inspect ? `<div class="chart-tools" role="group" aria-label="Инструменты графика">
    ${dates.length > 1 ? `<button type="button" class="button small" data-chart-command="period" aria-expanded="false" aria-controls="${rangeId}">Период</button>` : ''}
    <button type="button" class="icon-button" data-chart-command="out" aria-label="Уменьшить масштаб" title="Уменьшить масштаб" disabled><span aria-hidden="true">−</span></button>
    <button type="button" class="icon-button" data-chart-command="in" aria-label="Увеличить масштаб" title="Увеличить масштаб"><span aria-hidden="true">+</span></button>
    <button type="button" class="button small chart-reset" data-chart-command="reset" disabled>Сбросить</button>
    ${expandChart()}</div>` : '';
  const range = dates.length > 1 ? `<div class="chart-range" id="${rangeId}" hidden>
      <p class="note chart-range-help" id="${rangeId}-help">Проведите по графику или выберите две точки. С клавиатуры используйте стрелки и Enter.</p>
      <label class="field">Начало<select data-chart-before>${rangeOptions(dates.find((p) => p.selected)?.date ?? dates[0].date)}</select></label>
      <label class="field">Конец<select data-chart-after>${rangeOptions(dates.findLast((p) => p.selected)?.date ?? dates.at(-1).date)}</select></label>
      <button type="button" class="button small" data-chart-command="apply-period">К параметрам расчёта</button>
      <p class="note" data-chart-range-note role="status" hidden></p></div>` : '';
  return `<figure class="line-figure"${inspect ? ' data-chart-figure' : ''}><div class="line-heading">
    ${caption ? `<p class="line-caption">${esc(caption)}</p>` : '<span></span>'}${tools}</div>${range}
    <div class="chart-scroll" role="region" tabindex="0" aria-label="${esc(title)}. Стрелки влево и вправо показывают значения${inspect ? ', Enter выбирает точку' : ''}">${svg}<span class="sr-only" data-chart-announcement aria-live="polite"></span></div>${xLabel ? `<p class="axis-caption">${esc(xLabel)}</p>` : ''}</figure>`;
}
