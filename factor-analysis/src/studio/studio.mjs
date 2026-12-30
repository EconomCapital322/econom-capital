import { day, esc } from './charts.mjs';
import { layoutSwarm } from './balance-charts.mjs';
import { animateCharts, captureCharts, installChartInteraction, updateChartPlot } from './chart-interaction.mjs';
import { assistantDock } from './assistant-dock.mjs';
import { installTooltips } from './tooltips.mjs';
import { installSelectMenus } from './select-menu.mjs';
import { commandPalette } from './command-palette.mjs';
import { animateContent, animatePage, captureIndicators, installPanels, motionAllowed, openPanel, requestClose, syncIndicators, transitionChart } from './motion.mjs';
import { analysisChart, analysisPage, analysisTab, assistantConversation, assistantPanel, assistantStatus, researchStageLabel, comparisonPanel,
  gapDetail, paymentChart, bankElapsed, bankProgress, bankView, bucketView, bankPlot, codes, dataPage, defaultPortfolio, dealTable, driverReading, factorDetails, flowDialog, holdingsDateNote, holdingsOverview, instrumentResults, methodologyContent, metricName, pages, portfolioCurveNote, portfolioPage, reportChartTitles,
  portfolioPreview, portfolioProgress, reportTabs, scenarioPage, snapshotUrl, servicesList, titleOf, uploadBox, deepSeekState } from './views.mjs';

const main = document.querySelector('#content');
const studioScreen = document.querySelector('#studio-screen');
const curveScreen = document.querySelector('#curve-screen');
const navigation = document.querySelector('.navigation-shell');
const activity = document.querySelector('#activity');
const inspector = document.querySelector('#inspector');
const drawer = document.querySelector('#factor-drawer');
const assistant = document.querySelector('#assistant-drawer');
const dock = assistantDock(assistant, document.querySelector('#assistant-restore'));
const assistantLauncher = document.querySelector('[data-action="open-global-assistant"]');
const settings = document.querySelector('#settings-dialog');
const palette = document.querySelector('#command-palette');
const chartFocus = document.querySelector('#chart-focus');
const root = document.documentElement;
const { hide: hideChartTooltip, restore: restoreChartViews } = installChartInteraction(document);
installPanels();
installTooltips(document);
installSelectMenus(document);

const state = {
  workspace: null, route: 'analysis', tab: 'contributions', factor: null, effect: null, scenarioCode: null,
  scenarioDay: null, portfolioDay: null, dealQuery: '', dealFilters: {}, dealSort: 'principal', dealPage: 0, draft: null, answer: null,
  mapping: null, preview: null, comparison: null, health: null, generating: false,
  chart: 'waterfall', view: 'overview', portfolioTab: 'builder', portfolioJob: null, sourceFormat: 'csv',
  question: '', assistantFactor: null, allowExternal: false, pending: null, assistantMessage: '',
  assistantContext: null, dialogId: null, turns: [], summary: null,
  curveSelection: null,
};
const swarmObserver = new ResizeObserver(entries => {
  for (const { target, contentRect: { width } } of entries) {
    if (!target.isConnected || !width || Number(target.dataset.width) === width) continue;
    target.dataset.width = width;
    layoutSwarm(target, width);
  }
});
function observeSwarm() {
  swarmObserver.disconnect();
  for (const track of studioScreen.querySelectorAll('.swarm-track')) swarmObserver.observe(track);
}

const conversations = new Map();
let curvesContext = null;
let dealsRequest = 0;
let instrumentRequest = 0;
let flowRequest = 0;
let healthTimer;
let explanationRequest, mappingRequest, dealRequest;
const pageContexts = new Map();
let displayedPage, navigationRevision = 0;
let curveModule, curveLoading, curveLocation, lastCurveHash;
history.scrollRestoration = 'manual';

async function api(path, { body, signal, file } = {}) {
  const timeout = AbortSignal.timeout(file ? 1800000 : path === '/api/explain' ? 240_000 : body ? 120_000 : 25_000);
  const request = signal ? AbortSignal.any([signal, timeout]) : timeout;
  let response, result;
  try {
    response = await fetch(path, { signal: request, ...(file ? {
      method: 'POST', headers: { 'Content-Type': 'text/csv; charset=utf-8' }, body: file,
    } : body && {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    }) });
    result = await response.json();
  } catch (error) {
    if (signal?.aborted) throw error;
    if (timeout.aborted) throw new Error('Время ожидания ответа истекло. Проверьте соединение с сервером.');
    if (!response) throw new Error('Не удалось связаться с сервером «Спектра». Проверьте подключение.');
    throw Object.assign(new Error(response.ok ? 'Сервер вернул некорректный ответ.' : `Сервис недоступен (HTTP ${response.status}). Повторите попытку.`), { status: response.status });
  }
  if (!response.ok) {
    const error = new Error(result?.error || 'Сервер не выполнил запрос.');
    error.status = response.status;
    if (Array.isArray(result?.issues)) error.issues = result.issues;
    throw error;
  }
  return result;
}

function notice(message, kind = '', value = null) {
  activity.innerHTML = message ? `<div class="status ${kind} ${value ? 'job' : ''}" role="${kind === 'error' ? 'alert' : 'status'}">
    <span>${esc(message)}</span>${value ? `<progress aria-label="Готовность расчёта" value="${value.done}" max="${value.total}"></progress>` : ''}</div>` : '';
}

function updatePortfolioJob(job) {
  state.portfolioJob = job;
  const host = document.querySelector('#portfolio-progress');
  if (host) host.innerHTML = portfolioProgress(job);
  syncBusy();
}

function syncBusy() {
  root.toggleAttribute('data-calculating', state.generating);
  // Resolve the current controls each time. Navigation can replace a form while a job is running.
  for (const control of document.querySelectorAll(
    '#generate-form [type="submit"], #compare-form [type="submit"], [data-action="change-mode"], [data-action="demo"], ' +
    '[data-synthetic-id], [data-action="curve-revalue"], [data-action="diagnostics"], [data-action="study"], .upload-form input')) {
    control.disabled = state.generating;
  }
  for (const control of studioScreen.querySelectorAll('#mapping-form button')) {
    control.disabled = state.generating || !control.form.querySelector('.mapping-step[data-ready]');
  }
  for (const control of studioScreen.querySelectorAll('.upload-form [type="submit"]')) {
    control.disabled = state.generating || !control.form.querySelector('[type=file]').files[0]?.size;
  }
  syncAssistantButtons();
}

function routeName() {
  const route = location.hash.slice(1).split('?')[0];
  return Object.hasOwn(pages, route) ? route : 'analysis';
}

function readAnalysisLocation() {
  const query = new URLSearchParams(location.hash.split('?')[1]);
  const view = query.get('view');
  state.view = ['details', 'method'].includes(view) ? view : 'overview';
  const tab = query.get('tab');
  state.legacySection = null;
  if (state.view !== 'details') return;
  if (Object.hasOwn(reportTabs(state.workspace), tab)) state.tab = tab;
  else if (state.workspace?.report?.mode === 'valuation' && ['instruments', 'cash'].includes(tab)) {
    state.tab = 'contributions';
    state.legacySection = tab === 'cash' ? 'calculation-cash' : 'calculation-deals';
  }
}

const analysisLocation = () => state.view === 'details' ? 'analysis?view=details&tab=' + state.tab
  : state.view === 'method' ? 'analysis?view=method' : 'analysis';

function curveRoute() {
  const params = new URLSearchParams(location.hash.split('?')[1]);
  const reportDate = params.get('reportDate');
  const workspaceId = params.get('workspaceId');
  const runId = params.get('runId') || undefined;
  const rawScenario = params.get('scenario');
  const scenario = Object.hasOwn(codes, rawScenario) ? rawScenario : undefined;
  if (/^\d{4}-\d{2}-\d{2}$/.test(reportDate)) {
    return { reportDate, runId, workspaceId: /^[a-f0-9]{32}$/.test(workspaceId) ? workspaceId : undefined, scenario };
  }
  const work = state.workspace;
  const latest = work?.periods?.at(-1);
  if (latest?.curveSource === 'saved' || latest?.curveSource === 'fixture') {
    return { reportDate: latest.date, runId: latest.runId, workspaceId: work.id };
  }
  return curveLocation ?? {
    reportDate: latest?.date ??
      new Intl.DateTimeFormat('sv-SE', { timeZone: 'Europe/Moscow' }).format(new Date()),
  };
}

function showCurveLocation(next) {
  if (!next.workspaceId) curveLocation = next;
  const hash = new URLSearchParams({ reportDate: next.reportDate });
  if (next.runId) hash.set('runId', next.runId);
  if (next.workspaceId) hash.set('workspaceId', next.workspaceId);
  if (Object.hasOwn(codes, next.scenario)) hash.set('scenario', next.scenario);
  lastCurveHash = 'curves?' + hash;
  history.replaceState(history.state, '', '#' + lastCurveHash);
  renderCurves(true);
  syncDockContext();
}

function selectCurveRun(reportDate, runId) {
  if (curveLocation?.reportDate !== reportDate) return;
  curveLocation = { ...curveLocation, runId };
  if (state.route === 'curves' && !curveRoute().workspaceId) showCurveLocation(curveLocation);
}

function openBuilder() {
  const builder = document.getElementById('demo-builder');
  if (!builder) return;
  builder.open = true;
  builder.querySelector('summary').focus({ preventScroll: true });
  builder.scrollIntoView({ block: 'start' });
}

function useCurve(selection) {
  state.curveSelection = selection;
  const period = state.workspace?.periods?.find((p) => p.date === selection.reportDate);
  if (period) {
    state.portfolioTab = 'holdings';
    state.portfolioDay = period.date;
  } else {
    state.portfolioTab = 'builder';
    state.draft = { ...state.draft, valuationDate: selection.reportDate, curveSource: 'api' };
  }
  navigate('portfolio', period ? undefined : openBuilder);
}

function renderCurves(active) {
  const selection = active ? curveRoute() : curveLocation;
  if (active && !selection.workspaceId) curveLocation = selection;
  if (curveModule) {
    const location = selection ?? curveRoute();
    curveModule.update({ active, location,
      valuationRunId: state.workspace?.periods?.find((p) => p.date === location.reportDate)?.runId,
      onLocation: showCurveLocation, onRunSelect: selectCurveRun, onUse: useCurve,
      onExplain: (curve) => openAssistant(null, curve, curveScreen.shadowRoot?.activeElement),
      onContext: (curve) => {
        curvesContext = curve;
        if (state.route === 'curves') syncDockContext();
      } });
  } else if (active && !curveLoading) {
    curveLoading = import('/curve-ui/curves.js').then(({ mountCurves }) => {
      curveScreen.replaceChildren();
      curveModule = mountCurves(curveScreen);
      renderCurves(state.route === 'curves');
    }).catch(() => {
      curveScreen.innerHTML = `<section class="panel empty"><h1>Кривые доходности</h1>
        <p class="status error" role="alert">Не удалось загрузить интерфейс кривых. Проверьте соединение и обновите страницу.</p>
        <button type="button" class="button primary" data-action="reload-curves">Обновить страницу</button></section>`;
    });
  }
}

function swapWorkspace(workspace) {
  explanationRequest?.abort();
  explanationRequest = null;
  mappingRequest?.abort();
  dealRequest?.abort();
  dealsRequest++;
  flowRequest++;
  closeDialogs();
  conversations.clear();
  pageContexts.clear();
  lastCurveHash = null;
  if (!assistant.open && !dock.minimized()) assistant.replaceChildren();
  settings.replaceChildren();
  if (state.workspace?.id !== workspace?.id) {
    state.scenarioCode = state.scenarioDay = state.portfolioDay = null;
    state.portfolioJob = null;
    state.dealPage = 0;
    state.dealQuery = '';
    state.dealFilters = {};
    state.dealSort = 'principal';
  }
  state.workspace = workspace;
  if (workspace?.source === 'integrated' && workspace.portfolioSource === 'synthetic' && workspace.periods?.length) {
    const last = workspace.periods.at(-1);
    const item = {id: workspace.id, date: last.date, count: last.deals};
    state.syntheticHistory = [item, ...state.syntheticHistory.filter(old => old.id !== item.id)].slice(0, 5);
    try { localStorage.setItem('spectrum-synthetic-runs', JSON.stringify(state.syntheticHistory)); }
    catch { /* The active workspace remains available without browser storage. */ }
  }
  state.workspaceError = '';
  state.tab = workspace?.report?.balance ? 'balance' : 'contributions';
  if (workspace?.report?.balance && state.chart === 'timeline') state.chart = 'waterfall';
  state.balanceFilter = null;
  state.studyMode = 'cash';
  state.comparison = null;
  state.view = 'overview';
  state.preview = null;
  state.factor = null;
  state.zeroScale = false;
  state.effect = null;
  state.answer = null;
  state.mapping = null;
  state.question = '';
  state.assistantFactor = null;
  state.assistantContext = null;
  state.dialogId = null;
  state.turns = [];
  state.summary = null;
  state.assistantMessage = '';
  state.allowExternal = false;
  state.pending = null;
  state.sourceFormat = workspace?.periods ? 'zip' : 'csv';
}

function render({ navigating = false } = {}) {
  periodObserver.disconnect();
  if (state.route !== 'portfolio' || state.portfolioTab !== 'holdings') dealRequest?.abort();
  for (const anchor of document.querySelectorAll('[data-route]')) {
    if (anchor.dataset.route === state.route) anchor.setAttribute('aria-current', 'page');
    else anchor.removeAttribute('aria-current');
  }
  hideChartTooltip();
  const curvesActive = state.route === 'curves';
  const curvesWereActive = !curveScreen.hidden;
  curveScreen.hidden = !curvesActive;
  studioScreen.hidden = curvesActive;
  if (curvesActive || curvesWereActive) renderCurves(curvesActive);
  syncIndicators(navigation);
  if (curvesActive) { syncBusy(); syncDockContext(); return; }
  if (state.workspaceError) {
    studioScreen.innerHTML = `<section class="panel empty"><h1>Не удалось открыть рабочую область</h1>
      <p class="sub" role="alert">${esc(state.workspaceError)}</p>
      <div class="form-actions"><button type="button" class="button primary" data-action="retry-workspace">Повторить загрузку</button></div></section>`;
    return;
  }
  const previousIndicators = navigating ? new Map() : captureIndicators(studioScreen);
  const previousCharts = !navigating && motionAllowed() ? captureCharts(studioScreen) : null;
  plotObserver?.disconnect();
  const builderOpen = navigating ? undefined : document.getElementById('demo-builder')?.open;
  studioScreen.innerHTML = { analysis: analysisPage, scenarios: scenarioPage, portfolio: portfolioPage, data: dataPage }[state.route](state);
  const builder = document.getElementById('demo-builder');
  if (builder && builderOpen !== undefined) builder.open = builderOpen;
  syncBusy();
  const strip = studioScreen.querySelector('.holdings-periods');
  if (strip) periodObserver.observe(strip);
  syncIndicators(studioScreen, previousIndicators);
  if (previousCharts) animateCharts(studioScreen, previousCharts);
  restoreChartViews(studioScreen);
  syncDockContext();
  if (state.route === 'portfolio') { void refreshHistory(); void showBank(); return loadDeals(); }
  observeSwarm();
  const legacy = state.legacySection && document.getElementById(state.legacySection);
  if (legacy) legacy.open = true;
}

function closeDialogs() {
  for (const dialog of [inspector, drawer, assistant, settings, palette, chartFocus]) {
    if (dialog === assistant && dock.isDocked()) continue;
    if (dialog.open) dialog.close();
  }
}

const pageKey = () => state.route === 'analysis' ? analysisLocation() : state.route;

function showLocation(enter, top = false) {
  const revision = ++navigationRevision;
  state.route = routeName();
  if (state.route === 'analysis') readAnalysisLocation();
  if (state.route === 'curves') lastCurveHash = location.hash.slice(1);
  const next = pageKey();
  const changed = next !== displayedPage;
  const sections = Object.keys(pages);
  const direction = Math.sign(sections.indexOf(state.route) - sections.indexOf(displayedPage?.split('?')[0])) || 1;
  if (displayedPage && changed) {
    const disclosures = [...studioScreen.querySelectorAll('details[id]')].map(item => [item.id, item.open]);
    pageContexts.set(displayedPage, { top: window.scrollY, disclosures });
  }
  if (changed) {
    closeDialogs();
    state.assistantFactor = null;
  }
  displayedPage = next;
  const pending = render({ navigating: changed });
  const context = changed && pageContexts.get(next);
  for (const [id, open] of context?.disclosures ?? []) {
    const item = document.getElementById(id);
    if (item) item.open = open;
  }
  const position = enter || top ? 0 : changed ? context?.top ?? 0 : window.scrollY;
  window.scrollTo(0, position);
  const restored = window.scrollY;
  if (pending && restored < position) void pending.then(() => {
    if (navigationRevision === revision && window.scrollY === restored) window.scrollTo(0, position);
  });
  main.focus({ preventScroll: true });
  if (changed && restored === 0 && motionAllowed()) animatePage(state.route === 'curves' ? curveScreen : studioScreen, direction);
  enter?.();
}

function navigate(route, enter, { top = false } = {}) {
  const target = route === 'analysis' ? analysisLocation() : route === 'curves' ? lastCurveHash ?? route : route;
  const hash = '#' + target;
  if (location.hash !== hash) history.pushState(history.state, '', hash);
  showLocation(enter, top);
}

function openSettings(source) {
  if (!state.workspace?.report) return;
  const previous = captureIndicators(settings);
  settings.innerHTML = comparisonPanel(state);
  openPanel(settings, source);
  syncIndicators(settings, previous);
}

function assistantScope(factor, curve) {
  const work = state.workspace;
  const report = work?.report;
  const page = state.route;
  const scope = { page, workspaceId: work?.id ?? null, analysisId: report?.analysisId ?? null };
  let access = work?.assistantAccess;
  let title = pages[page], subtitle = '', reportLabel = '';
  if (page === 'analysis') {
    if (!report) return null;
    scope.focusFactor = factor?.key ?? null;
    title = factor?.label ?? metricName(work);
    subtitle = day(report.before) + ' — ' + day(report.after);
    reportLabel = [metricName(work), report.mode === 'valuation' ? 'Расчётный анализ' : 'ML-анализ'].join(' · ');
    if (!factor && state.view === 'details' && state.tab === 'structure') {
      title = 'ML баланса';
      reportLabel = 'Изменение NPV при фиксированной кривой';
    }
    if (!factor && state.view === 'details' && state.tab === 'effects' && report.effects?.length) {
      const selected = report.effects.find(item => item.key === state.effect)
        ?? report.effects.find(item => item.points?.length) ?? report.effects[0];
      scope.analysisFocus = { kind: 'effect', item: selected.key };
      title = titleOf(work, selected.key);
    }
    if (!factor && state.view === 'details' && state.tab === 'interactions') {
      const first = report.interactions?.find(pair => pair.stable);
      if (first) {
        scope.analysisFocus = { kind: 'interaction', item: 0 };
        title = titleOf(work, first.a) + ' × ' + titleOf(work, first.b);
      }
    }
  } else if (page === 'curves') {
    if (!curve) return null;
    scope.curveRef = { reportDate: curve.reportDate, runId: curve.runId };
    scope.curveWorkspaceId = curve.workspaceId ?? null;
    scope.scenario = curve.scenario;
    if (!curve.workspaceId) access = curve.publicMarket === false ? 'forbidden' : 'aggregate';
    else if (curve.workspaceId !== work?.id || access === 'restricted') access = 'forbidden';
    title = codes[curve.scenario] ?? title;
    subtitle = day(curve.reportDate) + (curve.workspaceId ? ' · Снимок оценки' : ' · Готовый запуск');
  } else if (page === 'data') {
    if (!work?.profile) return null;
    subtitle = 'Профиль загруженного набора';
  } else {
    if (!work?.periods?.length) return null;
    scope.reportDate = (page === 'scenarios' ? state.scenarioDay : state.portfolioDay) ?? work.periods.at(-1).date;
    if (page === 'scenarios') {
      scope.scenario = document.querySelector('[data-action="scenario"][aria-pressed="true"]')?.dataset.key;
      title = codes[scope.scenario] ?? title;
    }
    subtitle = day(scope.reportDate);
  }
  if (page === 'analysis' && title === metricName(work)) reportLabel = reportLabel.split(' · ').at(-1);
  return { ...scope, key: JSON.stringify({ ...scope, access }), title, subtitle, reportLabel, access };
}

function setAssistantContext(context) {
  if (state.assistantContext?.key === context?.key && assistant.firstElementChild
    && assistant.dataset.contextReady === String(Boolean(context))) return false;
  const previous = state.assistantContext;
  if (previous) {
    conversations.delete(previous.key);
    conversations.set(previous.key, {
      turns: state.turns, answer: state.answer, dialogId: state.dialogId,
      question: state.question, scroll: assistant.querySelector('.drawer-body')?.scrollTop ?? 0,
    });
    if (conversations.size > 16) conversations.delete(conversations.keys().next().value);
  }
  explanationRequest?.abort();
  explanationRequest = null;
  const saved = conversations.get(context?.key);
  state.pending = null;
  state.assistantMessage = '';
  state.dialogId = saved?.dialogId ?? null;
  state.turns = saved?.turns ?? [];
  state.answer = saved?.answer ?? null;
  state.question = saved?.question ?? '';
  state.allowExternal = false;
  state.assistantContext = context;
  if (context?.page === 'analysis' && state.summary?.analysisId !== context.analysisId) state.summary = null;
  assistant.innerHTML = assistantPanel(state);
  refreshAssistant();
  assistant.dataset.contextReady = String(Boolean(context));
  dock.resize();
  if (saved?.scroll) assistant.querySelector('.drawer-body').scrollTop = saved.scroll;
  if (context?.page === 'analysis' && !state.summary) {
    void api('/api/summary/' + context.workspaceId + '/' + context.analysisId).then((response) => {
      if (response && state.assistantContext?.key === context.key && !state.summary) {
        state.summary = response;
        if (!state.pending) refreshAnswer();
      }
    }).catch(() => {});
  }
  return true;
}

function currentCurveContext() {
  const routeCurve = state.route === 'curves' ? curveRoute() : null;
  const matchingCurve = routeCurve && curvesContext?.reportDate === routeCurve.reportDate
    && (!routeCurve.runId || curvesContext.runId === routeCurve.runId)
    && (curvesContext.workspaceId ?? null) === (routeCurve.workspaceId ?? null);
  return matchingCurve ? curvesContext : null;
}

function syncDockContext() {
  if ((!assistant.open || !dock.isDocked()) && !dock.minimized()) return;
  const selectedFactor = state.route === 'analysis' && (state.view !== 'details' || state.tab === 'contributions')
    ? state.assistantFactor : null;
  setAssistantContext(assistantScope(selectedFactor, currentCurveContext()));
}

function openAssistant(factor = null, curve = null, source, showEmpty = false) {
  const context = assistantScope(factor, curve);
  if (!context && !showEmpty) return;
  state.assistantFactor = factor;
  const changed = setAssistantContext(context);
  const wasOpen = assistant.open;
  dock.open(source);
  if (changed || !wasOpen) animateContent(assistant.querySelector('.assistant-context'));
}

function refreshAssistant() {
  const status = document.querySelector('#assistant-status');
  if (status) status.innerHTML = assistantStatus(state);
  const access = state.assistantContext?.access;
  const reason = deepSeekState(state.health, access);
  if (reason) state.allowExternal = false;
  const form = assistant.querySelector('#explain-form');
  if (!form) return;
  syncAssistantButtons();
  const offline = form.querySelector('#assistant-offline');
  offline.hidden = !reason;
  offline.querySelector('span').textContent = reason;
  offline.querySelector('p').textContent = access === 'forbidden'
    ? 'Политика обработки этих данных допускает только локальный ответ. Внешние запросы для этого набора отключены.'
    : 'Сейчас доступны локальные ответы по проверенным расчётам.';
  form.querySelector('#assistant-consent').hidden = Boolean(reason);
  form.elements.allowExternal.disabled = Boolean(reason);
  form.elements.allowExternal.checked = state.allowExternal;
  const limit = form.querySelector('#assistant-limits');
  limit.hidden = Boolean(reason) || access !== 'restricted';
  limit.textContent = 'Только разрешённые поля. Резюме формируется локально.';
}

async function updateHealth() {
  try {
    state.health = await api('/api/services');
  } catch {
    state.health = { ai: { provider: 'facts' }, llm: false, unavailable: true };
  }
  const host = document.querySelector('#services');
  if (host) host.innerHTML = servicesList(state.health);
  refreshAssistant();
}

function selectFactor(key, source) {
  if (!state.workspace?.report) return;
  const wasOpen = drawer.open;
  const selectedInDrawer = drawer.contains(document.activeElement);
  const controlId = document.activeElement?.id;
  state.factor = key;
  if (chartFocus.open) {
    source = source?.getBoundingClientRect?.() ?? source;
    chartFocus.close();
  }
  const adjacent = assistant.open && dock.isDocked();
  drawer.toggleAttribute('data-adjacent', adjacent);
  if (wasOpen && drawer.matches(':modal') === adjacent) drawer.close();
  drawer.innerHTML = factorDetails(state);
  state.assistantFactor = { key, label: drawer.querySelector('#factor-title').textContent.trim() };
  for (const control of document.querySelectorAll('[data-action="factor"]')) {
    control.setAttribute('aria-pressed', String(control.dataset.key === key));
  }
  if (!drawer.open) openPanel(drawer, source, { modal: !adjacent });
  else if (selectedInDrawer) drawer.querySelector(controlId === 'factor-select' ? '#factor-select' : '.drawer-head button')?.focus({ preventScroll: true });
  const reading = main.querySelector('.driver-reading');
  if (reading) {
    reading.innerHTML = driverReading(state.workspace, key);
    animateContent(reading.querySelector('.driver-amount'));
  }
  syncDockContext();
}

function selectChart(chart, control) {
  if (!Object.hasOwn(reportChartTitles, chart) || state.chart === chart) return;
  const previousChart = state.chart;
  state.chart = chart;
  const switcher = control.parentElement;
  for (const item of switcher.querySelectorAll('button')) {
    item.setAttribute('aria-pressed', String(item.dataset.key === chart));
  }
  syncIndicators(switcher.parentElement);
  const host = document.querySelector('#bridge-chart');
  if (!host) return;
  const choices = [...switcher.querySelectorAll('button')];
  const direction = Math.sign(choices.indexOf(control) - choices.findIndex(item => item.dataset.key === previousChart)) || 1;
  transitionChart(host, () => {
    hideChartTooltip();
    host.dataset.view = chart;
    host.dataset.chartTitle = reportChartTitles[chart];
    document.querySelector('#overview-chart-title').textContent = reportChartTitles[chart];
    host.innerHTML = analysisChart(state);
    restoreChartViews(host);
  }, { crossfade: true, direction });
}

function applyComparison(form, rerender) {
  state.comparison = Object.fromEntries(new FormData(form));
  if (rerender) openSettings();
}

function selectTab(tab, focus = false) {
  if (!Object.hasOwn(reportTabs(state.workspace), tab)) return;
  const target = document.querySelector('#tab-body');
  if (!target || !state.workspace?.report) return;
  const tabs = Object.keys(reportTabs(state.workspace));
  const direction = Math.sign(tabs.indexOf(tab) - tabs.indexOf(state.tab)) || 1;
  if (state.tab !== tab) state.assistantFactor = null;
  state.tab = tab;
  state.balanceFilter = null;
  if (state.view === 'details') {
    history.replaceState(history.state, '', '#' + analysisLocation());
    displayedPage = analysisLocation();
  }
  hideChartTooltip();
  transitionChart(target, () => {
    target.innerHTML = analysisTab(state);
    syncBusy();
    restoreChartViews(target);
  }, { crossfade: focus, direction });
  for (const control of document.querySelectorAll('[data-action="tab"]')) {
    control.setAttribute('aria-pressed', String(control.dataset.key === tab));
    if (focus && control.dataset.key === tab) control.focus({ preventScroll: true });
  }
  const modeLabel = studioScreen.querySelector('[data-report-mode]');
  if (modeLabel) modeLabel.textContent = tab === 'structure' ? 'ML баланса' : modeLabel.dataset.reportMode;
  syncIndicators(target.parentElement);
  observeSwarm();
  // Animate the heading so the interactive content keeps a stable hit area.
  const heading = focus && target.querySelector('h2');
  if (heading) animateContent(heading);
  syncDockContext();
}

const openCommands = commandPalette(palette, (source) => {
  const appearanceCommand = (key, value, title, keywords) => ({ title, group: 'Внешний вид', keywords,
    run: () => document.dispatchEvent(new CustomEvent('spectrum-appearance', { detail: { key, value } })) });
  const commands = Object.entries(pages).map(([route, name]) => ({
    title: 'Открыть ' + ({ analysis: 'анализ', curves: 'кривые доходности', scenarios: 'сценарии', portfolio: 'портфель', data: 'данные' }[route]),
    group: 'Разделы', keywords: name, run: () => navigate(route),
  }));
  if (state.workspace?.report && !state.generating) {
    commands.push({ title: 'Изменить параметры анализа', group: 'Расчёт', keywords: 'метрика период даты',
      run: () => openSettings(source) });
    commands.push({ title: state.view === 'overview' ? 'Подробный анализ' : 'К обзору', group: 'Анализ',
      run: () => { state.view = state.view === 'overview' ? 'details' : 'overview'; navigate('analysis'); } });
    commands.push({ title: 'Методика и выгрузки', group: 'Анализ', keywords: 'формулы экспорт',
      run: () => { state.view = 'method'; navigate('analysis'); } });
  }
  const assistantButton = [...main.querySelectorAll('[data-action="open-assistant"]')].find((button) => !button.closest('[hidden]'));
  if (dock.minimized()) commands.push({ title: 'Восстановить AI', group: 'Помощник', run: () => { syncDockContext(); dock.open(source); } });
  else if (assistantButton || currentCurveContext()) {
    commands.push({ title: 'Спросить AI', group: 'Помощник', keywords: 'ии ассистент',
      run: () => openAssistant(null, currentCurveContext(), source) });
  }
  commands.push(
    appearanceCommand('theme', 'light', 'Светлая тема', 'light'),
    appearanceCommand('theme', 'dark', 'Тёмная тема', 'dark'),
    appearanceCommand('theme', 'system', 'Системная тема', 'system'),
    appearanceCommand('density', 'compact', 'Компактная плотность', 'compact'),
    appearanceCommand('density', 'comfortable', 'Комфортная плотность', 'comfortable'),
    appearanceCommand('transparency', 'full', 'Прозрачные панели', 'стекло прозрачность'),
    appearanceCommand('transparency', 'reduced', 'Непрозрачные панели', 'стекло прозрачность'),
    appearanceCommand('motion', 'full', 'Обычные анимации', 'движение'),
    appearanceCommand('motion', 'reduced', 'Меньше движения', 'анимации'),
  );
  return commands;
});

const pause = (millis) => new Promise((resolve) => setTimeout(resolve, millis));
const rememberedJob = () => {
  try {
    const saved = sessionStorage.getItem('spectrum-job');
    return saved?.startsWith('{') ? JSON.parse(saved) : saved ? { id: saved, kind: 'report' } : null;
  } catch { return null; }
};
const remember = (job) => {
  try {
    if (job) sessionStorage.setItem('spectrum-job', JSON.stringify(job));
    else sessionStorage.removeItem('spectrum-job');
  } catch { /* Running in a browser with storage disabled is supported. */ }
};

const reportError = message => notice(message, 'error');

async function followJob(id, kind = 'report', portfolioSettings = null, onError = reportError) {
  remember({ id, kind, portfolioSettings });
  try {
    let errors = 0;
    for (;;) {
      let job;
      try {
        job = await api('/api/job/' + id);
        errors = 0;
      } catch (error) {
        if (++errors === 3) throw error;
        await pause(700);
        continue;
      }
      if (job.state === 'ready') {
        const latest = await api('/api/workspace');
        if (latest?.report?.analysisId !== job.analysisId) throw new Error('Открыт другой отчёт. Обновите страницу.');
        state.generating = false;
        if (kind === 'diagnostics' && state.workspace?.report?.analysisId === latest.report.analysisId) {
          state.workspace = latest;
          const cash = studioScreen.querySelector('#cash-details');
          if (cash) cash.replaceWith(fragment(analysisTab(state)).querySelector('#cash-details'));
          else if (state.route === 'analysis') selectTab(state.tab);
          const method = document.querySelector('#methodology-body');
          if (method) method.innerHTML = methodologyContent(latest);
          if (drawer.open) selectFactor(state.factor);
        } else {
          const workspaceChanged = state.workspace?.id !== latest.id;
          swapWorkspace(latest);
          if (kind === 'structure') {
            state.view = 'details';
            state.tab = 'structure';
          }
          if (workspaceChanged && kind !== 'portfolio') state.curveSelection = null;
          if (kind === 'portfolio') {
            ++bankRevision;
            state.bankResult = null;
            if (latest.periods.some((p) => p.date === state.curveSelection?.reportDate && p.runId === state.curveSelection.runId)) {
              state.portfolioDay = state.curveSelection.reportDate;
              state.curveSelection = null;
            }
            updatePortfolioJob({ ...job, message: 'Портфель рассчитан. Можно открыть договорные платежи и факторный анализ.' });
            state.portfolioTab = 'holdings';
            navigate('portfolio');
          } else navigate('analysis');
        }
        notice('');
        return true;
      }
      if (job.state === 'failed') {
        if (portfolioSettings) {
          updatePortfolioJob({ ...job, retrySettings: portfolioSettings });
          notice(state.route === 'portfolio' ? '' : job.message, 'error');
          return false;
        }
        throw new Error(job.message);
      }
      if (kind === 'portfolio') updatePortfolioJob(job);
      if (kind !== 'portfolio' || state.route !== 'portfolio') notice(job.message, '', job);
      else notice('');
      await pause(350);
    }
  } catch (error) {
    if (kind === 'portfolio') updatePortfolioJob(null);
    onError(error.message);
    return false;
  } finally {
    remember(null);
    void updateHealth();
  }
}

async function launch(path, body, message, kind = 'report', onError = reportError) {
  if (state.generating) return false;
  const initiating = document.activeElement instanceof HTMLButtonElement ? document.activeElement : null;
  state.generating = true;
  syncBusy();
  if (kind !== 'diagnostics') {
    if (state.pending) stopWaiting();
    mappingRequest?.abort();
  }
  initiating?.setAttribute('aria-busy', 'true');
  notice(message);
  try {
    const { job } = await api(path, { body: typeof body === 'function' ? await body() : body });
    return await followJob(job, kind, kind === 'portfolio' && path === '/api/run' ? body : null, onError);
  } catch (error) {
    onError(error.message);
    return false;
  } finally {
    state.generating = false;
    syncBusy();
    initiating?.removeAttribute('aria-busy');
  }
}

async function generate(form) {
  if (state.generating) return;
  const fields = form.elements;
  const value = name => fields[name].valueAsNumber;
  const planned = value('count') + value('monthly') * (value('periods') - 1);
  if (planned > 1500) fields.count.setCustomValidity('С учётом новых выдач за период должно быть не больше 1 500 сделок.');
  for (const prefix of ['amount', 'term', 'rate']) {
    if (value(prefix + 'Min') > value(prefix + 'Max')) {
      fields[prefix + 'Max'].setCustomValidity('Максимум должен быть не меньше минимума.');
    }
  }
  for (const group of [['annuity', 'linear', 'bullet'], ['fixed', 'floating']]) {
    const total = group.reduce((sum, name) => sum + value(name), 0);
    if (Math.abs(total - 100) > 1e-8) fields[group[0]].setCustomValidity('Сумма долей в этой группе должна составлять 100%.');
  }
  if (!/^[\p{L}\p{N}_-]{1,64}$/u.test(fields.seed.value.trim())) {
    fields.seed.setCustomValidity('Используйте буквы, цифры, дефис или подчёркивание.');
  }
  if (!form.reportValidity()) return;
  const settings = Object.fromEntries(new FormData(form));
  for (const key of ['count', 'monthly', 'periods', 'liabilityShare']) settings[key] = Number(settings[key]);
  settings.useSavedCurves = settings.curveSource === 'saved';
  settings.demoCurves = settings.curveSource === 'fixture';
  if (settings.curveSource === 'api' && state.curveSelection) settings.curveSelection = state.curveSelection;
  await runPortfolio(settings);
}

async function runPortfolio(settings) {
  if (state.generating) return;
  state.draft = settings;
  updatePortfolioJob(null);
  await launch('/api/run', settings, 'Запускаем совместный расчёт.', 'portfolio');
}

async function revaluePortfolio() {
  const work = state.workspace;
  if (!work?.report || !state.curveSelection) return;
  await launch('/api/revalue', { workspaceId: work.id, analysisId: work.report.analysisId, curveSelection: state.curveSelection },
    'Готовим переоценку по выбранным кривым.', 'portfolio');
}

function settingsFrom(form, config) {
  const work = state.workspace;
  const fields = new FormData(form);
  const saved = work.report?.settings ?? {};
  const mode = config ? 'ml' : fields.get('mode') ?? 'ml';
  const scenario = work.report?.target === 'stress_delta' ? work.report.scenario : work.scenario;
  const aggregation = mode === 'valuation' ? 'sum' : fields.get('aggregation') ?? 'sum';
  const body = { ...saved, workspaceId: work.id, analysisId: work.report?.analysisId,
    dateColumn: fields.get('dateColumn') ?? work.options.dateColumn,
    idColumn: fields.get('idColumn') ?? work.options.idColumn,
    unit: fields.get('unit') ?? work.options.unit ?? '', aggregation,
    weightColumn: fields.get('weightColumn'), denominatorColumn: fields.get('denominatorColumn'),
    target: fields.get('target'), mode,
    before: fields.get('before'), after: fields.get('after'),
    scenario: fields.get('scenario') || (config ? scenario : 'base') };
  if (config) body.features = fields.getAll('feature');
  return body;
}

function validPeriod(form) {
  const { before, after } = form.elements;
  const dates = Array.from(before.options, option => option.value).filter(Boolean);
  const start = before.value || dates.at(-2);
  const end = after.value || dates.at(-1);
  after.setCustomValidity(start && end && start >= end ? 'Конечная дата должна быть позже начальной.' : '');
  return after.reportValidity();
}

async function analyze(form, config = false) {
  if (!state.workspace || state.generating || !validPeriod(form)) return;
  const body = { ...settingsFrom(form, config), background: true };
  if (!config) {
    applyComparison(form, false);
    settings.close();
  }
  const structure = !config && state.view === 'details' && state.tab === 'structure'
    && body.mode === 'valuation' && body.target === 'npv';
  await launch('/api/analyze', body, body.mode === 'valuation' ? 'Проверяем выгрузки и рассчитываем вклады.'
    : 'Подбираем модель и проверяем её на датах сравнения.', structure ? 'structure' : undefined);
}

async function changeReportMode(mode) {
  const work = state.workspace, report = work?.report;
  if (!report || state.generating) return;
  if (mode === 'structure') {
    if (report.mode === 'valuation' && report.scenario === 'base' && report.balance) {
      openFactSource('#structure-study');
    } else {
      await launch('/api/analyze', { workspaceId: work.id, analysisId: report.analysisId, before: report.before,
        after: report.after, mode: 'valuation', target: 'npv', scenario: 'base', background: true },
      'Сверяем базовый NPV для анализа структуры.', 'structure');
    }
    return;
  }
  if (!work.periods || mode !== 'valuation' || report.mode === mode) return;
  const target = report.target === 'stress_delta' ? 'stress_delta' : 'npv';
  await launch('/api/analyze', { workspaceId: work.id, analysisId: report.analysisId, mode, target,
    before: report.before, after: report.after, scenario: target === 'npv' ? 'base' : report.scenario ?? work.scenario,
    background: true }, 'Проверяем выгрузки и рассчитываем вклады.');
}

async function checkMapping(form) {
  if (state.generating || !validPeriod(form)) return;
  mappingRequest?.abort();
  const request = new AbortController();
  mappingRequest = request;
  const work = state.workspace;
  const body = settingsFrom(form, true);
  try {
    const preview = await api('/api/profile', { body, signal: request.signal });
    if (request.signal.aborted || work !== state.workspace || state.route !== 'data') return;
    state.preview = preview;
    state.mapping = { ...body, before: preview.before, after: preview.after };
    notice(preview.message);
    refreshMapping();
  } catch (error) {
    if (!request.signal.aborted) notice(error.message, 'error');
  }
}

let bankRevision = 0;
let plotObserver;
let bankSearch;
const bankDefaults = () => ({ deal: '', scenario: 'base', search: '', page: 1, tab:'overview', side:'', paymentPage:1 });

function recentBankRuns() {
  try {
    return JSON.parse(localStorage.getItem('spectrum-bank-runs') || '[]')
      .filter(item => /^[a-f0-9]{32}$/.test(item?.id) && typeof item.name === 'string');
  } catch { return []; }
}
state.bankHistory = recentBankRuns();

state.syntheticHistory = [];
try {
  state.syntheticHistory = JSON.parse(localStorage.getItem('spectrum-synthetic-runs') || '[]')
    .filter(item => /^[a-f0-9]{32}$/.test(item?.id) && /^\d{4}-\d{2}-\d{2}$/.test(item.date)
      && Number.isInteger(item.count)).slice(0, 5);
} catch { /* Storage is optional. */ }

async function openSynthetic(workspaceId) {
  if (state.generating || state.bankBusy) return;
  state.generating = true;
  syncBusy();
  try {
    const work = await api('/api/workspace/activate', {body: {
      workspaceId, currentId: state.workspace?.id, analysisId: state.workspace?.report?.analysisId,
    }});
    ++bankRevision;
    state.bankResult = state.curveSelection = state.draft = state.portfolioJob = null;
    swapWorkspace(work);
    state.portfolioTab = 'holdings';
    notice('');
    navigate('portfolio', undefined, {top: true});
  } catch (error) {
    notice(error.message, 'error');
  } finally {
    state.generating = false;
    syncBusy();
  }
}

function saveHistory(items) {
  state.bankHistory = items;
  try { localStorage.setItem('spectrum-bank-runs',JSON.stringify(items)); } catch {}
}

async function refreshHistory() {
  const space = document.getElementById('bc-space');
  if (!space || state.bankBusy) return;
  const ids = state.bankHistory.map(item => item.id);
  const size = bytes => (bytes/1048576).toLocaleString('ru-RU',{maximumFractionDigits:2})+' МиБ';
  const labels = {success:'Готово', partial_success:'Частично', rejected:'Отклонено'};
  try {
    for (let i=0; i<Math.max(ids.length,1); i+=100) {
      const part = ids.slice(i,i+100);
      const data = await api('/api/portfolio/history',{body:{ids:part}});
      if (!space.isConnected) return;
      state.bankLimit = data.maxUpload;
      const limit = document.getElementById('bank-limit');
      if (limit) limit.textContent = size(data.maxUpload);
      space.textContent = 'Сохранено '+size(data.total)+' · Свободно '+size(data.free);
      for (const id of part) {
        const button = document.querySelector('[data-history-id="'+id+'"]');
        if (!button) continue;
        const item = data.items.find(entry=>entry.id===id);
        if (!item) {
          button.querySelector('small').textContent = 'Расчёт недоступен';
          continue;
        }
        button.querySelector('small').textContent = [new Date(item.created*1000).toLocaleString('ru-RU'),
          item.report,labels[item.status], 'Рассчитано '+(item.count ?? '—'),
          'Отклонено '+item.rejected,size(item.size)].filter(Boolean).join(' · ');
      }
    }
  } catch (error) { space.textContent = error.message; }
}

async function removeBankRun(id,button) {
  const run = state.bankHistory.find(item=>item.id===id);
  if (!run || !confirm('Удалить расчёт «'+run.name+'», исходные строки и все результаты с сервера? Восстановить их будет нельзя.')) return;
  button.disabled = true;
  try {
    await api('/api/portfolio/'+id+'/delete',{body:{confirm:id}});
  } catch (error) {
    if (error.status !== 404) {
      button.disabled = false;
      button.closest('.bc-saved').querySelector('small').textContent = error.message;
      return;
    }
  }
  saveHistory(state.bankHistory.filter(item=>item.id!==id));
  button.closest('.bc-saved').remove();
  if (state.bankResult?.id===id) openBank(null);
  else void refreshHistory();
}

function updateExport(box) {
  if (!box) return;
  const field = name=>box.querySelector('[name="'+name+'"]');
  const table = field('table').value;
  const format = field('format').value;
  const params = new URLSearchParams();
  for (const [name,enabled] of Object.entries({rows:format==='zip',scenario:table.startsWith('discounted_'),
    bucket:table.endsWith('cashflows')})) {
    const control = field(name);
    control.disabled = !enabled;
    control.parentElement.hidden = !enabled;
    if (enabled && control.value) params.set(name,control.value);
  }
  const deal = field('deal');
  const link = box.querySelector('a');
  const valid = deal.validity.valid && (!deal.value || BigInt.asIntN(64,BigInt(deal.value))===BigInt(deal.value));
  box.querySelector('small').textContent = valid ? '' : 'Введите целый ID в диапазоне int64.';
  if (!valid) return link.removeAttribute('href');
  if (deal.value) params.set('deal',deal.value);
  link.href = '/api/portfolio/'+box.dataset.exportId+'/'+table+'.'+format+(params.size?'?'+params:'');
}

studioScreen.addEventListener('input',event=>updateExport(event.target.closest('.bc-filters')));
studioScreen.addEventListener('change',event=>updateExport(event.target.closest('.bc-filters')));
studioScreen.addEventListener('keydown',event=>{
  if (event.key==='Escape') {
    const help = document.querySelector('.bc-guide[open]');
    if (help) { help.open=false; help.querySelector('summary').focus(); }
  }
});

function openBank(run) {
  ++bankRevision;
  state.portfolioTab = 'builder';
  state.bankResult = run;
  state.bankId = null;
  state.flowsOnly = false;
  state.bankError = '';
  state.bankIssues = [];
  history.replaceState(null, '', '#portfolio' + (run ? '?result=' + run.id : ''));
  render();
}

for (const event of ['dragover','dragleave','drop']) studioScreen.addEventListener(event, e => {
  const drop = e.target.closest('.bc-drop');
  if (!drop) return;
  e.preventDefault();
  drop.classList.toggle('dragging', event === 'dragover');
  if (event !== 'drop' || state.bankBusy) return;
  const input = drop.querySelector('input');
  if (e.dataTransfer.files.length !== 1) {
    document.getElementById('bank-feedback').textContent = 'Перетащите один CSV.';
    return;
  }
  input.files = e.dataTransfer.files;
  input.dispatchEvent(new Event('change', {bubbles:true}));
});

studioScreen.addEventListener('click', event => {
  const button = event.target.closest('.bank-calculator button');
  if (!button || state.bankBusy) return;
  const {bc,historyId,key,curve,side,paymentPage} = button.dataset;
  if (button.dataset.syntheticId) return void openSynthetic(button.dataset.syntheticId);
  if (button.dataset.removeRun) return void removeBankRun(button.dataset.removeRun,button);
  if (historyId) return openBank(state.bankHistory.find(item => item.id === historyId));
  if (bc === 'new') return openBank(null);
  if (bc === 'sample') {
    const input = document.getElementById('bankfile');
    const files = new DataTransfer();
    const sample = button.form.querySelector('a[download]');
    files.items.add(new File([decodeURIComponent(sample.href.split(',')[1])],sample.download,{type:'text/csv'}));
    input.files = files.files;
    input.dispatchEvent(new Event('change', {bubbles:true}));
    return;
  }
  if (bc === 'export') {
    const downloads = document.querySelector('#bank-results .bc-export');
    downloads.open = true;
    downloads.scrollIntoView({block:'center'});
    downloads.querySelector('summary').focus({preventScroll:true});
    return;
  }
  const q = state.bankQuery;
  if (key) Object.assign(q,{deal:key,tab:'detail',paymentPage:1});
  else if (bc === 'list') Object.assign(q,{deal:'',tab:bc});
  else if (bc) q.tab = bc;
  else if (curve) q.scenario = curve;
  else if (side) Object.assign(q,{side,tab:'list',page:1,search:''});
  else if (paymentPage) q.paymentPage = Number(paymentPage);
  else return;
  void showBank(paymentPage ? 'payment' : 'tab');
});

async function showBank(focus = '') {
  clearTimeout(bankSearch);
  const box = document.getElementById('bank-results');
  const id = new URLSearchParams(location.hash.split('?')[1]).get('result') || state.bankResult?.id;
  if (!box || state.bankBusy || !/^[a-f0-9]{32}$/.test(id)) return;
  const revision = ++bankRevision;
  if (state.bankId !== id) {
    state.bankId = id;
    state.bankQuery = bankDefaults();
  }
  const query = { ...state.bankQuery };
  box.setAttribute('aria-busy', 'true');
  try {
    const data = await api('/api/portfolio/' + id + '/preview', {body: query});
    if (revision !== bankRevision) return;
    const saved = state.bankHistory.find(item => item.id === id);
    const name = saved?.name || 'Расчёт ' + id.slice(0, 8);
    if (!saved) {
      const item = {id, name, count:data.count ?? data.ids.length, date:new Date().toLocaleDateString('ru-RU')};
      saveHistory([item, ...state.bankHistory]);
    }
    box.innerHTML = `<small>${esc(name)}</small>` + bankView(data, query, id);
    box.closest('.bank-calculator').querySelector('.bc-start').hidden = true;
    plotObserver?.disconnect();
    if (data.calculationStatus === 'rejected') return;
    updateExport(box.querySelector('.bc-filters'));
    if (focus === 'tab') {
      const tabs = box.querySelector('.bc-tabs');
      tabs.querySelector('[aria-pressed=true]').focus({preventScroll:true});
      if (tabs.getBoundingClientRect().top < 90 || matchMedia('(max-width: 700px)').matches) {
        tabs.scrollIntoView({block:'start'});
      }
    }
    if (focus === 'payment') box.querySelector('.bank-pager')?.scrollIntoView({block:'nearest'});
    for (const field of box.querySelectorAll('[data-col]')) field.onchange = () => {
      for (const cell of box.querySelectorAll('.bc-row > :nth-child('+(Number(field.dataset.col)+1)+')')) cell.hidden = !field.checked;
    };
    const ranking = box.querySelector('.econ-ranking');
    if (ranking) ranking.onclick = event => {
      const target = event.target.closest('[data-rank]');
      if (!target) return;
      for (const btn of ranking.querySelectorAll('[data-rank]')) btn.setAttribute('aria-pressed', btn === target);
      for (const panel of ranking.querySelectorAll('[data-ranking]')) panel.hidden = panel.dataset.ranking !== target.dataset.rank;
    };
    const gap = box.querySelector('.econ-gap');
    if (gap) {
      const selectBucket = event => {
        const target = event.target.closest('[data-gap]');
        if (!target) return;
        const key = target.dataset.gap;
        const drill = gap.querySelector('.econ-drill');
        if (key === 'close') gap.querySelector('button[aria-pressed=true]')?.focus();
        for (const el of gap.querySelectorAll('[data-gap]')) el.setAttribute('aria-pressed',el.dataset.gap === key);
        drill.innerHTML = gapDetail(data.liquidity[key]);
        if (key !== 'close') drill.scrollIntoView({block:'nearest'});
      };
      gap.onclick = selectBucket;
      gap.onkeydown = event => {
        if (event.target.matches('g[data-gap]') && ['Enter',' '].includes(event.key)) {
          event.preventDefault();
          selectBucket(event);
        }
      };
    }
    const card = box.querySelector('.pay-card');
    if (card && data.components) {
      const redraw = (quarterly, focus) => {
        const year = card.querySelector('[data-pay-year]').value;
        card.innerHTML = paymentChart(data.components, year, quarterly);
        card.querySelector(focus).focus({preventScroll:true});
      };
      card.onclick = event => {
        const button = event.target.closest('[data-period]');
        if (button) redraw(button.dataset.period === 'quarter', '[data-period][aria-pressed=true]');
      };
      card.onchange = () => redraw(card.querySelector('[data-period=quarter]').getAttribute('aria-pressed') === 'true', '[data-pay-year]');
    }
    const plot = box.querySelector('.bank-plot');
    if (plot) {
      const start = box.querySelector('[data-start]');
      const end = box.querySelector('[data-end]');
      const draw = () => {
        const months = data.months.filter(([m]) => m >= start.value && m <= end.value);
        plot.innerHTML = bankPlot({ ...data, months }, plot.clientWidth, Math.max(150, plot.clientHeight - 78));
      };
      start.onchange = () => { if (start.value > end.value) end.value = start.value; draw(); };
      end.onchange = () => { if (end.value < start.value) start.value = end.value; draw(); };
      box.querySelector('[data-reset]').onclick = () => {
        start.selectedIndex = 0;
        end.selectedIndex = end.options.length - 1;
        draw();
      };
      box.querySelector('[data-enlarge]').onclick = ({currentTarget}) => {
        const expanded = plot.classList.toggle('expanded');
        plot.style.removeProperty('height');
        currentTarget.textContent = expanded ? 'Свернуть' : 'Развернуть';
        currentTarget.setAttribute('aria-pressed', String(expanded));
      };
      plotObserver = new ResizeObserver(draw);
      plotObserver.observe(plot);
    }
    const search = box.querySelector('[data-deal-search]');
    if (search) search.oninput = () => {
      clearTimeout(bankSearch);
      if (data.page == null) {
        const rows = [...box.querySelectorAll('.bank-deal')];
        for (const row of rows) row.hidden = !row.dataset.key.includes(search.value.trim());
        box.querySelector('[data-no-deals]').hidden = rows.some(row => !row.hidden);
        return;
      }
      ++bankRevision;
      state.bankQuery.search = search.value.replace(/[^0-9-]/g, '').replace(/(?!^)-/g, '').slice(0, search.value.startsWith('-') ? 20 : 19);
      state.bankQuery.page = 1;
      bankSearch = setTimeout(() => { if (search.isConnected) void showBank('search'); }, 250);
    };
    if (focus === 'search' && search) {
      search.focus({preventScroll: true});
      search.setSelectionRange(search.value.length, search.value.length);
    }
    if (focus === 'page') box.querySelector('.bank-deals').scrollIntoView({block: 'nearest'});
    for (const button of box.querySelectorAll('[data-deal-page]')) button.onclick = () => {
      state.bankQuery.page = Number(button.dataset.dealPage);
      void showBank('page');
    };
  } catch (error) {
    if (revision === bankRevision) {
      box.innerHTML = `<p role="alert">${esc(error.message)}</p><button class="button" data-bc="new">Новый расчёт</button>`;
    }
  } finally {
    if (revision === bankRevision) box.removeAttribute('aria-busy');
  }
}

studioScreen.addEventListener('change', async ({target}) => {
  if (target.dataset.bank) {
    state.bankQuery[target.dataset.bank] = target.value;
    if (target.dataset.bank === 'side') state.bankQuery.page = 1;

    await showBank();
  }
  if (target.id === 'flows-only') state.flowsOnly = target.checked;
  if (target.id === 'bankfile') {
    document.getElementById('bank-results').hidden = Boolean(target.files.length);
    if (target.files.length) document.getElementById('demo-builder')?.removeAttribute('open');
    state.bankError = '';
    state.bankIssues = [];
    document.getElementById('bank-feedback').replaceChildren();
  }
});

const bankJobKey = 'spectrum-bank-job';

function savedBankJob() {
  try {
    const run = JSON.parse(sessionStorage.getItem(bankJobKey));
    if (/^[a-f0-9]{32}$/.test(run?.id) && Number.isFinite(run.started)) {
      const {id, started, flowsOnly, upload, name} = run;
      return {id, started, flowsOnly, upload, name};
    }
  } catch { /* Storage is optional. */ }
  return null;
}

function calculateBank(form) {
  if (state.bankBusy || state.generating) return;
  const file = form.elements.bankfile?.files[0];
  const upload = form.id === 'bank-upload';
  const flowsOnly = document.getElementById('flows-only').checked;
  return trackBank({ started: Date.now(), upload, flowsOnly, name: file?.name || state.workspace?.filename }, file);
}

async function trackBank(run, file) {
  ++bankRevision;
  state.bankBusy = true;
  state.bankIssues = [];
  state.bankError = '';
  state.bankResult = null;
  state.bankRun = run;
  run.phase = run.id ? 'validate' : 'upload';
  run.message = run.id ? 'Обновляем статус расчёта' : run.upload ? 'Загружаем CSV' : 'Открываем портфель';
  const update = () => {
    const feedback = document.getElementById('bank-feedback');
    if (feedback) feedback.innerHTML = bankProgress(run);
  };
  const timer = setInterval(() => {
    const clock = document.querySelector('[data-bank-time]');
    if (clock) clock.textContent = bankElapsed(run.started);
  }, 1000);
  if (state.route === 'portfolio') history.replaceState(null, '', '#portfolio');
  try {
    if (!run.id) {
      if (run.upload && !file?.size) throw new Error('Выберите CSV со сделками.');
      if (file?.size > state.bankLimit) throw new Error('CSV превышает лимит сервера в '+state.bankLimit+' байт.');
      render();
      const { flowsOnly, started, upload, name } = run;
      const response = upload ? await api('/api/portfolio?flowsOnly=' + flowsOnly, {file}) :
        await api('/api/portfolio', {body: { workspaceId: state.workspace.id, flowsOnly, background: true }});
      run.id = response.job;
      if (!run.id) throw new Error('Сервер не вернул номер расчёта.');
      try {
        sessionStorage.setItem(bankJobKey, JSON.stringify({id: run.id, flowsOnly, started, upload, name}));
      } catch { /* Polling still works with storage disabled. */ }
      run.phase = 'validate';
      run.message = 'Читаем CSV';
      update();
    }
    for (;;) {
      let job;
      try {
        job = await api('/api/job/' + run.id);
      } catch (error) {
        if (error.status === 404) throw new Error('Статус расчёта больше недоступен. Проверьте последние расчёты.');
        if (error.status && error.status < 500 && error.status !== 429) throw error;
        if (!run.reconnecting) {
          run.reconnecting = true;
          update();
        }
        await pause(2500);
        continue;
      }
      if (job.state === 'failed' && job.archive) {
        state.bankResult = {id: job.archive, count: 0, name: run.name};
        break;
      }
      if (job.state === 'failed') throw Object.assign(new Error(job.message), { issues: job.issues });
      if (job.state === 'ready') {
        state.bankResult = { ...job.portfolio, name: run.name };
        if (state.route === 'portfolio') history.replaceState(null, '', '#portfolio?result=' + job.portfolio.id);
        break;
      }
      if (job.phase && (run.reconnecting || run.phase !== job.phase || run.done !== job.done ||
          run.total !== job.total || run.message !== job.message)) {
        const {phase, message, done, total} = job;
        Object.assign(run, {phase, message, done, total, reconnecting: false});
        update();
      }
      await pause(600);
    }
    const result = state.bankResult;
    saveHistory([{...result,date:new Date().toLocaleDateString('ru-RU')},
      ...state.bankHistory.filter(item=>item.id!==result.id)]);
    if (state.route === 'portfolio') history.replaceState(null, '', '#portfolio?result=' + result.id);
  } catch (error) {
    state.bankError = error.message;
    state.bankIssues = error.issues ?? [];
  } finally {
    clearInterval(timer);
    try { sessionStorage.removeItem(bankJobKey); } catch { /* Storage is optional. */ }
    state.bankBusy = false;
    state.bankRun = null;
    if (state.route === 'portfolio') render();
  }
}

async function importCsv(form) {
  if (state.generating) return;
  const file = new FormData(form).get('csvfile');
  if (!file?.size) return;
  form.querySelector('[data-file-warning]').hidden = true;
  state.generating = true;
  syncBusy();
  if (state.pending) stopWaiting();
  mappingRequest?.abort();
  notice('Проверяем историю из CSV.');
  try {
    if (file.size > 6_000_000) throw new Error('Выберите CSV размером до 6 МБ.');
    const text = await file.text();
    if (!text.trim()) throw new Error('В файле нет данных. Выберите заполненный CSV.');
    swapWorkspace(await api('/api/import', { body: { filename: file.name, text } }));
    state.curveSelection = null;
    state.generating = false;
    notice('CSV загружен. Проверьте колонки и запустите анализ.');
    render();
  } catch (error) {
    importError(form, error.message);
  } finally {
    state.generating = false;
    syncBusy();
  }
}

async function importHistory(form) {
  if (state.generating) return;
  const values = new FormData(form);
  const file = values.get('history');
  if (!file?.size || file.size > 16_000_000) return importError(form, 'Выберите ZIP размером до 16 МБ.');
  form.querySelector('[data-file-warning]').hidden = true;
  const archive = async () => {
    const fileBytes = new Uint8Array(await file.arrayBuffer());
    const parts = [];
    for (let i = 0; i < fileBytes.length; i += 12_288) parts.push(btoa(String.fromCharCode(...fileBytes.subarray(i, i + 12_288))));
    return { archive: parts.join(''), provenance: values.has('bank') ? 'bank' : 'external' };
  };
  await launch('/api/import-history', archive, 'Проверяем историю из ZIP.', 'report', message => importError(form, message));
}

function importError(form, message) {
  if (!form.isConnected || form.closest('[hidden]')) return notice(message, 'error');
  notice('');
  const warning = form.querySelector('[data-file-warning]');
  warning.textContent = message;
  warning.hidden = false;
  const file = form.querySelector('input[type="file"]');
  file.setAttribute('aria-invalid', 'true');
  file.setAttribute('aria-describedby', file.id + '-selected ' + warning.id);
}

async function diagnostics() {
  const work = state.workspace;
  if (!work?.report?.analysisId) return false;
  const message = work.report.mode === 'valuation' ? 'Сверяем и раскладываем денежные потоки.' : 'Рассчитываем взаимодействия и форму эффектов.';
  return await launch('/api/diagnostics', { workspaceId: work.id, analysisId: work.report.analysisId }, message, 'diagnostics');
}

function stopWaiting(message = '') {
  explanationRequest?.abort();
  explanationRequest = null;
  if (message && state.pending?.question && !state.pending.regenerate && !state.question) {
    state.question = state.pending.question;
    const field = assistant.querySelector('#question');
    if (field) field.value = state.question;
  }
  state.pending = null;
  state.assistantMessage = message;
  refreshAnswer(message ? 'cancelled' : '');
}

function newDialogue() {
  state.allowExternal = false;
  state.turns = [];
  state.dialogId = null;
  state.answer = null;
  state.question = '';
  stopWaiting();
  const field = assistant.querySelector('#question');
  if (field) {
    field.value = '';
    field.focus({ preventScroll: true });
  }
  const body = assistant.querySelector('#assistant');
  if (body) body.scrollTop = 0;
}

function refreshAnswer(phase = '') {
  const host = assistant.querySelector('#answer');
  if (host) {
    const body = host.parentElement;
    const focused = document.activeElement;
    const details = [...host.querySelectorAll('details')].map((item) => [item.querySelector('summary').textContent, item.open]);
    const returnFocus = host.contains(focused) || phase === 'sent' && focused?.closest('.question-list');
    host.innerHTML = assistantConversation(state);
    for (const item of host.querySelectorAll('details')) {
      item.open ||= details.some(([label, open]) => open && label === item.querySelector('summary').textContent);
    }
    if (returnFocus) body.focus({ preventScroll: true });
    const current = phase === 'cancelled' ? host.querySelector('.assistant-notice') : [...host.querySelectorAll('.assistant-exchange')].at(-1);
    if (phase && current && assistant.open) {
      const top = current.getBoundingClientRect().top - body.getBoundingClientRect().top;
      if (top < 0 || top > 88) body.scrollTop += top - 12;
      current.dataset.enter = phase;
    }
  }
  refreshAssistant();
}

function syncAssistantButtons() {
  for (const control of assistant.querySelectorAll('#explain-form button[type="submit"], [data-action="prepare-summary"], [data-action="question"], [data-action="regenerate-answer"]')) {
    if (state.pending && control === document.activeElement) assistant.querySelector('#answer')?.parentElement.focus({ preventScroll: true });
    control.disabled = state.generating || Boolean(state.pending);
  }
}

function followResearch(progressId, controller) {
  let timer;
  let active = true;
  async function poll() {
    try {
      const { stage } = await api('/api/explain-progress/' + progressId, { signal: controller.signal });
      if (!active || explanationRequest !== controller || !state.pending) return;
      const label = researchStageLabel(stage);
      if (label && stage !== state.pending.stage) {
        state.pending.stage = stage;
        const text = assistant.querySelector('[data-research-stage]');
        if (text) text.textContent = label;
      }
    } catch {
      // The response can arrive even if the optional status endpoint is unavailable.
    }
    if (active && !controller.signal.aborted) timer = setTimeout(poll, 450);
  }
  timer = setTimeout(poll, 300);
  return () => {
    active = false;
    clearTimeout(timer);
  };
}

async function ask(form, summary = false, regenerate = false) {
  const context = state.assistantContext;
  if (!context || state.generating || state.pending) return;
  const values = new FormData(form);
  const prior = regenerate ? state.turns.at(-1) : null;
  if (regenerate && !prior) return;
  const question = summary ? '' : prior?.question ?? String(values.get('question') || '').trim();
  const parentId = prior ? prior.parentId : state.dialogId;
  if (!summary && !question) return;
  state.allowExternal = !deepSeekState(state.health, context.access) && values.has('allowExternal');
  if (!summary && !regenerate) {
    state.question = '';
    form.elements.question.value = '';
  }
  state.assistantMessage = '';
  const controller = new AbortController();
  explanationRequest = controller;
  state.pending = { question, summary, regenerate };
  refreshAnswer('sent');
  const progressId = Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, '0')).join('');
  const stopProgress = followResearch(progressId, controller);
  let answer;
  try {
    const { key, title, subtitle, reportLabel, access, ...scope } = context;
    const response = await api('/api/explain', { body: { ...scope, question, summary,
      dialogId: parentId, allowExternal: state.allowExternal && !(summary && access === 'restricted'),
      regenerate, progressId }, signal: controller.signal });
    if (controller.signal.aborted || state.assistantContext?.key !== key) return;
    if (response?.workspaceId !== scope.workspaceId || response.analysisId !== scope.analysisId || response.page !== scope.page) {
      throw new Error('Ответ относится к другому расчёту. Обновите отчёт и повторите вопрос.');
    }
    answer = response;
  } catch (error) {
    if (!controller.signal.aborted) answer = { error: error.message };
  } finally {
    stopProgress();
    if (!controller.signal.aborted && explanationRequest === controller) {
      if (answer) {
        if (regenerate && answer.error) state.assistantMessage = answer.error;
        else {
          state.answer = answer;
          if (summary) {
            if (!answer.error) state.summary = answer;
            else state.assistantMessage = answer.error;
          } else {
            if (!answer.error) state.dialogId = answer.dialogId;
            const turn = { question, answer, parentId };
            state.turns = [...(regenerate ? state.turns.slice(0, -1) : state.turns), turn];
          }
        }
      }
      state.pending = null;
      explanationRequest = null;
      refreshAnswer(answer ? 'reply' : '');
    }
  }
}

async function copyAnswer(index) {
  const turn = state.turns[index];
  if (!turn || turn.answer.error) return;
  const answer = turn.answer;
  const model = answer.presentation;
  const text = model ? [
    ...(model.brief && model.composition !== 'tool_investigation' ? model.paragraphs.slice(0, 1) : model.paragraphs),
    model.brief ? 'Разложение изменения ' + model.brief.title : '', ...model.breakdown.map(row => row.label + ' — ' + row.value),
    ...model.totals.map(row => row.label + ' — ' + row.value),
    ...(model.brief ? ['Главные факторы', ...model.brief.drivers, 'Вывод', model.brief.conclusion] : []),
    ...model.evidence, ...model.limits,
    ...(model.sources.length ? ['Источники данных', ...model.sources.map(ref => ref.title)] : []),
  ] : [answer.empty || '', ...(answer.facts ?? []).map(fact => fact.text)];
  try {
    await navigator.clipboard.writeText(text.filter(Boolean).join('\n\n'));
    if (state.turns[index] === turn) state.assistantMessage = 'Ответ скопирован.';
  } catch {
    if (state.turns[index] === turn) state.assistantMessage = 'Не удалось скопировать ответ.';
  }
  refreshAnswer();
}

function revealHoldingDate(strip) {
  const active = strip.querySelector('[aria-pressed=true]');
  if (!active || strip.scrollWidth <= strip.clientWidth) return;
  const cell = active.getBoundingClientRect();
  const frame = strip.getBoundingClientRect();
  // Move only the date strip. Changing the date in the ledger must not scroll the page.
  if (cell.left < frame.left) strip.scrollLeft += cell.left - frame.left;
  else if (cell.right > frame.right) strip.scrollLeft += cell.right - frame.right;
}
const periodObserver = new ResizeObserver(entries => {
  for (const { target, contentRect } of entries) {
    const columns = Math.max(1, Math.floor(contentRect.width / 136));
    target.style.setProperty('--period-size', 100 / columns + '%');
    revealHoldingDate(target);
  }
});

async function loadDeals() {
  const panel = document.querySelector('#deal-table');
  const summary = document.querySelector('#holding-overview');
  const work = state.workspace;
  if (!panel || !work?.periods?.length) return;
  dealRequest?.abort();
  const request = new AbortController();
  dealRequest = request;
  const serial = ++dealsRequest;
  const selected = document.querySelector('#portfolio-date').value;
  const holdings = document.querySelector('#portfolio-holdings');
  const loading = holdings.querySelector('[data-holdings-loading]');
  const dateChanged = holdings.dataset.date !== selected;
  const scroll = panel.querySelector('.table-wrap')?.scrollLeft;
  const expanded = summary.querySelector('details')?.open;
  if (dateChanged) {
    const date = work.periods.find(period => period.date === selected);
    holdings.querySelector('[data-holdings-date]').textContent = holdingsDateNote(date);
    for (const link of holdings.querySelectorAll('a[href^="/api/export/"]')) {
      const path = link.getAttribute('href');
      link.setAttribute('href', path.replace('/' + holdings.dataset.date + '/', '/' + selected + '/'));
    }
    holdings.querySelector('[data-holding-curves]').href = snapshotUrl(work, date);
    holdings.dataset.date = selected;
    summary.replaceChildren();
    syncDockContext();
  }
  loading.textContent = 'Загружаем сделки на ' + day(selected) + '…';
  loading.hidden = false;
  panel.inert = true;
  panel.setAttribute('aria-busy', 'true');
  if (dateChanged) panel.replaceChildren();
  const params = new URLSearchParams({ date: selected, q: state.dealQuery, sort: state.dealSort, page: state.dealPage });
  for (const [key, value] of Object.entries(state.dealFilters)) if (value) params.set(key, value);
  if (dateChanged || !summary.children.length) params.set('overview', '1');
  try {
    const data = await api('/api/deals/' + work.id + '?' + params, { signal: request.signal });
    if (panel.isConnected && serial === dealsRequest) {
      for (const select of document.querySelectorAll('[data-deal-filter]')) {
        const key = select.dataset.dealFilter;
        const label = value => key === 'side' ? ({ ASSET: 'Активы', LIABILITY: 'Обязательства' }[value] ?? value) : value;
        const values = [...new Set([...(data.facets?.[key] ?? []), ...(state.dealFilters[key] ? [state.dealFilters[key]] : [])])];
        select.innerHTML = '<option value="">Все</option>' + values.map(value =>
          `<option value="${esc(value)}" ${state.dealFilters[key] === value ? 'selected' : ''}>${esc(label(value))}</option>`).join('');
        select.disabled = !values.length;
      }
      state.dealPage = data.page;
      panel.innerHTML = dealTable(data);
      if (scroll) panel.querySelector('.table-wrap')?.scrollTo({ left: scroll });
      if (data.overview) {
        summary.innerHTML = holdingsOverview(data.overview, work.periods);
        if (expanded) summary.querySelector('details').open = true;
      }
    }
  } catch (error) {
    if (panel.isConnected && serial === dealsRequest && !request.signal.aborted) {
      panel.innerHTML = `<p class="status error" role="alert">${esc(error.message)}</p>
        <button type="button" class="button small" data-action="retry-deals">Повторить загрузку сделок</button>`;
    }
  } finally {
    if (panel.isConnected && serial === dealsRequest) {
      loading.hidden = true;
      panel.inert = false;
      panel.removeAttribute('aria-busy');
    }
  }
}

studioScreen.addEventListener('toggle', event => {
  if (event.target.id === 'calculation-deals' && event.target.open) void loadInstruments();
}, true);

async function loadInstruments(page = 1) {
  const form = studioScreen.querySelector('#deal-attribution-form');
  const results = studioScreen.querySelector('#deal-attribution-results');
  if (!form || !results) return;
  const work = state.workspace;
  const serial = ++instrumentRequest;
  if (state.balanceFilter) {
    form.elements.group.value = state.balanceFilter.group;
    form.elements.side.value = state.balanceFilter.side ?? '';
    form.elements.sort.value = state.balanceFilter.sort ?? 'change';
    state.balanceFilter = null;
  }
  const params = new URLSearchParams(new FormData(form));
  params.set('page', page);
  const restoreFocus = results.contains(document.activeElement);
  results.setAttribute('aria-busy', 'true');
  try {
    const data = await api(`/api/deal-attribution/${work.id}/${work.report.analysisId}?${params}`);
    if (serial !== instrumentRequest || !form.isConnected) return;
    results.innerHTML = instrumentResults(work, data);
    if (restoreFocus) results.querySelector('.instrument-pagination button:not(:disabled)')?.focus({ preventScroll: true });
  } catch (error) {
    if (serial === instrumentRequest && form.isConnected) {
      results.innerHTML = `<p class="status error" role="alert">${esc(error.message)}</p>`;
    }
  } finally {
    if (serial === instrumentRequest) results.removeAttribute('aria-busy');
  }
}

async function showFlows(id, source) {
  const work = state.workspace;
  const route = state.route;
  const serial = ++flowRequest;
  const date = source.dataset.date || document.querySelector('#portfolio-date')?.value;
  if (!date) return;
  source.closest('tr')?.setAttribute('data-inspected-deal', '');
  inspector.dataset.kind = 'deal';
  inspector.innerHTML = `<header class="drawer-head"><h2 id="inspector-title">Платежи по сделке № ${esc(id)}</h2>
    <form method="dialog"><button class="button small">Закрыть</button></form></header>
    <div class="drawer-body"><p class="note" role="status">Загружаем договорные платежи…</p></div>`;
  openPanel(inspector, source);
  try {
    const data = await api('/api/flows/' + work.id + '?' + new URLSearchParams({ id, date }));
    if (serial !== flowRequest || !inspector.open || state.route !== route || work !== state.workspace) return;
    const wasFocused = inspector.contains(document.activeElement);
    inspector.innerHTML = flowDialog(data, work);
    if (wasFocused) inspector.querySelector('button')?.focus({ preventScroll: true });
  } catch (error) {
    if (serial === flowRequest && inspector.open && state.route === route && work === state.workspace) {
      inspector.querySelector('.drawer-body').innerHTML = `<p class="status error" role="alert">${esc(error.message)}</p>`;
    }
  }
}

function fragment(html) {
  const view = document.createElement('template');
  view.innerHTML = html;
  return view.content;
}

function refreshMapping() {
  const next = fragment(dataPage(state));
  const setup = main.querySelector('#data-setup');
  const updated = next.querySelector('#data-setup');
  setup.querySelector('.panel-head').replaceWith(updated.querySelector('.panel-head'));
  main.querySelector('#data-quality .quality-grid').replaceWith(next.querySelector('.quality-grid'));
  const activeColumn = setup.contains(document.activeElement) ? document.activeElement.name : null;
  setup.querySelector('.mapping-step').replaceWith(updated.querySelector('.mapping-step'));
  if (activeColumn) setup.querySelector('[name="' + CSS.escape(activeColumn) + '"]')?.focus({ preventScroll: true });
  const features = setup.querySelector('.feature-list');
  const focused = features.contains(document.activeElement) ? document.activeElement.value : null;
  features.replaceChildren(...updated.querySelector('.feature-list').children);
  if (state.preview) features.closest('details').open = true;
  if (focused !== null) {
    const control = [...features.querySelectorAll('input')].find(input => input.value === focused);
    (control ?? features.closest('details').querySelector('summary')).focus({ preventScroll: true });
  }
  const buttons = updated.querySelectorAll('button');
  setup.querySelectorAll('button').forEach((button, index) => { button.disabled = buttons[index].disabled; });
}

function refreshScenarios(focus) {
  const next = fragment(scenarioPage(state));
  const previous = motionAllowed() ? captureCharts(studioScreen) : null;
  hideChartTooltip();
  for (const selector of ['.scope-meta', '[data-action="compare-scenario"]', '.scenario-values', '.scenario-worst', '.rate-panel .legend', '.rate-panel > a']) {
    main.querySelector(selector).replaceWith(next.querySelector(selector));
  }
  main.querySelector('#scenario-select').value = next.querySelector('#scenario-select').value;
  const currentChart = main.querySelector('.rate-panel figure');
  const nextChart = next.querySelector('.rate-panel figure');
  const compatible = currentChart.querySelector('svg').dataset.chartScope === nextChart.querySelector('svg').dataset.chartScope;
  updateChartPlot(currentChart, nextChart, compatible);
  const buttons = main.querySelectorAll('[data-action="scenario"]');
  const updates = next.querySelectorAll('[data-action="scenario"]');
  buttons.forEach((button, index) => {
    const update = updates[index];
    const pressed = update.getAttribute('aria-pressed');
    const selectionChanged = pressed !== button.getAttribute('aria-pressed');
    button.setAttribute('aria-pressed', pressed);
    if (!compatible) button.replaceChildren(...update.childNodes);
    if (selectionChanged && pressed === 'true' && motionAllowed()) {
      button.querySelector('strong').animate?.([{ opacity: .65 }, { opacity: 1 }], { duration: 160 });
    }
  });
  for (const details of main.querySelectorAll('[data-scenario-detail]')) {
    const incoming = next.querySelector('#' + details.id);
    const summary = details.querySelector('summary');
    const scroll = details.querySelector('.table-wrap')?.scrollLeft;
    for (const child of [...details.children]) if (child !== summary) child.remove();
    details.append(...[...incoming.children].filter(child => child.tagName !== 'SUMMARY'));
    if (scroll) details.querySelector('.table-wrap').scrollLeft = scroll;
  }
  if (previous) animateCharts(studioScreen, previous);
  restoreChartViews(studioScreen);
  main.querySelector(focus)?.focus({ preventScroll: true });
  syncDockContext();
}

function refreshEffect() {
  const next = fragment(analysisTab(state));
  const selected = main.querySelector('#effect-select');
  selected.value = next.querySelector('#effect-select').value;
  main.querySelector('#effects .note').textContent = next.querySelector('#effects .note').textContent;
  hideChartTooltip();
  main.querySelector('#effect-detail').replaceWith(next.querySelector('#effect-detail'));
  restoreChartViews(main.querySelector('#effect-detail'));
  syncDockContext();
}

function reveal(target) {
  if (!target) return;
  for (let item = target.closest('details'); item; item = item.parentElement?.closest('details')) item.open = true;
  const focus = target.matches('details') ? target.querySelector('summary') : target;
  if (focus.tabIndex < 0) focus.tabIndex = -1;
  focus.focus({ preventScroll: true });
  target.scrollIntoView({ block: 'start' });
}

function openFactSource(key, detail, date) {
  if (assistant.open && !dock.isDocked()) assistant.close();
  const contextual = {
    '#scenario-results': 'scenarios', '#scenario-buckets': 'scenarios',
    '#portfolio-holdings': 'portfolio', '#data-profile': 'data', '#data-setup': 'data',
    '#data-sources': 'data', '#curve-context': 'curves',
  }[key];
  if (contextual) {
    if (contextual === 'curves') {
      const work = state.workspace;
      const snapshot = work?.periods?.find(item => item.date === date);
      const target = state.route === 'curves' ? curveRoute()
        : snapshot && { reportDate: snapshot.date, runId: snapshot.runId, workspaceId: work.id };
      if (target) {
        const params = new URLSearchParams({ reportDate: target.reportDate });
        if (target.runId) params.set('runId', target.runId);
        if (target.workspaceId) params.set('workspaceId', target.workspaceId);
        if (Object.hasOwn(codes, detail)) params.set('scenario', detail);
        lastCurveHash = 'curves?' + params;
      }
      navigate('curves', () => reveal(curveScreen.shadowRoot?.querySelector('.results-panel') ?? curveScreen));
      return;
    }
    if (contextual === 'portfolio') {
      state.portfolioTab = 'holdings';
      if (date) state.portfolioDay = date;
    }
    if (contextual === 'scenarios') {
      if (detail) state.scenarioCode = detail;
      if (date) state.scenarioDay = date;
    }
    navigate(contextual, () => reveal(main.querySelector(key === '#data-profile' ? '#data-quality' : key)));
    return;
  }
  if (key === '#waterfall' && detail) {
    if (state.route !== 'analysis' || state.view === 'method') {
      state.view = 'overview';
      navigate('analysis', () => selectFactor(detail));
      return;
    }
    selectFactor(detail);
    return;
  }
  if (drawer.open) drawer.close();
  let source = key;
  if (key === '#structure-study') {
    const study = state.workspace.report.structureML;
    if (detail === 'benchmark') source = key = '#study-context';
    else if (detail === 'quality') source = '#study-mae';
    else if (detail === 'pairs') source = '#study-pairs';
    else if (detail?.startsWith('factor:')) {
      const field = detail.slice(7);
      if (study?.primaryKeys?.includes(field)) {
        state.studyMode = 'cash';
        source = '#contribution-' + CSS.escape(field);
      } else if (study?.local?.factors.some(item => item.key === field)) {
        key = '#study-context';
        source = '#study-factor-' + CSS.escape(field);
      }
    } else if (study?.primaryKeys?.includes(detail)) {
      state.effect = detail;
      source = '#effects';
    }
  }
  if (key === '#balance-detail') {
    if (detail === 'valuation') source = key = '#side-valuations';
    else if (/^means:(ASSET|LIABILITY)$/.test(detail)) source = '#balance-means-' + detail.slice(6);
    else if (/^events:(ASSET|LIABILITY)$/.test(detail)) source = '#balance-common-' + detail.slice(7);
  }
  if (key === '#analysis-methodology') {
    source = detail === 'models' ? '#method-models' : detail === 'aggregation' ? '#aggregation-detail' : '#method-formulas';
  }
  if (key === '#effects' && detail) state.effect = detail;
  if (key === '#interactions' && /^\d+$/.test(detail)) source = '#interaction-' + detail;
  const tab = { '#quality': 'quality', '#importance': 'importance', '#interactions': 'interactions',
    '#effects': 'effects', '#cash-details': 'contributions', '#side-valuations': 'contributions',
    '#deal-attribution': 'contributions', '#balance-detail': 'balance', '#structure-study': 'structure' }[key];
  if (tab && Object.hasOwn(reportTabs(state.workspace), tab)) state.tab = tab;
  const method = ['#analysis-methodology', '#valuation-detail', '#study-context', '#study-quality', '#study-support'].includes(key);
  state.view = key === '#waterfall' ? 'overview' : method ? 'method' : 'details';
  navigate('analysis', () => {
    if (key === '#deal-attribution' && detail) {
      const field = main.querySelector('#deal-attribution-form [name="q"]');
      if (field) field.value = detail;
    }
    const target = tab || method || key === '#waterfall' ? main.querySelector(source) : null;
    reveal(target ?? main.querySelector('#tab-body'));
  });
}

function action(element) {
  const { action: kind, key } = element.dataset;
  if (kind === 'retry-workspace') {
    element.disabled = true;
    element.textContent = 'Загружаем…';
    void start();
  }
  if (kind === 'retry-deals') void loadDeals();
  if (kind === 'reload-curves') location.reload();
  if (kind === 'factor') selectFactor(key, element);
  if (kind === 'waterfall-scale') {
    const host = element.closest('#bridge-chart');
    if (!host) return;
    state.zeroScale = !state.zeroScale;
    hideChartTooltip();
    host.innerHTML = analysisChart(state);
    host.querySelector('[data-action="waterfall-scale"]')?.focus({ preventScroll: true });
  }
  if (kind === 'analysis-chart') selectChart(key, element);
  if (kind === 'edit-parameters') openSettings(element);
  if (kind === 'open-assistant') openAssistant(null, null, element);
  if (kind === 'open-global-assistant') {
    if (assistant.open && !assistant.hasAttribute('data-closing')) requestClose(assistant);
    else openAssistant(null, currentCurveContext(), element, true);
  }
  if (kind === 'minimize-assistant') dock.minimize();
  if (kind === 'restore-assistant') { syncDockContext(); dock.open(assistantLauncher); }
  if (kind === 'deal-reset') {
    state.dealQuery = ''; state.dealFilters = {}; state.dealSort = 'principal'; state.dealPage = 0;
    document.querySelector('#deal-sort').value = state.dealSort;
    document.querySelector('#deal-search [name="query"]').value = '';
    for (const select of document.querySelectorAll('[data-deal-filter]')) select.value = '';
    void loadDeals();
  }
  if (kind === 'commands') openCommands(element);
  if (kind === 'service-status') navigate('data', () => reveal(main.querySelector('#data-services')));
  if (kind === 'change-mode') void changeReportMode(key);
  if (kind === 'new-dialogue') newDialogue();
  if (kind === 'copy-answer') void copyAnswer(Number(key));
  if (kind === 'regenerate-answer') void ask(assistant.querySelector('#explain-form'), false, true);
  if (kind === 'cancel-explanation') stopWaiting('Ожидание отменено.');
  if (kind === 'prepare-summary') void ask(assistant.querySelector('#explain-form'), true);
  if (kind === 'demo' && !state.workspace && !state.generating) {
    void launch('/api/run', { ...defaultPortfolio, curveSource: 'fixture', demoCurves: true },
      'Рассчитываем демонстрационный портфель на учебных кривых.', 'demo');
  }
  if (kind === 'overview' || kind === 'research' || kind === 'method') {
    state.view = kind === 'research' ? 'details' : kind;
    state.assistantFactor = null;
    navigate('analysis', undefined, { top: true });
  }
  if (kind === 'source-format') {
    if (element.getAttribute('aria-pressed') === 'true') return;
    state.sourceFormat = key;
    const importer = element.closest('.data-import');
    importer.querySelector('.upload-box').replaceWith(fragment(uploadBox(key)));
    syncBusy();
    for (const control of importer.querySelectorAll('[data-action="source-format"]')) {
      control.setAttribute('aria-pressed', String(control.dataset.key === key));
    }
    syncIndicators(importer);
  }
  if (kind === 'portfolio-tab') {
    if (element.getAttribute('aria-pressed') === 'true') return;
    state.portfolioTab = key;
    render();
    main.querySelector('[data-action="' + kind + '"][aria-pressed="true"]')?.focus({ preventScroll: true });
  }
  if (kind === 'edit-portfolio') {
    const field = document.querySelector('#generate-form').elements.namedItem(key);
    if (!field) return;
    const disclosure = field.closest('details');
    if (disclosure) disclosure.open = true;
    field.focus();
  }
  if (kind === 'new-run') {
    state.portfolioTab = 'builder';
    state.portfolioJob = state.generating ? state.portfolioJob : null;
    navigate('portfolio', openBuilder);
  }
  if (kind === 'retry-portfolio' && state.portfolioJob?.retrySettings) {
    void runPortfolio(state.portfolioJob.retrySettings);
  }
  if (kind === 'upload-history') {
    state.sourceFormat = 'zip';
    navigate('data');
  }
  if (kind === 'calculation-sources') {
    navigate('data', () => reveal(main.querySelector('#data-sources') ?? main.querySelector('#data-quality')));
  }
  if (kind === 'tab' && key !== state.tab) selectTab(key, true);
  if ((kind === 'scenario' || kind === 'scenario-worst') && element.getAttribute('aria-pressed') !== 'true') {
    state.scenarioCode = key;
    refreshScenarios(kind === 'scenario-worst' ? '.scenario-worst' : '[data-action="scenario"][aria-pressed="true"]');
  }
  if (kind === 'flow') void showFlows(key, element);
  if (kind === 'holding-date') {
    const date = main.querySelector('#portfolio-date');
    if (date && date.value !== key) {
      date.value = key;
      date.dispatchEvent(new Event('change', { bubbles: true }));
    }
  }
  if (kind === 'study-mode' && key !== state.studyMode) {
    state.studyMode = key;
    const factors = fragment(analysisTab(state)).querySelector('#study-factors');
    studioScreen.querySelector('#study-factors').replaceWith(factors);
    syncIndicators(factors);
    observeSwarm();
    factors.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
  }
  if (kind === 'instrument-page') void loadInstruments(Number(key));
  if (kind === 'balance-deals') {
    state.balanceFilter = { side: element.dataset.side, group: key, sort: element.dataset.sort };
    openFactSource('#deal-attribution');
  }
  if (kind === 'study') {
    const work = state.workspace;
    void launch('/api/diagnostics', { workspaceId: work.id, analysisId: work.report.analysisId, kind: 'structure' },
      'Проверяем историю портфеля.', 'structure');
  }
  if (kind === 'diagnostics') void diagnostics();
  if (kind === 'check-mapping') void checkMapping(element.form);
  if (kind === 'question') {
    if (state.pending) return;
    const form = document.querySelector('#explain-form');
    form.elements.question.value = key;
    form.requestSubmit();
  }
  if (kind === 'explain-factor') {
    const source = element.getBoundingClientRect();
    if (drawer.matches(':modal')) drawer.close();
    openAssistant({ key, label: element.dataset.label }, null, source);
    const form = assistant.querySelector('#explain-form');
    form.elements.question.value = 'Каков вклад выбранного компонента?';
    form.elements.question.focus({ preventScroll: true });
    form.requestSubmit();
  }
  if (kind === 'compare-scenario') {
    const source = element.getBoundingClientRect();
    const dates = state.workspace.periods.map((item) => item.date);
    const at = dates.indexOf(element.dataset.date);
    state.comparison = { mode: 'valuation', target: 'stress_delta', scenario: key,
      before: dates[Math.max(0, at - 1)], after: dates[Math.max(1, at)] };
    state.view = 'overview';
    navigate('analysis', () => openSettings(source));
  }
  if (kind === 'deal-page') {
    state.dealPage = Math.max(0, Number(key));
    void loadDeals();
  }
  if (kind === 'curve-revalue') void revaluePortfolio();
  if (kind === 'curve-clear') {
    state.curveSelection = null;
    render();
  }
  if (kind === 'fact-source') openFactSource(key, element.dataset.detail, element.dataset.date);
}

document.addEventListener('click', (event) => {
  const nav = event.target.closest('.workspace-nav [data-route]');
  if (nav && !event.metaKey && !event.ctrlKey && !event.altKey && !event.shiftKey && event.button === 0) {
    event.preventDefault();
    if (state.route !== nav.dataset.route) navigate(nav.dataset.route);
    return;
  }
  const element = event.target.closest('[data-action]');
  if (!element) return;
  if (['new-run', 'upload-history', 'overview', 'calculation-sources'].includes(element.dataset.action) && element.tagName === 'A') {
    if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    event.preventDefault();
  }
  action(element);
});
document.addEventListener('keydown', (event) => {
  if (event.target.matches('.swarm-point') && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
    const points = [...event.target.parentElement.children].sort((a, b) => a.dataset.shap - b.dataset.shap);
    const index = points.indexOf(event.target);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? points.length - 1
      : Math.max(0, Math.min(points.length - 1, index + (event.key === 'ArrowRight' ? 1 : -1)));
    event.preventDefault();
    event.target.tabIndex = -1;
    points[next].tabIndex = 0;
    points[next].focus();
    return;
  }
  const tab = event.target.closest('button[data-action="tab"]');
  if (tab && ['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
    const tabs = [...tab.parentElement.querySelectorAll('button[data-action="tab"]')];
    const index = tabs.indexOf(tab);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
      : (index + (event.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length;
    event.preventDefault();
    selectTab(tabs[next].dataset.key, true);
    return;
  }
  if (!['Enter', ' '].includes(event.key)) return;
  const control = event.target.closest('g[data-action]');
  if (!control) return;
  event.preventDefault();
  action(control);
});
document.addEventListener('submit', (event) => {
  const form = event.target;
  const handlers = {
    'generate-form': generate,
    'compare-form': analyze,
    'mapping-form': (form) => analyze(form, true),
    'bank-current': calculateBank,
    'bank-upload': calculateBank,
    'import-form': importCsv,
    'history-form': importHistory,
    'explain-form': ask,
    'deal-attribution-form': () => loadInstruments(),
    'deal-search': (form) => {
      const values = new FormData(form);
      state.dealQuery = String(values.get('query') || '').trim();
      state.dealFilters = Object.fromEntries(['side', 'payment_type', 'rate_type'].map(key => [key, String(values.get(key) || '')]));
      state.dealPage = 0;
      return loadDeals();
    },
  };
  if (!Object.hasOwn(handlers, form.id)) return;
  event.preventDefault();
  void handlers[form.id](form);
});
document.addEventListener('change', (event) => {
  const element = event.target;
  if (element.matches('#compare-form select, #mapping-form select')) element.form.elements.after.setCustomValidity('');
  if (element.id === 'report-with-summary') {
    for (const link of main.querySelectorAll('[data-report-download]')) {
      const url = new URL(link.href);
      url.searchParams.set('includeSummary', element.checked ? '1' : '0');
      link.href = url;
    }
  }
  if (element.type === 'file' && element.classList.contains('sr-only')) {
    const warning = element.closest('.file-field').querySelector('[data-file-warning]');
    warning.hidden = true;
    element.removeAttribute('aria-invalid');
    element.setAttribute('aria-describedby', element.id + '-selected');
    const file = element.files[0];
    const name = element.closest('.file-picker').querySelector('.file-name');
    name.textContent = file?.name || 'Файл не выбран';
    name.title = file?.name || '';
    element.form.querySelector('button[type="submit"]').disabled = !file?.size || state.generating;
    if (file && !file.size) importError(element.form, 'Файл пуст. Выберите файл с данными.');
  }
  if (element.id === 'factor-select') selectFactor(element.value);
  if (element.id === 'effect-select') {
    state.effect = element.value;
    refreshEffect();
  }
  if (element.id === 'scenario-date') {
    state.scenarioDay = element.value;
    refreshScenarios('#scenario-date');
  }
  if (element.id === 'scenario-select') {
    state.scenarioCode = element.value;
    refreshScenarios('#scenario-select');
  }
  if (element.id === 'deal-sort') {
    state.dealSort = element.value;
    state.dealPage = 0;
    void loadDeals();
  }
  if (element.form?.id === 'compare-form') {
    const rerender = ['target', 'aggregation'].includes(element.name);
    applyComparison(element.form, rerender);
    if (rerender) settings.querySelector('[name="' + element.name + '"]')?.focus({ preventScroll: true });
  }
  if (element.matches('[data-deal-filter]')) {
    state.dealFilters[element.dataset.dealFilter] = element.value;
    state.dealQuery = document.querySelector('#deal-search [name="query"]').value.trim();
    state.dealPage = 0;
    void loadDeals();
  }
  if (element.id === 'portfolio-date') {
    flowRequest++;
    if (inspector.open) inspector.close();
    state.portfolioDay = element.value;
    state.dealPage = 0;
    for (const control of main.querySelectorAll('[data-action="holding-date"]')) {
      control.setAttribute('aria-pressed', String(control.dataset.key === element.value));
    }
    revealHoldingDate(main.querySelector('.holdings-periods'));
    void loadDeals();
  }
  if (element.form?.id === 'mapping-form') {
    mappingRequest?.abort();
    const data = new FormData(element.form);
    state.preview = null;
    state.mapping = { ...Object.fromEntries(data), features: data.getAll('feature') };
    if (element.dataset.column) {
      if (element.dataset.column === 'dateColumn') {
        state.mapping.before = '';
        state.mapping.after = '';
      }
      refreshMapping();
    } else {
      document.querySelector('#mapping-verified').hidden = true;
    }
  }
});

studioScreen.addEventListener('dragover', (event) => {
  const picker = event.target.closest('.file-picker');
  if (!picker || !event.dataTransfer.types.includes('Files')) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = 'copy';
  picker.classList.add('is-dragging');
});
studioScreen.addEventListener('dragleave', (event) => {
  const picker = event.target.closest('.file-picker');
  if (picker && !picker.contains(event.relatedTarget)) picker.classList.remove('is-dragging');
});
studioScreen.addEventListener('drop', (event) => {
  const picker = event.target.closest('.file-picker');
  if (!picker || !event.dataTransfer.files.length) return;
  event.preventDefault();
  picker.classList.remove('is-dragging');
  const control = picker.querySelector('input[type="file"]');
  if (control.disabled) return;
  const extensions = control.accept.split(',').filter((value) => value.startsWith('.'));
  const files = event.dataTransfer.files;
  if (files.length !== 1 || !extensions.some((extension) => files[0].name.toLowerCase().endsWith(extension))) {
    control.value = '';
    control.dispatchEvent(new Event('change', { bubbles: true }));
    importError(control.form, 'Перетащите один файл. Допустимые форматы — ' + extensions.join(', ') + '.');
    return;
  }
  control.files = files;
  control.dispatchEvent(new Event('change', { bubbles: true }));
});

document.addEventListener('invalid', event => {
  if (event.target.form?.id !== 'generate-form') return;
  const details = event.target.closest('details');
  if (details) details.open = true;
}, true);

document.addEventListener('input', (event) => {
  const element = event.target;
  if (element.form?.id === 'generate-form') {
    for (const field of element.form.querySelectorAll('input:invalid')) field.setCustomValidity('');
    const draft = Object.fromEntries(new FormData(element.form));
    state.draft = draft;
    if (element.name === 'curveSource') {
      document.querySelector('#curve-note').textContent = portfolioCurveNote(draft.curveSource);
      const pinned = document.querySelector('#pinned-curve');
      if (pinned) pinned.hidden = draft.curveSource !== 'api';
    }
    if (['count', 'monthly', 'periods', 'valuationDate', 'liabilityShare', 'annuity', 'linear', 'bullet',
      'fixed', 'floating', 'termMin', 'termMax', 'termProfile'].includes(element.name)) {
      const preview = document.querySelector('#portfolio-preview');
      const next = fragment(portfolioPreview(draft));
      for (const selector of ['.portfolio-plan', '.distribution-list', '.portfolio-date-list']) {
        preview.querySelector(selector).replaceWith(next.querySelector(selector));
      }
      preview.querySelector('.portfolio-calendar > summary').replaceChildren(...next.querySelector('.portfolio-calendar > summary').childNodes);
    }
  }
  if (element.form?.id === 'explain-form') {
    if (element.name === 'question') {
      state.question = element.value;
    }
    if (element.name === 'allowExternal') {
      state.allowExternal = element.checked;
      refreshAssistant();
    }
  }
});

assistant.addEventListener('keydown', (event) => {
  if (event.target.id === 'question' && event.key === 'Enter' && (event.ctrlKey || event.metaKey)
      && !event.isComposing && !state.pending) {
    event.preventDefault();
    event.target.form.requestSubmit();
  }
});

document.addEventListener('spectrum-chart-period', ({ detail: { before, after, origin } }) => {
  const report = state.workspace?.report;
  if (!report || !report.timeline.some((item) => item.date === before)
    || !report.timeline.some((item) => item.date === after) || before >= after) return;
  state.comparison = { mode: report.mode, target: report.target, scenario: report.scenario, before, after };
  openSettings(origin);
});

new MutationObserver(() => {
  assistantLauncher.setAttribute('aria-expanded', String(assistant.open));
}).observe(assistant, { attributeFilter: ['open'] });

assistant.addEventListener('close', () => {
  if (!assistant.open && !dock.minimized() && state.pending) stopWaiting();
});
drawer.addEventListener('close', () => {
  if (!drawer.open) delete drawer.dataset.adjacent;
});

inspector.addEventListener('close', () => {
  if (inspector.open) return;
  flowRequest++;
  main.querySelector('[data-inspected-deal]')?.removeAttribute('data-inspected-deal');
  delete inspector.dataset.kind;
});

function fitIndicators() { syncIndicators(document, new Map(), false); }
new ResizeObserver(() => syncIndicators(navigation, new Map(), false)).observe(navigation.querySelector('.workspace-nav'));
window.addEventListener('resize', fitIndicators, { passive: true });
document.fonts.ready.then(fitIndicators);

function syncScrollEdge() {
  root.toggleAttribute('data-scroll-edge', window.scrollY > 8);
}
window.addEventListener('scroll', syncScrollEdge, { passive: true });
syncScrollEdge();

window.addEventListener('hashchange', () => {
  if (location.hash !== '#content') showLocation();
});

async function start() {
  state.route = routeName();
  try {
    swapWorkspace(await api('/api/workspace'));
    state.route = routeName();
    if (state.route === 'analysis') readAnalysisLocation();
    if (state.route === 'curves') lastCurveHash = location.hash.slice(1);
    displayedPage = pageKey();
    const job = rememberedJob();
    const bank = savedBankJob();
    if (bank && !job && !new URLSearchParams(location.hash.split('?')[1]).has('result')) {
      void trackBank(bank);
    }
    if (job) {
      state.generating = true;
      if (job.portfolioSettings) {
        state.draft = job.portfolioSettings;
        state.curveSelection = job.portfolioSettings.curveSelection ?? null;
      }
      void followJob(job.id, job.kind, job.portfolioSettings).finally(() => { state.generating = false; render(); });
    }
    render();
  } catch (error) {
    state.workspaceError = error.message;
    render();
  } finally {
    delete root.dataset.opening;
  }
  if (!healthTimer) watchServices();
}
function watchServices() {
  void updateHealth();
  healthTimer = window.setInterval(updateHealth, 30_000);
}
window.addEventListener('pagehide', () => { clearInterval(healthTimer); healthTimer = null; });
window.addEventListener('pageshow', event => { if (event.persisted && !healthTimer) watchServices(); });
void start();
