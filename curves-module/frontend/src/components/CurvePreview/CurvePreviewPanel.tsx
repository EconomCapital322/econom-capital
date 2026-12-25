import type { CSSProperties, KeyboardEvent as ReactKeyboardEvent, PointerEvent as ReactPointerEvent, ReactElement } from 'react'
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import type { CurveCalculation, CurvePreview, StressScenarioCode } from '../../utils/curveTypes'
import { formatRate, formatParameter } from '../../utils/parameters'
import { canExportCurveCalculation, downloadCurveCsv } from '../../utils/curveCsv'
import { downloadCurveXlsx } from '../../utils/curveXlsx'
import { Button } from '../ui/Button'
import { CurveLoader } from '../CurveLoader/CurveLoader'

const tenor = new Intl.NumberFormat('ru-RU', { style: 'unit', unit: 'year', unitDisplay: 'long', maximumFractionDigits: 4 })
const years = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 4 })
const rateTicks = new Intl.NumberFormat('ru-RU', { maximumSignificantDigits: 10 })
const reportDay = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' })
const VIEW_HEIGHT_KEY = 'curve-view-height'
const clampViewHeight = (value: number) => Math.round(Math.min(900, Math.max(220, value)))
const legendOrder = ['base', 'parallel-up', 'parallel-down', 'short-up', 'short-down', 'steepener', 'flattener']
const exportIcon = new URL('../../assets/images/export.svg', import.meta.url).href
const chevronIcon = new URL('../../assets/images/curves-chevron.svg', import.meta.url).href

const SCENARIO_DETAILS: Partial<Record<StressScenarioCode, string>> = {
  steepener: 'короткие вниз, длинные вверх',
  flattener: 'короткие вверх, длинные вниз',
}

const SCENARIO_NAMES: Record<StressScenarioCode, string> = {
  'parallel-up': 'Общий рост ставок',
  'parallel-down': 'Общее снижение ставок',
  steepener: 'Увеличение наклона кривой', flattener: 'Уменьшение наклона кривой',
  'short-up': 'Рост краткосрочных ставок', 'short-down': 'Снижение краткосрочных ставок',
}
const DISPLAY_ORDER: StressScenarioCode[] = ['parallel-down', 'parallel-up', 'steepener', 'flattener', 'short-up', 'short-down']

const SCENARIO_STYLES: Record<StressScenarioCode, { color: string; dash?: string }> = {
  'parallel-up': { color: 'var(--chart-parallel-up)' },
  'parallel-down': { color: 'var(--chart-parallel-down)', dash: '7 4' },
  steepener: { color: 'var(--chart-steepener)' },
  flattener: { color: 'var(--chart-flattener)', dash: '7 4' },
  'short-up': { color: 'var(--chart-short-up)' },
  'short-down': { color: 'var(--chart-short-down)', dash: '9 3 2 3' },
}

function motionAllowed() {
  return document.documentElement.dataset.motion !== 'reduced'
    && !matchMedia('(prefers-reduced-motion: reduce)').matches && !document.hidden
}

function CurveTrace({ code, points, color, dash, muted }: {
  code: string; points: string; color: string; dash?: string; muted: boolean
}) {
  const trace = useRef<SVGPolylineElement | null>(null)
  const geometry = useRef<number[][] | null>(null)
  useLayoutEffect(() => {
    const line = trace.current
    if (!line) return
    const before = geometry.current
    const next = points.split(' ').map(point => point.split(',').map(Number))
    geometry.current = next
    if (!motionAllowed()) return
    if (!before) {
      if (code === 'base') return
      const animation = line.animate([
        { clipPath: 'inset(0 100% 0 0)', opacity: .6 },
        { clipPath: 'inset(0)', opacity: 1 },
      ], { duration: 235, easing: 'cubic-bezier(.22, 1, .36, 1)' })
      return () => animation.cancel()
    }
    if (before.length !== next.length || before.some(([x], index) => x !== next[index][0])
        || before.every(([, y], index) => y === next[index][1])) return
    const from = before
    const start = performance.now()
    const duration = Number.parseFloat(getComputedStyle(line).getPropertyValue('--motion-chart')) || 300
    let frame = 0
    function draw(now: number) {
      const elapsed = Math.min(1, Math.max(0, (now - start) / duration))
      const progress = motionAllowed() ? 1 - (1 - elapsed) ** 3 : 1
      const visual = next.map(([x, y], index) => [x, from[index][1] + (y - from[index][1]) * progress])
      trace.current?.setAttribute('points', progress === 1 ? points : visual.map(point => point.join(',')).join(' '))
      geometry.current = visual
      if (progress < 1) frame = requestAnimationFrame(draw)
    }
    draw(start)
    return () => cancelAnimationFrame(frame)
  }, [code, points])
  return <polyline ref={trace} data-scenario={code} className={muted ? 'is-muted' : undefined}
    points={points} fill="none" stroke={color} strokeWidth={code === 'base' ? 3 : 2.2}
    strokeDasharray={dash} strokeLinejoin="round" strokeLinecap="round" />
}

export interface CurvePreviewPanelProps {
  preview: CurvePreview | null
  calculation: CurveCalculation | null
  error?: string
  message?: string
  pending?: boolean
  pendingTitle?: string
  graphRevision?: number
  rawPreview?: CurvePreview | null
  compact?: boolean
  runId?: string
  sourceScenario?: string
  onExplain?: (scenario: string) => void
  onContext?: (scenario: string | null) => void
}

export function CurvePreviewPanel({ preview, calculation, error, message, pending = false, pendingTitle = 'Рассчитываем кривые', graphRevision = 0, rawPreview = null,
  compact = false, runId, sourceScenario, onContext }: CurvePreviewPanelProps): ReactElement {
  const [viewState, setViewState] = useState<{ view: 'graph' | 'table'; revision: number }>({ view: 'graph', revision: graphRevision })
  const view = viewState.revision === graphRevision ? viewState.view : 'graph'
  const setView = (view: 'graph' | 'table') => setViewState({ view, revision: graphRevision })
  const [sourceScope, setSourceScope] = useState<string | null>(null)
  const scope = `${preview?.reportDate}:${graphRevision}`
  const sourceOnly = !!rawPreview && rawPreview === preview && !calculation
  const showSource = !!rawPreview && rawPreview.reportDate === preview?.reportDate && (sourceOnly || sourceScope === scope)
  const [curveSelection, setCurveSelection] = useState<{ source?: string; curves: string[] }>()
  const citedCurve = sourceScenario?.replace(/^short_rate_/, 'short-').replaceAll('_', '-')
  const selectedCurves = curveSelection?.source === sourceScenario && curveSelection
    ? curveSelection.curves : citedCurve && citedCurve !== 'base' ? ['base', citedCurve] : ['base']
  const setSelectedCurves = (update: (curves: string[]) => string[]) =>
    setCurveSelection(current => ({
      source: sourceScenario,
      curves: update(current?.source === sourceScenario && current ? current.curves : selectedCurves),
    }))
  const [hoveredPoint, setHoveredPoint] = useState<number | null>(null)
  const [focusedPoint, setFocusedPoint] = useState<number | null>(null)
  const [pin, setPin] = useState<{ scope: string; label: string } | null>(null)
  const [range, setRange] = useState<{ scope: string; start: number; count: number }>()
  const [legendExpanded, setLegendExpanded] = useState(true)
  const [highlightedCurve, setHighlightedCurve] = useState<string | null>(null)
  const tableRef = useRef<HTMLDivElement | null>(null)
  const plotRef = useRef<HTMLDivElement | null>(null)
  const [plotSize, setPlotSize] = useState({ width: 1319, height: 263 })
  const panelId = useId()
  const [viewHeight, setViewHeight] = useState<number | null>(() => {
    try { const stored = Number(window.localStorage.getItem(VIEW_HEIGHT_KEY)); return stored > 0 ? stored : null } catch { return null }
  })
  useEffect(() => {
    try { if (viewHeight) window.localStorage.setItem(VIEW_HEIGHT_KEY, String(viewHeight)); else window.localStorage.removeItem(VIEW_HEIGHT_KEY) } catch { /* Keep the size for this page only. */ }
  }, [viewHeight])
  function resizeTarget() { return view === 'graph' ? plotRef.current : tableRef.current }
  function startResize(event: ReactPointerEvent<HTMLDivElement>) {
    const target = resizeTarget()
    if (!target) return
    event.preventDefault()
    const startY = event.clientY
    const startHeight = target.getBoundingClientRect().height
    const move = (next: PointerEvent) => setViewHeight(clampViewHeight(startHeight + next.clientY - startY))
    const stop = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', stop); window.removeEventListener('pointercancel', stop) }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', stop)
    window.addEventListener('pointercancel', stop)
  }
  function resizeWithKeys(event: ReactKeyboardEvent<HTMLDivElement>) {
    const current = viewHeight ?? resizeTarget()?.getBoundingClientRect().height ?? 320
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      setViewHeight(clampViewHeight(current + (event.key === 'ArrowDown' ? 32 : -32)))
    }
    if (event.key === 'Home' || event.key === 'Escape') { event.preventDefault(); setViewHeight(null) }
  }
  useEffect(() => {
    const plot = plotRef.current?.querySelector('svg')
    if (!plot) return
    const observer = new ResizeObserver(([entry]) => {
      const width = Math.max(compact ? 250 : 1000, Math.round(entry.contentRect.width))
      const height = Math.max(180, Math.round(entry.contentRect.height))
      setPlotSize(current => current.width === width && current.height === height ? current : { width, height })
    })
    observer.observe(plot)
    return () => observer.disconnect()
  }, [view, preview, error, message, showSource, selectedCurves.length, compact])
  const tooltipId = `${panelId}-tooltip`
  const result = calculation?.reportDate === preview?.reportDate ? calculation : null
  const activeScenario = selectedCurves.findLast(code => code !== 'base' && result?.stressCurves.some(curve => curve.code === code)) ?? 'base'
  const scenarioCode = activeScenario.startsWith('short-') ? activeScenario.replace('short-', 'short_rate_') : activeScenario.replace('-', '_')
  const pinScope = `${scope}:${runId ?? ''}:${showSource}`
  const pinnedLabel = pin?.scope === pinScope ? pin.label : undefined

  useEffect(() => {
    const table = tableRef.current
    const row = table?.querySelector<HTMLTableRowElement>('[data-curve-pinned]')
    if (table && row) table.scrollTop = row.offsetTop - (row.parentElement?.offsetTop ?? 0)
  }, [view, pinnedLabel])

  useEffect(() => {
    onContext?.(result && !showSource && !error && !message && (view === 'table' || selectedCurves.length)
      ? scenarioCode : null)
  }, [onContext, result, scenarioCode, error, message, showSource, view, selectedCurves.length])

  function showCurves(codes: string[]) {
    setSelectedCurves(() => codes)
    setHoveredPoint(null)
    setFocusedPoint(null)
  }

  function toggleScenario(code: string) {
    setSelectedCurves(current => current.includes(code)
      ? current.filter(value => value !== code)
      : [...current, code])
    setHoveredPoint(null)
    setFocusedPoint(null)
  }

  if (error) return (
    <section className="results-panel results-panel--error" role="alert" aria-label="Ошибка расчёта">
      <p>{error}</p>
    </section>
  )

  if (message) return (
    <section className={`results-panel results-panel--empty${pending ? ' results-panel--pending' : ''}`} role={pending ? undefined : 'status'}>
      {pending ? <CurveLoader title={pendingTitle} note={message} /> : <p>{message}</p>}
    </section>
  )

  if (!preview) return (
    <section className="results-panel results-panel--empty" aria-live="polite">
      <div className="empty-state">
        <h2>Нет исходных данных</h2>
        <p>За выбранную дату ставки не загружены.<br />Выберите другую дату или повторите позже.</p>
      </div>
    </section>
  )

  const exportAvailable = canExportCurveCalculation(result)
  const basePoints = showSource ? rawPreview.points : result?.baseCurve ?? preview.points
  const curves = [
    { code: 'base', name: showSource ? rawPreview.source : 'Базовая кривая', points: basePoints, color: 'var(--chart-base)', dash: undefined as string | undefined },
    ...([...((showSource ? [] : result?.stressCurves) ?? [])].sort((a, b) => DISPLAY_ORDER.indexOf(a.code) - DISPLAY_ORDER.indexOf(b.code)).map(curve => ({
      code: curve.code,
      name: SCENARIO_NAMES[curve.code],
      points: curve.points,
      ...SCENARIO_STYLES[curve.code],
    }))),
  ]
  const visibleCurves = showSource ? curves : curves.filter(curve => selectedCurves.includes(curve.code))
  const legendCurves = [...curves].sort((a, b) => legendOrder.indexOf(a.code) - legendOrder.indexOf(b.code))
  const emphasizedCurve = visibleCurves.find(curve => curve.code === highlightedCurve)
  const pinned = pinnedLabel ? basePoints.findIndex(point => point.label === pinnedLabel) : -1
  // Zoom only changes the tenor window. Keep rates, the table and exports on the full grid.
  const total = basePoints.length
  const windowSize = range?.scope === pinScope ? Math.min(total, range.count) : total
  const first = range?.scope === pinScope ? Math.min(total - windowSize, range.start) : 0
  const last = first + windowSize - 1
  const inWindow = (i: number) => i >= first && i <= last
  const activePoint = inWindow(pinned) ? pinned : hoveredPoint ?? focusedPoint
  const changeRange = (count: number, start = Math.round((inWindow(pinned) ? pinned : (first + last) / 2) - (count - 1) / 2)) => {
    setRange({ scope: pinScope, start: Math.max(0, Math.min(total - count, start)), count })
    setHoveredPoint(null)
    setFocusedPoint(null)
  }
  const selectedPoint = activePoint !== null ? basePoints[activePoint] : null
  const dateLabel = reportDay.format(new Date(preview.reportDate)).replace(/\s*г\.$/, '')
  const heading = showSource ? 'Исходные ставки' : result ? 'Базовая и стрессовые кривые' : 'Базовая кривая'
  const W = plotSize.width, H = plotSize.height, right = 25, top = 9, bottom = 42
  const rates = curves.flatMap(curve => curve.points.map(point => point.rate))
  const lowest = Math.min(...rates), highest = Math.max(...rates)
  const magnitude = Math.max(1, Math.abs(lowest), Math.abs(highest))
  const roughStep = magnitude * Math.max((highest / magnitude - lowest / magnitude) / 7, Number.EPSILON)
  const power = 10 ** Math.floor(Math.log10(roughStep))
  const step = ([1, 2, 5, 10].find(value => value * power >= roughStep) ?? 10) * power
  const roundedMin = Math.floor(lowest / step) * step
  const roundedMax = Math.ceil(highest / step) * step
  const min = Number.isFinite(roundedMin) ? roundedMin : lowest
  const max = Number.isFinite(roundedMax) ? roundedMax : highest
  // Normalization keeps finite but very large user parameters from overflowing
  // the chart span. Tick count is bounded independently of the rate range.
  const scale = Math.max(1, Math.abs(min), Math.abs(max))
  const normalizedSpan = max / scale - min / scale
  const y = (rate: number) => normalizedSpan === 0
    ? (H - bottom + top) / 2
    : top + (max / scale - rate / scale) * (H - top - bottom) / normalizedSpan
  const tickCount = Math.max(2, Math.min(9, Math.round((max / magnitude - min / magnitude) / (step / magnitude)) + 1))
  const ticks = min === max ? [min] : Array.from({ length: tickCount }, (_, i) => {
    const tick = min * (1 - i / (tickCount - 1)) + max * (i / (tickCount - 1))
    return Math.abs(tick) < step * 1e-8 ? 0 : tick
  })
  const tickLabels = ticks.map(tick => Math.abs(tick) >= 1e6 ? tick.toExponential(2).replace('.', ',') : rateTicks.format(tick))
  const left = Math.max(31, 12 + Math.max(...tickLabels.map(label => label.length)) * 8)
  const spacing = (W - left - right) / Math.max(1, windowSize - 1)
  const x = (i: number) => left + (i - first) * spacing
  const tickStride = compact ? Math.max(1, Math.ceil(windowSize * 37 / (W - left - right))) : 1

  function togglePin(i: number) {
    setPin(pinned === i ? null : { scope: pinScope, label: basePoints[i].label })
    setFocusedPoint(i)
  }

  return (
    <section className={`results-panel results-panel--${view}${viewHeight ? ' results-panel--sized' : ''}`} aria-label={heading} style={viewHeight ? { '--curve-view-height': `${viewHeight}px` } as CSSProperties : undefined}>
      <div className="results-panel__header">
        <div>
          <h2>{compact ? heading : 'Результаты'}</h2>
          {!compact && <p>{dateLabel} · {basePoints.length} {showSource ? 'исходных сроков MOEX' : 'расчётных срока'}{result && !showSource ? ' · 7 кривых' : ''}</p>}
          {!sourceOnly && rawPreview?.reportDate === preview.reportDate && <button className="source-curve-toggle" type="button" aria-pressed={showSource} onClick={() => {
            setSourceScope(showSource ? null : scope)
            setHoveredPoint(null)
            setFocusedPoint(null)
          }}>{showSource ? 'К расчётным кривым' : 'Показать исходную MOEX'}</button>}

        </div>
        <div className="nav nav-tabs results-view-tabs" data-view={view} role="tablist" aria-label="Вид результатов">
          {(['graph', 'table'] as const).map(type => (
            <button key={type} id={`${panelId}-${type}`} className={`nav-link ${view === type ? 'active' : ''}`} type="button" role="tab" tabIndex={view === type ? 0 : -1} aria-selected={view === type} aria-controls={panelId} onClick={() => setView(type)} onKeyDown={event => {
              if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
              event.preventDefault()
              const nextView = event.key === 'Home' ? 'graph' : event.key === 'End' ? 'table' : type === 'graph' ? 'table' : 'graph'
              setView(nextView)
              event.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`[id="${panelId}-${nextView}"]`)?.focus()
            }}>
              {type === 'graph' ? 'График' : 'Таблица'}
            </button>
          ))}
        </div>
        <div className="result-export">
          <Button variant="outline" disabled={!exportAvailable} onClick={() => { if (canExportCurveCalculation(result)) downloadCurveXlsx(result) }} title="Книга Excel: ставки, дисконт-факторы и параметры расчёта">
            <img src={exportIcon} alt="" width="18" height="20" />Скачать Excel
          </Button>
          <Button variant="outline" disabled={!exportAvailable} onClick={() => { if (canExportCurveCalculation(result)) downloadCurveCsv(result) }} aria-describedby={`${panelId}-export-note`} title="CSV — формат прототипа. Окончательный формат ещё согласуется.">
            <img src={exportIcon} alt="" width="18" height="20" />Скачать CSV
          </Button>
        </div>
      </div>
      <div id={panelId} role="tabpanel" aria-labelledby={`${panelId}-${view}`} tabIndex={0}>
        {view === 'graph' ? (
          <div className="curve-chart" tabIndex={0} role="region" aria-label="График кривых с горизонтальной прокруткой">
            <div className="curve-scale">
              <p>Доходность, % годовых</p>
              {total > 4 && visibleCurves.length > 0 && <div role="group" aria-label="Масштаб по срокам">
                {windowSize < total && <input type="range" min={0} max={total - windowSize} value={first}
                  aria-label="Начало диапазона сроков" aria-valuetext={`${basePoints[first].label} – ${basePoints[last].label}`}
                  onChange={event => changeRange(windowSize, Number(event.currentTarget.value))} />}
                <button type="button" aria-label="Уменьшить масштаб кривых" disabled={windowSize === total}
                  onClick={() => changeRange(Math.min(total, windowSize * 2))}>−</button>
                <button type="button" aria-label="Увеличить масштаб кривых" disabled={windowSize <= 4}
                  onClick={() => changeRange(Math.max(4, Math.ceil(windowSize / 2)))}>+</button>
                <button type="button" disabled={windowSize === total} onClick={() => changeRange(total)}>Сбросить</button>
              </div>}
            </div>
            {visibleCurves.length === 0 ? <div className="curve-chart__empty" role="status">Выберите кривую для отображения</div> : <div className="curve-chart__plot" ref={plotRef}>
            <svg viewBox={`0 0 ${W} ${H}`} role="group" aria-label={`${heading} на ${dateLabel}. Выберите срок клавишей Tab, затем используйте стрелки.`}>
              <title>{result ? 'Базовая кривая и шесть сценариев IRRBB' : 'Доходность по расчётным срокам'}</title>
              {ticks.map((tick, i) => <g key={i}><path d={`M${left} ${y(tick)}H${W - right}`} stroke="var(--chart-grid)" /><text x={left - 12} y={y(tick) + 4} textAnchor="end">{tickLabels[i]}</text></g>)}
              {basePoints.map((point, i) => inWindow(i) && (i === last || ((i - first) % tickStride === 0 && i <= last - tickStride)) &&
                <text key={point.label} x={x(i)} y={H - 15} textAnchor="middle">{point.label}</text>)}
              {visibleCurves.map(curve => (
                <CurveTrace key={curve.code} code={curve.code} color={curve.color} dash={curve.dash}
                  muted={Boolean(emphasizedCurve && emphasizedCurve !== curve)}
                  points={curve.points.slice(first, last + 1).map((point, i) => `${x(i + first)},${y(point.rate)}`).join(' ')} />
              ))}
              {selectedPoint && activePoint !== null && inWindow(activePoint) && <g className="curve-crosshair" aria-hidden="true" pointerEvents="none">
                <path d={`M${x(activePoint)} ${top}V${H - bottom}`} stroke="var(--page-muted)" strokeDasharray="3 4" />
                {visibleCurves.map(curve => <circle key={curve.code} cx={x(activePoint)} cy={y(curve.points[activePoint].rate)} r="3.5" fill={curve.color} stroke="var(--color-white)" />)}
              </g>}
              {basePoints.map((point, i) => inWindow(i) && (
                <rect key={point.label} className="curve-chart__hit" x={x(i) - spacing / 2} y={top} width={spacing} height={H - top - bottom} fill="transparent" role="button" tabIndex={i === (focusedPoint ?? first) ? 0 : -1}
                  aria-label={`${point.label}, тенор ${tenor.format(point.tenorYears)}. ${visibleCurves.map(curve => `${curve.name}: ${formatRate(curve.points[i].rate)}%`).join('; ')}`}
                  aria-describedby={activePoint === i ? tooltipId : undefined} aria-pressed={pinned === i}
                  onClick={() => togglePin(i)}
                  onMouseEnter={() => { setFocusedPoint(null); setHoveredPoint(i) }} onMouseLeave={() => setHoveredPoint(null)}
                  onFocus={() => { setHoveredPoint(null); setFocusedPoint(i) }} onBlur={() => setFocusedPoint(null)}
                  onKeyDown={event => {
                    if (event.key === 'Escape') { setHoveredPoint(null); setFocusedPoint(null); setPin(null) }
                    if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
                      event.preventDefault()
                      const next = event.key === 'Home' ? first : event.key === 'End' ? last : Math.max(first, Math.min(last, i + (event.key === 'ArrowRight' ? 1 : -1)))
                      const target = event.currentTarget.parentElement?.querySelectorAll<SVGRectElement>('.curve-chart__hit')[next - first]
                      if (pinned >= 0) setPin({ scope: pinScope, label: basePoints[next].label })
                      target?.focus()
                    }
                    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); togglePin(i) }
                  }} />
              ))}
            </svg>
            {selectedPoint && activePoint !== null && inWindow(activePoint) && <div className={`curve-chart__tooltip ${activePoint > (first + last) / 2 ? 'curve-chart__tooltip--left' : ''}`} id={tooltipId} role="tooltip" style={{ left: `${x(activePoint) / W * 100}%` }}>
              <strong>{selectedPoint.label} · тенор {tenor.format(selectedPoint.tenorYears)}</strong>
              {visibleCurves.map(curve => <div key={curve.code}><span><i className="curve-series-dot" style={{ backgroundColor: curve.color }} aria-hidden="true" />{curve.name}</span><b>{formatRate(curve.points[activePoint].rate)}%</b></div>)}
              {inWindow(pinned) && <small>Закреплено · Esc для сброса</small>}
            </div>}
            </div>}
            <p className="curve-chart__x">Срок · интервалы на оси условные</p>
          </div>
        ) : (
          <div ref={tableRef} className={`table-responsive curve-table ${showSource ? 'curve-table--source' : ''}`} tabIndex={0} role="region" aria-label={compact ? 'Таблица ставок с прокруткой' : 'Таблица ставок с горизонтальной прокруткой'}>
            <table className="table mb-0">
              {result && <caption>Доходность, % годовых</caption>}
              <thead><tr><th scope="col">Бакет</th><th scope="col">Тенор (лет)</th>{curves.map(curve => <th key={curve.code} scope="col">{curve.name}{result ? ', %' : ', % годовых'}</th>)}</tr></thead>
              <tbody tabIndex={compact ? undefined : 0} aria-label={compact ? undefined : 'Строки ставок с вертикальной прокруткой'}>{basePoints.map((point, i) => (
                <tr key={point.label} data-curve-pinned={i === pinned ? true : undefined}>
                  <th scope="row">{point.label}</th>
                  <td>{years.format(point.tenorYears)}</td>
                  {curves.map(curve => <td key={curve.code}>{formatRate(curve.points[i].rate)}</td>)}
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      {(view === 'table' || visibleCurves.length > 0) && <div className="curve-resize" role="separator" aria-orientation="horizontal" tabIndex={0}
        aria-label="Высота графика и таблицы. Потяните вниз или используйте стрелки, Home — вернуть исходную"
        aria-valuemin={220} aria-valuemax={900} aria-valuenow={viewHeight ?? undefined}
        title="Потяните, чтобы изменить высоту. Двойной щелчок — исходная высота"
        onPointerDown={startResize} onKeyDown={resizeWithKeys} onDoubleClick={() => setViewHeight(null)}><span aria-hidden="true" /></div>}
      {view === 'graph' && !showSource && <>
      <button type="button" className="curve-legend-toggle" aria-label={legendExpanded ? 'Свернуть выбор кривых' : 'Развернуть выбор кривых'} aria-expanded={legendExpanded} aria-controls={`${panelId}-legend`} onClick={() => setLegendExpanded(current => !current)}>
        {compact && 'Выбор кривых'}
        <img src={chevronIcon} width="18" height="10" alt="" />
      </button>
      {legendExpanded && <div className="curve-presets" role="group" aria-label="Быстрый выбор кривых">
        <button type="button" aria-pressed={selectedCurves.length === 1 && selectedCurves[0] === 'base'} onClick={() => showCurves(['base'])}>Только базовая</button>
        <button type="button" aria-pressed={legendCurves.every(curve => selectedCurves.includes(curve.code))} onClick={() => showCurves(legendCurves.map(curve => curve.code))}>Все кривые</button>
        <p className="curve-legend-hint">или нажмите на сценарий, чтобы добавить или убрать его</p>
      </div>}
      <div id={`${panelId}-legend`} className="curve-legend" role="group" aria-label="Выбор кривых" hidden={!legendExpanded}>
        {legendCurves.map(curve => (
          <button key={curve.code} type="button" className={`scenario-option ${curve.code === 'base' ? 'scenario-option--base' : ''}`} aria-pressed={selectedCurves.includes(curve.code)} onClick={() => toggleScenario(curve.code)}
            onPointerEnter={() => setHighlightedCurve(curve.code)} onPointerLeave={() => setHighlightedCurve(null)}
            onFocus={() => setHighlightedCurve(curve.code)} onBlur={() => setHighlightedCurve(null)} title={SCENARIO_DETAILS[curve.code as StressScenarioCode]}>
            <svg width="23" height="10" viewBox="0 0 23 10" aria-hidden="true"><path d="M0 5H23" stroke={curve.color} strokeWidth={curve.code === 'base' ? '3' : '2.2'} strokeDasharray={curve.dash} /></svg>
            <span>{curve.name}</span>
          </button>
        ))}
      </div>
      </>}
      </div>
      {showSource && <p className="result-parameters">{rawPreview.source} · {rawPreview.sourceTime} МСК. Исходные точки без интерполяции и экстраполяции.</p>}
      {result && !showSource && <p className="result-parameters" aria-live="polite"><span className="visually-hidden">Параметры расчёта: </span>P = {formatParameter(result.parameters.p)} п. п. · K = {formatParameter(result.parameters.k)} п. п. · D = {formatParameter(result.parameters.d)} п. п. · RUB{result.dataProvenance && <> · {result.dataProvenance === 'synthetic' ? 'Синтетические данные' : 'Рыночные данные'}</>}{result.runOrigin && <> · {result.runOrigin === 'manual' ? 'Ручной запуск' : 'Автоматический запуск'}</>}</p>}
      <p className="visually-hidden" id={`${panelId}-export-note`}>CSV — формат прототипа. Окончательный формат ещё согласуется.</p>
    </section>
  )
}
