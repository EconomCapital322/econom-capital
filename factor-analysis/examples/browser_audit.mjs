/** Audit an already running, disposable Spectrum demo. Install Playwright and axe-core separately. */
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { setTimeout as pause } from 'node:timers/promises';

const require = createRequire(import.meta.url);
const engines = require(process.env.SPECTRUM_PLAYWRIGHT_MODULE || 'playwright');
const axe = process.env.SPECTRUM_AXE || require.resolve('axe-core/axe.min.js');
const origin = new URL(process.env.SPECTRUM_AUDIT_URL || 'http://127.0.0.1:8780');
assert.equal(origin.hostname, '127.0.0.1', 'Use a disposable local demo.');
const directory = resolve(process.env.SPECTRUM_AUDIT_OUTPUT || '.local/browser-audit');
const engine = process.env.SPECTRUM_BROWSER || 'chromium';
const sizes = [[2560, 1440], [1920, 1080], [1440, 900], [1280, 800], [1024, 768], [768, 1024], [390, 844], [320, 720]];
const schemes = ['light', 'dark'];
const tags = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'];
const button = (page, name) => page.getByRole('button', { name, exact: true });

await mkdir(directory, { recursive: true });
const browser = await engines[engine].launch({ executablePath: process.env.SPECTRUM_CHROME });
const report = { engine, version: browser.version(), sizes: [], views: {}, requestsBlocked: [],
  performance: {}, contrast: {} };

async function newContext(options) {
  const context = await browser.newContext({ locale: 'ru-RU', deviceScaleFactor: 1, bypassCSP: true, ...options });
  if (process.env.SPECTRUM_AUDIT_OFFLINE === '1') {
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin === origin.origin || !['http:', 'https:'].includes(url.protocol)) return route.continue();
      report.requestsBlocked.push(url.origin);
      return route.abort();
    });
  }
  return context;
}

async function start(context) {
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  await page.goto(origin.href);
  await page.locator('#waterfall').waitFor();
  await page.evaluate(() => document.fonts.ready);
  return page;
}

async function theme(page, colorScheme) {
  await page.emulateMedia({ colorScheme });
  await page.waitForFunction(value => document.documentElement.dataset.theme === value, colorScheme);
  // WebKit can paint the new text over the preceding theme's background.
  // Follow the page background. Firefox can suspend transitions on hidden controls.
  await page.waitForFunction(() => !document.documentElement.getAnimations().some(animation =>
    animation.playState === 'running' && animation.transitionProperty === 'background-color'));
}

async function axeCheck(page) {
  if (!await page.evaluate(() => Boolean(window.axe))) await page.addScriptTag({ path: axe });
  return page.evaluate(async rules => {
    const { violations, incomplete } = await window.axe.run({ runOnly: { type: 'tag', values: rules } });
    return {
      violations: violations.map(({ id, impact, nodes }) => ({ id, impact, targets: nodes.map(node => node.target) })),
      manual: incomplete.map(({ id, nodes }) => ({ id, targets: nodes.map(node => node.target) })),
    };
  }, tags);
}

async function contrast(page) {
  return page.evaluate(() => {
    const css = getComputedStyle(document.documentElement);
    const canvas = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
    const rgb = color => {
      canvas.clearRect(0, 0, 1, 1);
      canvas.fillStyle = color.trim();
      canvas.fillRect(0, 0, 1, 1);
      return Array.from(canvas.getImageData(0, 0, 1, 1).data, value => value / 255);
    };
    const token = name => rgb(css.getPropertyValue('--' + name));
    const luminance = ([r, g, b]) => [r, g, b].reduce((sum, value, index) => {
      const linear = value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4;
      return sum + linear * [.2126, .7152, .0722][index];
    }, 0);
    const ratio = (a, b) => {
      const x = luminance(a), y = luminance(b);
      return (Math.max(x, y) + .05) / (Math.min(x, y) + .05);
    };
    const base = token('canvas');
    const chart = document.querySelector('#bridge-chart svg.chart-waterfall .group-label');
    return { body: ratio(token('ink'), base), explanatory: ratio(token('muted-strong'), base),
      positive: ratio(token('positive'), base), negative: ratio(token('negative'), base),
      chartLabel: ratio(rgb(getComputedStyle(chart).fill), base),
      primaryAction: ratio(rgb('#fff'), token('accent-solid')) };
  });
}

async function layout(page) {
  return page.evaluate(() => {
    const { scrollWidth, clientWidth } = document.documentElement;
    const nav = document.querySelector('.workspace-nav');
    return { scrollWidth, clientWidth, navLinks: [...nav.querySelectorAll('a')].map(link => {
      const box = link.getBoundingClientRect();
      return { label: link.textContent.trim(), width: box.width, height: box.height,
        reachable: link.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2)) };
    }) };
  });
}

async function go(page, name) {
  await page.locator(`.workspace-nav [data-route="${name}"]`).click();
  await page.evaluate(() => window.scrollTo(0, 0));
}

async function performance(page) {
  const cdp = engine === 'chromium' ? await page.context().newCDPSession(page) : null;
  const cdpMetrics = async () => Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics
    .map(({ name, value }) => [name, value]));
  if (cdp) await cdp.send('Performance.enable');
  const trace = cdp && process.env.SPECTRUM_AUDIT_TRACE === '1';
  if (trace) {
    await cdp.send('Tracing.start', { transferMode: 'ReturnAsStream', streamCompression: 'gzip',
      traceConfig: { recordMode: 'recordUntilFull', traceBufferSizeInKb: 16384,
        includedCategories: ['devtools.timeline', 'disabled-by-default-devtools.timeline.frame', 'cc'] } });
  }
  const before = cdp && await cdpMetrics();
  await page.evaluate(() => {
    const marks = [], observers = [], entries = [];
    let id;
    const frame = time => { marks.push(time); id = requestAnimationFrame(frame); };
    id = requestAnimationFrame(frame);
    for (const type of ['longtask', 'long-animation-frame', 'event']) {
      if (!PerformanceObserver.supportedEntryTypes.includes(type)) continue;
      const observer = new PerformanceObserver(list => entries.push(...list.getEntries().map(
        ({ entryType, name, duration, startTime }) => ({ entryType, name, duration, startTime }))));
      observer.observe(type === 'event' ? { type, durationThreshold: 16 } : { type });
      observers.push(observer);
    }
    window.spectrumAuditFrames = () => {
      cancelAnimationFrame(id);
      observers.forEach(observer => observer.disconnect());
      return { marks, entries, supported: PerformanceObserver.supportedEntryTypes,
        memory: performance.memory?.usedJSHeapSize };
    };
  });
  const switcher = page.getByRole('group', { name: 'Вид графика' });
  for (let repeat = 0; repeat < 3; repeat++) {
    await button(page, 'Спектр AI').click();
    await pause(450);
    await page.keyboard.press('Escape');
    await pause(450);
    for (const name of ['Динамика', 'Вклады', 'Водопад']) {
      await button(switcher, name).click();
      if (repeat === 0) await page.screenshot({ path: join(directory, `transition-${name}.png`) });
      await pause(320);
    }
  }
  const { marks, ...measures } = await page.evaluate(() => window.spectrumAuditFrames());
  const intervals = marks.slice(1).map((mark, index) => mark - marks[index]).sort((a, b) => a - b);
  const after = cdp && await cdpMetrics();
  if (trace) {
    const complete = new Promise(resolve => cdp.once('Tracing.tracingComplete', resolve));
    await cdp.send('Tracing.end');
    const { stream, dataLossOccurred } = await complete;
    assert.ok(stream && !dataLossOccurred, 'The performance trace is incomplete.');
    const chunks = [];
    try {
      let chunk;
      do {
        chunk = await cdp.send('IO.read', { handle: stream });
        chunks.push(Buffer.from(chunk.data, chunk.base64Encoded ? 'base64' : 'utf8'));
      } while (!chunk.eof);
    } finally {
      await cdp.send('IO.close', { handle: stream });
    }
    await writeFile(join(directory, 'chromium-trace.json.gz'), Buffer.concat(chunks));
  }
  if (cdp) await cdp.detach();
  const cdpResult = after ? Object.fromEntries(['LayoutCount', 'RecalcStyleCount', 'LayoutDuration',
    'RecalcStyleDuration', 'ScriptDuration', 'TaskDuration', 'JSHeapUsedSize'].filter(key => key in after)
    .map(key => [key, after[key] - before[key]])) : null;
  return { ...measures, cdp: cdpResult, samples: intervals.length,
    fps: intervals.length * 1000 / (marks.at(-1) - marks[0]), p95Ms: intervals[Math.floor(intervals.length * .95)],
    maxMs: intervals.at(-1), over25Ms: intervals.filter(interval => interval > 25).length / intervals.length };
}

try {
  const grid = await newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
  const screen = await start(grid);
  for (const [width, height] of sizes) {
    await screen.setViewportSize({ width, height });
    for (const scheme of schemes) {
      await theme(screen, scheme);
      const metrics = await layout(screen);
      report.sizes.push({ width, height, scheme, ...metrics });
      if (width === 1440) report.contrast[scheme] = await contrast(screen);
      if ([320, 390, 1440].includes(width)) {
        await screen.screenshot({ path: join(directory, `overview-${width}-${scheme}.png`) });
      }
    }
  }
  await grid.close();

  const context = await newContext({ viewport: { width: 1440, height: 900 },
    ...(process.env.SPECTRUM_AUDIT_VIDEO === '1' ? { recordVideo: { dir: directory, size: { width: 1440, height: 900 } } } : {}) });
  const page = await start(context);
  const screens = async (label, check = true) => {
    report.views[label] = {};
    for (const scheme of schemes) {
      await theme(page, scheme);
      await page.screenshot({ path: join(directory, `${label}-${scheme}.png`), animations: 'disabled' });
      if (check) report.views[label][scheme] = await axeCheck(page);
    }
  };
  await theme(page, 'light');
  report.performance = await performance(page);
  await screens('01-waterfall');
  const charts = page.getByRole('group', { name: 'Вид графика' });
  await button(charts, 'Динамика').click();
  await screens('02-history', false);
  await button(charts, 'Вклады').click();
  await screens('03-contributions', false);
  await button(charts, 'Водопад').click();
  await button(page, 'Спектр AI').click();
  const assistant = page.getByRole('dialog', { name: 'Спектр AI', exact: true });
  await assistant.locator('.question-list button').first().click();
  await assistant.locator('.assistant-reply').first().waitFor();
  await screens('04-assistant');
  await page.keyboard.press('Escape');
  await assistant.waitFor({ state: 'hidden' });
  await go(page, 'scenarios');
  await screens('05-scenarios');
  await go(page, 'portfolio');
  await button(page, 'Конструктор').click();
  await screens('06-builder');
  await button(page, 'Состав портфеля').click();
  const deals = page.getByRole('table', { name: 'Найденные сделки' });
  await deals.waitFor();
  await screens('07-portfolio');
  await deals.getByRole('button').first().click();
  await page.locator('#inspector').getByRole('table').first().waitFor();
  await screens('08-deal');
  await page.keyboard.press('Escape');
  await page.locator('#inspector').waitFor({ state: 'hidden' });
  await go(page, 'data');
  await screens('09-data');
  const sources = page.locator('#data-sources');
  if (!await sources.evaluate(element => element.open)) await sources.locator(':scope > summary').click();
  await sources.getByRole('link', { name: 'Кривые', exact: true }).last().click();
  await page.locator('.curve-chart__plot').waitFor();
  await screens('10-curves');
  await context.close();
} finally {
  await writeFile(join(directory, 'audit.json'), JSON.stringify(report, null, 2));
  await browser.close();
}
