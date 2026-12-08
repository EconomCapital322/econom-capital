const root = document.documentElement;
const animations = new WeakMap();
const trajectories = new WeakMap();
const closing = new WeakMap();
const panelOrigins = new WeakMap();

export const motionAllowed = () => root.dataset.motion !== 'reduced' && !document.hidden;

const motionTokens = getComputedStyle(root);
const easing = motionTokens.getPropertyValue('--ease-ui');
const exitEasing = motionTokens.getPropertyValue('--ease-exit');
export const motionDuration = (name) => Number.parseFloat(motionTokens.getPropertyValue(name));
const settings = {
  indicator: { tempo: '--motion-navigation', damping: .86, frequency: 10.4 },
  panel: { tempo: '--motion-pane', damping: .9, frequency: 9.2 },
  content: { tempo: '--motion-tab', damping: .96, frequency: 9.6 },
};

function response(time, { damping, frequency }) {
  const rate = frequency * Math.sqrt(1 - damping ** 2);
  return 1 - Math.exp(-damping * frequency * time) *
    (Math.cos(rate * time) + damping * frequency / rate * Math.sin(rate * time));
}

function play(element, frames, options) {
  animations.get(element)?.cancel();
  if (!element?.animate || !motionAllowed()) return null;
  const animation = element.animate(frames, options);
  animations.set(element, animation);
  const forget = () => { if (animations.get(element) === animation) animations.delete(element); };
  animation.finished.then(forget, forget);
  return animation;
}

function spring(element, kind, frame) {
  if (!element?.animate || !motionAllowed()) return null;
  const profile = settings[kind];
  const end = response(1, profile);
  const frames = Array.from({ length: 25 }, (_, index) => {
    const time = index / 24;
    const progress = response(time, profile) / end;
    return { ...frame(progress, time), offset: time };
  });
  return play(element, frames, { duration: motionDuration(profile.tempo) });
}

function velocityOf(element) {
  const path = trajectories.get(element);
  if (!path || animations.get(element) !== path.animation || !Number.isFinite(path.animation.currentTime)) return {};
  const time = path.animation.currentTime;
  const first = Math.max(0, time - 4);
  const last = Math.min(path.duration, time + 4);
  if (last <= first) return {};
  const before = path.sample(first / path.duration);
  const after = path.sample(last / path.duration);
  return Object.fromEntries(Object.keys(before).map(key => [key, (after[key] - before[key]) / (last - first)]));
}

function move(element, kind, from, to, render, velocity = velocityOf(element)) {
  const { tempo, damping, frequency } = settings[kind];
  const duration = motionDuration(tempo);
  const decay = damping * frequency;
  const rate = frequency * Math.sqrt(1 - damping ** 2);
  const axes = Object.keys(from).map(key => {
    const distance = from[key] - to[key];
    const momentum = (velocity[key] ?? 0) * duration;
    return { key, distance, oscillation: (momentum + decay * distance) / rate };
  });
  const sample = time => {
    const cap = Math.max(0, (time - .82) / .18);
    const finish = 1 - cap * cap * (3 - 2 * cap);
    const amplitude = Math.exp(-decay * time) * finish;
    const cos = Math.cos(rate * time), sin = Math.sin(rate * time);
    return Object.fromEntries(axes.map(({ key, distance, oscillation }) =>
      [key, to[key] + amplitude * (distance * cos + oscillation * sin)]));
  };
  const frames = Array.from({ length: 25 }, (_, step) => render(step === 24 ? to : sample(step / 24)));
  const animation = play(element, frames, { duration });
  if (animation) trajectories.set(element, { animation, duration, sample });
  return animation;
}

const activeSelector = ':is([aria-current="page"], [aria-pressed="true"])';

export function captureIndicators(scope) {
  return new Map([...scope.querySelectorAll('[data-motion-track][data-indicator-ready]')]
    .map((track) => {
      const pill = track.firstElementChild;
      return [track.dataset.motionTrack, { rect: pill.getBoundingClientRect(), velocity: velocityOf(pill) }];
    }));
}

export function syncIndicators(scope, previous = new Map(), animate = true) {
  for (const track of scope.querySelectorAll('[data-motion-track]')) {
    const active = track.querySelector(activeSelector);
    if (!active || !active.offsetWidth) continue;
    const pill = track.firstElementChild;
    const snapshot = previous.get(track.dataset.motionTrack);
    const from = snapshot?.rect ??
      (track.hasAttribute('data-indicator-ready') ? pill.getBoundingClientRect() : null);
    const width = active.offsetWidth;
    const height = active.offsetHeight;
    const x = active.offsetLeft;
    const y = active.offsetTop;
    const transform = `translate(${x}px, ${y}px)`;
    const geometry = `${x}:${y}:${width}:${height}`;
    if (pill.dataset.geometry === geometry && !previous.has(track.dataset.motionTrack)) continue;
    const velocity = snapshot?.velocity ?? velocityOf(pill);
    animations.get(pill)?.cancel();
    Object.assign(pill.style, { width: `${width}px`, height: `${height}px`, transform });
    track.dataset.indicatorReady = '';
    pill.dataset.geometry = geometry;
    if (!animate || !from || !from.width || !motionAllowed()) continue;
    const to = pill.getBoundingClientRect();
    const dx = (from.left - to.left) * width / (to.width || width);
    const dy = (from.top - to.top) * height / (to.height || height);
    const w = from.width * width / (to.width || width);
    const h = from.height * height / (to.height || height);
    if (Math.abs(dx) + Math.abs(dy) + Math.abs(w - width) + Math.abs(h - height) < 1) continue;
    move(pill, 'indicator', { x: x + dx, y: y + dy, w, h }, { x, y, w: width, h: height },
      pose => ({ transform: `translate(${pose.x}px, ${pose.y}px) scale(${Math.max(.1, pose.w / width)}, ${Math.max(.1, pose.h / height)})` }), velocity);
  }
}

export function animateContent(element) {
  spring(element, 'content', (progress) => ({ transform: `translateY(${3 * (1 - progress)}px)`, opacity: Math.min(1, .86 + .14 * progress) }));
}

export function animatePage(screen, direction = 1) {
  // Moving the heading alone keeps the work area in the normal hit-testing layer.
  const heading = screen.shadowRoot?.querySelector('h1') ?? screen.querySelector('h1, .loading');
  if (heading) spring(heading, 'indicator', (progress) => ({
    transform: `translateX(${12 * direction * (1 - progress)}px) scale(${.986 + .014 * progress})`,
    transformOrigin: 'left center', opacity: Math.min(1, .85 + .15 * progress),
  }));
}

function panelPose(dialog) {
  const { transform, opacity } = getComputedStyle(dialog);
  const matrix = new DOMMatrixReadOnly(transform === 'none' ? undefined : transform);
  return { x: matrix.e, y: matrix.f, sx: matrix.a, sy: matrix.d, opacity: Number(opacity) };
}

function setPanelOrigin(dialog, source) {
  const anchor = source?.getBoundingClientRect?.() ?? source;
  if (!anchor?.width || !anchor.height) return;
  const frame = dialog.getBoundingClientRect();
  const anchorX = anchor.left + anchor.width / 2 - frame.left;
  const anchorY = anchor.top + anchor.height / 2 - frame.top;
  const originX = Math.max(12, Math.min(88, 100 * anchorX / frame.width));
  const originY = Math.max(12, Math.min(88, 100 * anchorY / frame.height));
  dialog.style.transformOrigin = `${originX}% ${originY}%`;
  panelOrigins.set(dialog, {
    x: Math.max(-28, Math.min(28, (anchorX - frame.width / 2) * .11)),
    y: Math.max(-24, Math.min(24, (anchorY - frame.height / 2) * .11)),
  });
}

function panelOffset(dialog) {
  if (dialog.dataset.presentation === 'docked') return { x: 0, y: 0, sx: 1, sy: 1, opacity: .94 };
  const side = dialog.matches('#factor-drawer, #assistant-drawer, #inspector[data-kind="deal"]');
  if (!side) return { ...(panelOrigins.get(dialog) ?? { x: 0, y: 8 }), sx: .96, sy: .975, opacity: .62 };
  const fullScreen = dialog.offsetWidth >= innerWidth - 1;
  const anchor = panelOrigins.get(dialog);
  return { x: fullScreen ? 0 : Math.max(12, anchor?.x ?? 24), y: fullScreen ? 14 : anchor?.y ?? 0,
    sx: fullScreen ? 1 : .98, sy: fullScreen ? 1 : .985, opacity: fullScreen ? 1 : .88 };
}

const restingPanel = { x: 0, y: 0, sx: 1, sy: 1, opacity: 1 };
const panelFrame = ({ x, y, sx, sy, opacity }) => ({
  transform: `translate3d(${x}px, ${y}px, 0) scale(${sx}, ${sy})`,
  opacity: Math.max(0, Math.min(1, opacity)),
});

function movePanel(dialog, from, to, { exit = false, velocity } = {}) {
  if (dialog.dataset.presentation === 'docked') {
    // The grid track moves the panel and clips it at the viewport edge.
    return play(dialog, [{ opacity: from.opacity }, { opacity: exit ? .94 : to.opacity }], {
      duration: motionDuration('--motion-dock'), easing: exitEasing, fill: exit ? 'forwards' : 'none',
    });
  }
  if (exit) {
    return play(dialog, [panelFrame(from), panelFrame(to)], {
      duration: motionDuration('--motion-exit'), easing: exitEasing, fill: 'forwards',
    });
  }
  return move(dialog, 'panel', from, to, panelFrame, velocity);
}

export function openPanel(dialog, source, { modal = true } = {}) {
  if (dialog.open) {
    if (closing.has(dialog)) {
      closing.delete(dialog);
      delete dialog.dataset.closing;
      movePanel(dialog, panelPose(dialog), restingPanel);
    }
    return;
  }
  // Native modal focus restoration follows the invoking control, including keyboard actions.
  if (modal && source?.focus && source !== document.activeElement) source.focus({ preventScroll: true });
  if (modal) dialog.showModal();
  else dialog.show();
  if (motionAllowed()) {
    setPanelOrigin(dialog, source);
    movePanel(dialog, panelOffset(dialog), restingPanel, { velocity: {} });
  }
}

export function requestClose(dialog, value) {
  if (!dialog.open || closing.has(dialog)) return;
  if (!motionAllowed() || !dialog.animate) {
    dialog.close(value);
    return;
  }
  dialog.dataset.closing = '';
  const start = panelPose(dialog);
  const end = { ...panelOffset(dialog), opacity: 0 };
  const animation = movePanel(dialog, start, end, { exit: true });
  closing.set(dialog, animation);
  const layout = dialog.dataset.presentation === 'docked'
    ? document.body.getAnimations().find(item => item.transitionProperty === 'grid-template-columns') : null;
  Promise.allSettled([animation.finished, layout?.finished]).then(([result]) => {
    if (closing.get(dialog) !== animation) return;
    closing.delete(dialog);
    if (result.status === 'fulfilled') {
      if (dialog.open) dialog.close(value);
      animation.cancel();
    } else {
      delete dialog.dataset.closing;
    }
  });
}

export function installPanels() {
  const dialogs = [...document.querySelectorAll('dialog')];
  function fitViewport() {
    const viewport = window.visualViewport;
    const height = viewport?.scale === 1 ? Math.min(innerHeight, viewport.height) : innerHeight;
    root.style.setProperty('--panel-viewport', Math.floor(height) + 'px');
  }
  window.addEventListener('resize', fitViewport, { passive: true });
  window.visualViewport?.addEventListener('resize', fitViewport, { passive: true });
  fitViewport();
  for (const dialog of dialogs) {
    dialog.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape' || event.defaultPrevented || dialog.matches(':modal')) return;
      event.preventDefault();
      requestClose(dialog);
    });
    dialog.addEventListener('cancel', (event) => {
      event.preventDefault();
      requestClose(dialog);
    });
    dialog.addEventListener('submit', (event) => {
      if (event.target.method !== 'dialog') return;
      event.preventDefault();
      requestClose(dialog, event.submitter?.value);
    });
    dialog.addEventListener('close', () => {
      if (dialog.open) return;
      animations.get(dialog)?.cancel();
      closing.delete(dialog);
      panelOrigins.delete(dialog);
      dialog.style.removeProperty('transform-origin');
      delete dialog.dataset.closing;
    });
  }
}

const chartSurface = '.waterfall-frame, .contribution-chart, .chart-scroll';

export function transitionChart(element, update, { crossfade = true, direction = 1 } = {}) {
  element.querySelector(':scope > .chart-echo')?.remove();
  const outgoing = crossfade && motionAllowed() ? element.querySelector(chartSurface) : null;
  const box = outgoing?.getBoundingClientRect();
  const bounds = outgoing && element.getBoundingClientRect();
  const echo = box?.width && box.height ? outgoing.cloneNode(true) : null;
  update();
  if (!crossfade || !motionAllowed()) return;
  const incoming = element.querySelector(chartSurface);
  if (echo && incoming) {
    echo.classList.add('chart-echo');
    echo.setAttribute('aria-hidden', 'true');
    echo.inert = true;
    for (const mark of echo.querySelectorAll('[data-morph-key], [data-crosshair], [data-chart-scope], [data-action]')) {
      for (const key of ['data-morph-key', 'data-crosshair', 'data-chart-scope', 'data-action']) mark.removeAttribute(key);
    }
    Object.assign(echo.style, { left: `${box.left - bounds.left}px`, top: `${box.top - bounds.top}px`,
      width: `${box.width}px`, height: `${box.height}px` });
    element.append(echo);
    const fade = play(echo, [{ opacity: 1 }, { opacity: 0, transform: `translateX(${-12 * direction}px) scale(.98)` }],
      { duration: motionDuration('--fast'), easing: 'ease-out', fill: 'forwards' });
    if (fade) fade.finished.then(() => echo.remove(), () => echo.remove());
    else echo.remove();
  }
  if (incoming) play(incoming, [
    { opacity: .56, transform: `translateX(${13 * direction}px) scale(.982)` },
    { opacity: 1, transform: 'none' },
  ], { duration: motionDuration('--motion-tab'), easing });
}

new MutationObserver(() => {
  if (motionAllowed()) return;
  for (const animation of document.getAnimations()) {
    if (animations.get(animation.effect?.target) === animation) animation.finish();
  }
}).observe(root, { attributeFilter: ['data-motion'] });
