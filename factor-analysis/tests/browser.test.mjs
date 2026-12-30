import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { once } from 'node:events';
import { mkdir, mkdtemp, readFile, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { setTimeout as delay } from 'node:timers/promises';

const engines = createRequire(import.meta.url)(process.env.SPECTRUM_PLAYWRIGHT_MODULE || 'playwright');
const engine = process.env.SPECTRUM_BROWSER || 'chromium';
assert.ok(['chromium', 'webkit', 'firefox'].includes(engine), 'Use chromium, webkit, or firefox for browser checks.');
const browserType = engines[engine];
const python = process.env.SPECTRUM_TEST_PYTHON || '../.venv/bin/python';
const screenshotDirectory = process.env.SPECTRUM_SCREENSHOTS;

async function waitForServer(server) {
  return await new Promise((resolve, reject) => {
    let stderr = '', stdout = '';
    const timeout = setTimeout(() => reject(new Error('Spectrum failed to start: ' + stderr)), 20_000);
    server.stdout.on('data', (data) => {
      stdout += data;
      const address = stdout.match(/http:\/\/127\.0\.0\.1:\d+/)?.[0];
      if (address) {
        clearTimeout(timeout);
        resolve(address);
      }
    });
    server.stderr.on('data', (data) => { stderr += data; });
    server.once('error', (error) => { clearTimeout(timeout); reject(error); });
    server.once('exit', (status) => { clearTimeout(timeout); reject(new Error(`Spectrum exited ${status}: ${stderr}`)); });
  });
}

async function record(page, name, selector, fullPage = true) {
  if (!screenshotDirectory) return;
  await mkdir(screenshotDirectory, { recursive: true });
  await page.evaluate(() => document.fonts.ready);
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const screenshot = { path: join(screenshotDirectory, name + '.png'), animations: 'disabled' };
  if (selector) await page.locator(selector).screenshot(screenshot);
  else {
    await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }));
    await page.screenshot({ ...screenshot, fullPage });
  }
}

async function recordThemes(page, name, selector, fullPage = true) {
  if (!screenshotDirectory) return;
  await record(page, name, selector, fullPage);
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  await record(page, name + '-dark', selector, fullPage);
  await page.emulateMedia({ colorScheme: 'light' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
}

async function openDealModel(page, target) {
  await page.locator('[data-route="data"]').click();
  const setup = page.locator('#data-setup');
  await setup.waitFor();
  if (!await setup.evaluate(element => element.open)) await setup.locator(':scope > summary').click();
  const form = page.locator('#mapping-form');
  if (target) await form.locator('[name=target]').selectOption(target);
  await form.locator('button[type=submit]').click();
}

async function noOverflow(page, viewports) {
  for (const [width, height] of viewports) {
    await page.setViewportSize({ width, height });
    const span = await page.evaluate(() => [document.documentElement.scrollWidth, innerWidth]);
    if (span[0] > span[1] + 1) {
      const overhang = await page.evaluate(() => [...document.body.querySelectorAll('*')]
        .filter((element) => !element.closest('.table-wrap, .chart-scroll, .icon-library') &&
          element.getBoundingClientRect().left + Math.max(element.getBoundingClientRect().width, element.scrollWidth) > innerWidth + 1)
        .slice(0, 14).map((element) => `${element.tagName}${element.id ? '#' + element.id : ''}.${element.getAttribute('class') ?? ''}(${element.clientWidth}/${element.scrollWidth})`));
      assert.fail(`layout overflow at ${width}: ${span}. ${overhang.join(', ')}`);
    }
    if (width <= 810) {
      const [brand, navigation] = await Promise.all([
        page.locator('.brand').boundingBox(),
        page.getByRole('navigation', { name: 'Разделы' }).boundingBox(),
      ]);
      assert.ok(brand && navigation, `missing mobile navigation at ${width}`);
      assert.ok(brand.x + brand.width <= navigation.x || brand.y + brand.height <= navigation.y,
        `overlapping navigation at ${width}`);
      if (width <= 600) {
        assert.ok(navigation.y >= height - 90 && navigation.y + navigation.height <= height,
          `navigation fits above the bottom edge at ${width}`);
        const reachable = await page.locator('.workspace-nav').evaluate(bar => {
          if (document.querySelector('dialog:modal, [role="dialog"][aria-modal="true"]')) return true;
          return [...bar.querySelectorAll('a')].every(link => {
            const rect = link.getBoundingClientRect();
            return rect.height >= 44 && link.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
          });
        });
        assert.ok(reachable, `all five sections are reachable at ${width}`);
      }
    }
  }
}

const cases = [[2560, 1440], [1920, 1080], [1440, 900], [1280, 800], [1024, 768], [768, 1024], [390, 844], [320, 720]];

async function waitForJob(page, origin, id) {
  const deadline = Date.now() + 40_000;
  while (Date.now() < deadline) {
    const response = await page.request.get(origin + '/api/job/' + id);
    assert.equal(response.status(), 200, await response.text());
    const job = await response.json();
    if (job.state !== 'running') return job;
    await delay(150);
  }
  throw new Error('Расчёт ' + id + ' остался в состоянии running');
}

test('workspace keeps report context and adapts panels to motion and display preferences', { timeout: process.platform === 'win32' ? 90_000 : 45_000 }, async () => {
  const data = await mkdtemp(join(tmpdir(), 'spectrum-workspace-'));
  const server = spawn(python, ['-m', 'examples.serve_demo', '--port', '0', '--data-dir', data], {
    env: { ...process.env, DEEPSEEK_API_KEY: '' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let browser;
  try {
    const origin = await waitForServer(server);
    browser = await browserType.launch({ headless: true, executablePath: process.env.SPECTRUM_CHROME || undefined });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
    await page.goto(origin);
    await page.locator('#waterfall').waitFor();
    assert.equal(await page.locator('html').getAttribute('data-motion'), 'reduced');

    const navigation = page.getByRole('navigation', { name: 'Разделы' });
    for (const [width, height, names] of [
      [390, 844, ['Анализ', 'Сценарии', 'Портфель', 'Данные', 'Кривые']],
      [1440, 900, ['Факторный анализ', 'Стресс-сценарии', 'Портфель', 'Данные и источники', 'Кривые']],
    ]) {
      await page.setViewportSize({ width, height });
      for (const name of names) {
        const link = navigation.getByRole('link', { name, exact: true });
        assert.equal(await link.count(), 1, name);
        assert.equal((await link.innerText()).trim(), name);
      }
    }
    assert.equal(await page.getByRole('link', { name: 'Т1 Спектр Econom Capital · К обзору', exact: true }).count(), 1);
    assert.equal(await page.locator('[data-action="commands"]').count(), 0, 'the header has no search button');
    await page.keyboard.press('Control+k');
    const commands = page.getByRole('combobox', { name: 'Поиск действий' });
    await commands.fill('Непрозрачные панели');
    await commands.press('Enter');
    assert.equal(await page.locator('html').getAttribute('data-transparency'), 'reduced');
    for (let reload = 0; reload < 3; reload++) {
      await page.reload();
      await page.locator('#waterfall').waitFor();
      assert.equal(await page.locator('.workspace-nav').evaluate(element => getComputedStyle(element).backdropFilter), 'none');
    }

    const launcher = page.getByRole('button', { name: 'Спектр AI', exact: true });
    const assistant = page.getByRole('dialog', { name: 'Спектр AI', exact: true });
    await launcher.click();
    await assistant.getByRole('textbox', { name: 'Вопрос по расчёту' }).waitFor();
    assert.equal(await launcher.getAttribute('aria-expanded'), 'true');
    const [composer, nav] = await Promise.all([
      assistant.locator('.assistant-composer').boundingBox(),
      page.locator('.navigation-shell').boundingBox(),
    ]);
    assert.ok(composer && nav && composer.y > nav.y + nav.height && composer.y + composer.height <= 900,
      'The docked composer stays inside the viewport below navigation.');
    assert.equal(await assistant.evaluate(element => element.getAnimations().length), 0);
    const [chart, drivers] = await Promise.all([
      page.locator('#bridge-chart').boundingBox(),
      page.locator('.driver-overview').boundingBox(),
    ]);
    assert.ok(chart && drivers && chart.x + chart.width <= drivers.x && drivers.y < chart.y + chart.height,
      'At 1440 px the leading contributions remain beside the chart with the AI dock open.');
    assert.equal(await page.locator('.driver-links').count(), 0, 'The overview does not repeat the contribution ledger.');
    assert.ok(await page.locator('.driver-reading').evaluate(el => el.clientWidth >= 120 && el.scrollWidth <= el.clientWidth));

    const allSectionsReachable = await page.getByRole('navigation', { name: 'Разделы' }).getByRole('link').evaluateAll(links =>
      links.every(link => {
        const rect = link.getBoundingClientRect();
        return link.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
      }));
    assert.ok(allSectionsReachable, 'The assistant leaves every navigation control available.');
    await launcher.click();
    await assistant.waitFor({ state: 'hidden' });

    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await page.waitForFunction(() => document.documentElement.dataset.motion === 'full');
    await launcher.click();
    await page.waitForFunction(() => !document.body.getAnimations().some(item => item.transitionProperty === 'grid-template-columns'));
    assert.equal(await page.locator('#waterfall .chart-waterfall').isVisible(), true,
      'Docking at desktop width leaves the waterfall in its regular orientation.');
    const collapse = await assistant.evaluate(dialog => {
      const workspace = document.querySelector('.workspace');
      const start = workspace.getBoundingClientRect().width;
      dialog.querySelector('.drawer-head form button').click();
      const layout = document.body.getAnimations().find(item => item.transitionProperty === 'grid-template-columns');
      if (!layout) return null;
      layout.pause();
      layout.currentTime = layout.effect.getComputedTiming().duration / 2;
      const report = workspace.getBoundingClientRect();
      const gap = dialog.getBoundingClientRect().left - report.right;
      const open = dialog.open;
      const scrollWidth = document.documentElement.scrollWidth;
      const launcher = document.querySelector('[data-action="open-global-assistant"]');
      launcher.click();
      const reversed = workspace.getBoundingClientRect().width;
      return { start, mid: report.width, end: innerWidth, gap, open, reversed, scrollWidth };
    });
    assert.ok(collapse?.open && collapse.mid > collapse.start + 1 && collapse.mid < collapse.end - 1,
      'Closing the assistant keeps the panel present while the report regains width.');
    assert.ok(Math.abs(collapse.gap) <= 1, 'The assistant edge follows the report as it reflows.');
    assert.ok(collapse.scrollWidth <= collapse.end + 1, 'Moving the assistant leaves the document width unchanged.');
    assert.ok(Math.abs(collapse.reversed - collapse.mid) <= 1, 'Reopening reverses the transition from its current width.');
    await launcher.click();
    await assistant.waitFor({ state: 'hidden' });
    await page.emulateMedia({ reducedMotion: 'reduce' });

    await page.getByRole('button', { name: 'Подробный анализ', exact: true }).click();
    assert.equal(await page.locator('#analysis-methodology').count(), 0);
    const means = page.locator('#balance-means-ASSET');
    await means.locator(':scope > summary').click();
    const position = await page.evaluate(() => {
      window.scrollTo(0, 340);
      return window.scrollY;
    });
    assert.ok(position > 0);
    await page.waitForFunction(() => document.documentElement.hasAttribute('data-scroll-edge'));
    const scenarioLink = navigation.getByRole('link', { name: 'Стресс-сценарии', exact: true });
    const bounds = await scenarioLink.boundingBox();
    assert.ok(bounds && bounds.y >= 0);
    // Click at the visible sticky position without a scroll-to-element action.
    await page.mouse.click(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2);
    await navigation.getByRole('link', { name: 'Факторный анализ', exact: true }).click();
    assert.match(page.url(), /#analysis\?view=details&tab=balance$/);
    assert.ok(await means.evaluate(element => element.open));
    await page.waitForFunction(top => Math.abs(window.scrollY - top) <= 2, position, { timeout: 5000 });

    await navigation.getByRole('link', { name: 'Портфель', exact: true }).click();
    await page.locator('#demo-builder > summary').click();
    await page.locator('[data-action=portfolio-tab][data-key=holdings]').click();
    const deals = page.locator('#deal-table .table-wrap');
    await deals.getByRole('columnheader', { name: 'Остаток', exact: false }).waitFor();
    const geometry = await deals.evaluate(region => {
      const header = region.querySelector('thead th');
      region.scrollTop = 90;
      return { scroll: region.scrollTop, offset: header.getBoundingClientRect().top - region.getBoundingClientRect().top };
    });
    assert.ok(geometry.scroll > 0 && geometry.offset >= 0 && geometry.offset < 3,
      'The portfolio header remains in its viewport when the rows scroll.');
  } finally {
    await browser?.close();
    if (server.exitCode === null && server.signalCode === null) {
      server.kill();
      await once(server, 'exit');
    }
    await rm(data, { recursive: true, force: true });
  }
});

test('portfolio, valuation, stress, CSV and ZIP analysis, exports, and responsive navigation', { timeout: 150_000 }, async () => {
  const data = await mkdtemp(join(tmpdir(), 'spectrum-browser-'));
  const server = spawn(python, ['-m', 'service.server', '--port', '0'], {
    env: { ...process.env, SPECTRUM_DATA_DIR: data, SPECTRUM_CURVES_DIR: join(data, 'curves-cache'),
      SPECTRUM_LLM_ENABLED: '0', DEEPSEEK_API_KEY: '', SPECTRUM_CURVES_URL: 'http://127.0.0.1:1' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let browser;
  try {
    const origin = await waitForServer(server);
    browser = await browserType.launch({ headless: true, executablePath: process.env.SPECTRUM_CHROME || undefined });
    const brandPage = await browser.newPage({ viewport: { width: 390, height: 844 } });
    await brandPage.route('**/spectrum.svg', (route) => route.fulfill({ status: 404 }));
    let releaseWorkspace;
    const startupPending = new Promise(resolve => { releaseWorkspace = resolve; });
    await brandPage.route('**/api/workspace', async route => { await startupPending; await route.continue(); });
    try {
      await brandPage.goto(origin);
      await brandPage.waitForFunction(() => document.documentElement.hasAttribute('data-opening') &&
        document.querySelector('.brand-title')?.textContent.includes('Econom Capital'));
    } finally {
      releaseWorkspace();
    }
    await brandPage.getByRole('heading', { name: 'Подготовьте историю портфеля' }).waitFor();
    assert.equal(await brandPage.locator('html').getAttribute('data-opening'), null);
    const renderedMark = await brandPage.locator('.partner-mark').evaluate((mark) => mark.naturalWidth > 0);
    assert.ok(renderedMark, 'The T1 mark is visible without the retired Spectrum logo.');
    await brandPage.evaluate(() => document.fonts.ready);
    const mobileAction = brandPage.getByRole('link', { name: 'Портфель', exact: true });
    await mobileAction.evaluate((control) => { control.style.fontSize = '16px'; });
    await noOverflow(brandPage, [[390, 844], [320, 720]]);
    await mobileAction.click();
    await brandPage.locator('#demo-builder:not([open]) > summary').click();
    await brandPage.getByRole('heading', { name: 'Размер и период', exact: true }).waitFor();
    await brandPage.close();

    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
    page.setDefaultTimeout(9_000);
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('console', (message) => { if (message.type() === 'error') errors.push(message.text()); });
    await page.goto(origin);
    await page.getByRole('heading', { name: 'Подготовьте историю портфеля' }).waitFor();
    await recordThemes(page, '00-empty-workspace');
    const themeToggle = page.locator('[data-action="toggle-theme"]');
    const initialTheme = await page.locator('html').getAttribute('data-theme');
    const alternateTheme = initialTheme === 'dark' ? 'light' : 'dark';
    await themeToggle.click();
    assert.equal(await page.locator('html').getAttribute('data-theme'), alternateTheme);
    assert.equal(await page.locator('#appearance-dialog').count(), 0);
    await page.reload();
    await page.getByRole('heading', { name: 'Подготовьте историю портфеля' }).waitFor();
    assert.equal(await page.locator('html').getAttribute('data-theme'), alternateTheme);
    await themeToggle.click();
    assert.equal(await page.locator('html').getAttribute('data-theme'), initialTheme);
    const nextThemeName = initialTheme === 'dark' ? 'Включить светлую тему' : 'Включить тёмную тему';
    assert.equal(await themeToggle.getAttribute('aria-label'), nextThemeName);
    await page.keyboard.press('Control+k');
    const themeSearch = page.locator('#command-palette').getByRole('combobox');
    await themeSearch.fill('Системная тема');
    await themeSearch.press('Enter');
    await page.locator('#command-palette').waitFor({ state: 'hidden' });
    await page.keyboard.press('Control+k');
    const commands = page.locator('#command-palette');
    const search = commands.getByRole('combobox');
    await search.fill('параметры');
    const restoredQuery = await commands.evaluate((dialog) => {
      const shortcut = () => dialog.querySelector('input').dispatchEvent(new KeyboardEvent('keydown', {
        key: 'k', code: 'KeyK', ctrlKey: true, bubbles: true,
      }));
      shortcut();
      const closing = dialog.hasAttribute('data-closing');
      shortcut();
      return { closing, open: dialog.open && !dialog.hasAttribute('data-closing'), value: dialog.querySelector('input').value };
    });
    assert.deepEqual(restoredQuery, { closing: true, open: true, value: 'параметры' });
    await search.press('Escape');
    await commands.waitFor({ state: 'hidden' });
    await page.keyboard.press('Control+k');
    await search.fill('пустой поиск');
    await commands.getByText('Действия не найдены.').waitFor();
    await search.fill('плотность');
    assert.equal(await commands.getByRole('option').count(), 2);
    await search.press('ArrowDown');
    await search.press('Enter');
    await commands.waitFor({ state: 'hidden' });
    assert.equal(await page.locator('html').getAttribute('data-density'), 'comfortable');
    const navigation = page.getByRole('navigation', { name: 'Разделы' });
    assert.equal(await navigation.getByRole('link').count(), 5);
    const [navBox, brandBox] = await Promise.all([navigation.boundingBox(), page.locator('.brand').boundingBox()]);
    assert.ok(navBox.x >= brandBox.x + brandBox.width || navBox.y >= brandBox.y + brandBox.height,
      'The horizontal navigation does not overlap the Economic Capital wordmark.');
    await page.getByRole('link', { name: 'Создать тестовый портфель' }).click();
    await page.getByRole('link', { name: 'Загрузить снимки ZIP' }).click();
    await page.getByLabel('Архив снимков').waitFor({ state: 'attached' });
    assert.equal(await page.getByRole('button', { name: 'Загрузить ZIP' }).isDisabled(), true);
    await page.getByRole('link', { name: 'Портфель', exact: true }).click();
    await page.locator('#demo-builder[open]').waitFor();
    await page.getByLabel('Источник кривых').selectOption('fixture');
    await page.getByLabel('Сделок на старте', { exact: true }).fill('80');
    await page.getByLabel('Число отчётных дат').fill('8');
    await page.getByLabel('Новых сделок в месяц').fill('8');
    assert.equal(await page.locator('.portfolio-plan strong').textContent(), '136');
    const preview = page.locator('#portfolio-preview');
    await preview.getByRole('button', { name: /^Обязательства/ }).click();
    assert.equal(await page.getByLabel('Доля обязательств, %').evaluate(input => document.activeElement === input), true);
    await page.getByLabel('Доля обязательств, %').fill('25');
    await preview.getByText('25%', { exact: true }).waitFor();
    await page.getByLabel('Доля обязательств, %').fill('0');
    await preview.getByRole('button', { name: /^Плавающая/ }).click();
    assert.equal(await page.getByLabel('Плавающая ставка, %').evaluate(input => document.activeElement === input), true);
    const calendar = preview.locator('.portfolio-calendar');
    await calendar.locator('summary').click();
    assert.equal(await calendar.locator('time').count(), 8);
    await page.getByLabel('Новых сделок в месяц').fill('9');
    assert.ok(await calendar.evaluate(details => details.open));
    assert.equal(await calendar.locator('li').last().locator('b').textContent(), '9');
    await page.getByLabel('Новых сделок в месяц').fill('8');
    const previewDates = await calendar.locator('time').evaluateAll(nodes => nodes.map(node => node.dateTime));
    await calendar.locator('summary').click();
    await page.getByText('Дополнительные параметры сделок', { exact: true }).click();
    await noOverflow(page, cases);
    await page.setViewportSize({ width: 1440, height: 900 });
    await recordThemes(page, '03-portfolio');
    await page.getByRole('button', { name: 'Создать тестовый портфель' }).click();
    await page.getByRole('heading', { name: 'Расчёт завершён', exact: true }).waitFor({ timeout: 40_000 });
    await page.getByRole('heading', { name: 'Состав портфеля', exact: true }).waitFor();
    await page.locator('#holding-overview').getByText(/^Активы ·/).waitFor();
    const holdings = page.locator('#portfolio-holdings');
    const holdingDate = holdings.locator('#portfolio-date');
    assert.deepEqual(await holdingDate.locator('option').evaluateAll(options => options.map(option => option.value)), previewDates);
    const latestDate = await holdingDate.inputValue();
    const geometry = await holdings.locator('#deal-search').evaluate(form => {
      const date = form.querySelector('#portfolio-date').getBoundingClientRect();
      const id = form.querySelector('[name="query"]').getBoundingClientRect();
      return { sameHeight: Math.abs(date.height - id.height) < 1, aligned: Math.abs(date.top - id.top) < 1 };
    });
    assert.deepEqual(geometry, { sameHeight: true, aligned: true });
    const paymentFilter = holdings.getByLabel('Схема платежей', { exact: true });
    await paymentFilter.locator('option').nth(1).waitFor({ state: 'attached' });
    const payment = await paymentFilter.locator('option').nth(1).getAttribute('value');
    const filterReply = page.waitForResponse(reply => reply.url().includes('/api/deals/') && new URL(reply.url()).searchParams.get('payment_type') === payment);
    await paymentFilter.selectOption(payment);
    const filtered = await (await filterReply).json();
    assert.ok(filtered.rows.length && filtered.rows.every(row => row.payment_type === payment));
    const rateFilter = holdings.getByLabel('Тип ставки', { exact: true });
    const rate = await rateFilter.locator('option').nth(1).getAttribute('value');
    const combinedReply = page.waitForResponse(reply => reply.url().includes('/api/deals/') && new URL(reply.url()).searchParams.get('rate_type') === rate);
    await rateFilter.selectOption(rate);
    const combined = await (await combinedReply).json();
    assert.ok(combined.rows.length && combined.rows.every(row => row.payment_type === payment && row.rate_type === rate));
    assert.ok(combined.size <= filtered.size);
    const holdingOrder = holdings.getByLabel('Порядок сделок');
    const orderedReply = page.waitForResponse(reply => reply.url().includes('/api/deals/') && new URL(reply.url()).searchParams.get('sort') === 'term');
    await holdingOrder.selectOption('term');
    const ordered = (await (await orderedReply).json()).rows.map(row => Number(row.term_years));
    assert.ok(ordered.length > 1 && ordered.every((term, index) => !index || term >= ordered[index - 1]));
    const resetReply = page.waitForResponse(reply => reply.url().includes('/api/deals/') && !new URL(reply.url()).searchParams.has('payment_type') && !new URL(reply.url()).searchParams.has('rate_type'));
    await holdings.getByRole('button', { name: 'Сбросить', exact: true }).click();
    const reset = await (await resetReply).json();
    assert.ok(reset.size >= filtered.size);
    assert.equal(await paymentFilter.inputValue(), '');
    assert.equal(await holdingOrder.inputValue(), 'principal');
    const earliestDate = await holdingDate.locator('option').first().getAttribute('value');
    const distributions = holdings.getByText('Структура по ставкам, платежам и срокам', { exact: true });
    await distributions.click();
    await holdingDate.evaluate(select => { select.dataset.identity = 'retained'; });
    await holdingDate.selectOption(earliestDate);
    await page.locator('#portfolio-holdings[data-date="' + earliestDate + '"]').waitFor();
    assert.equal(await holdingDate.getAttribute('data-identity'), 'retained');
    assert.equal(await distributions.evaluate(summary => summary.parentElement.open), true);
    assert.ok((await holdings.getByRole('link', { name: 'CSV для калькулятора' }).getAttribute('href'))
      .endsWith('/' + earliestDate + '/calculator_input.csv'));
    await holdingDate.selectOption(latestDate);
    await page.locator('#portfolio-holdings[data-date="' + latestDate + '"]').waitFor();
    await distributions.click();
    await page.getByRole('button', { name: 'Спросить AI', exact: true }).click();
    await page.getByRole('button', { name: 'Как распределяются сроки?' }).click();
    await page.locator('#answer').getByText(/Оставшиеся сроки на/).waitFor();
    await page.keyboard.press('Escape');
    await page.locator('#assistant-drawer').waitFor({ state: 'hidden' });
    await recordThemes(page, '03-portfolio-holdings');
    await page.getByRole('link', { name: 'Открыть факторный анализ' }).click();
    await page.getByRole('heading', { name: 'NPV базы', exact: true }).waitFor();
    await page.getByText('Сверено с калькулятором', { exact: true }).waitFor({ timeout: 40_000 });
    await page.getByRole('group', { name: /^Водопад изменения показателя/ }).waitFor();
    const startBar = page.locator('#bridge-chart [data-key="start"]:visible');
    const [visibleStart, exactStart] = await startBar.evaluate(bar => [
      [...bar.querySelectorAll('text')].map(text => text.textContent).join(' '),
      bar.querySelector('desc').textContent,
    ]);
    const startButton = page.getByRole('button', { name: visibleStart, exact: true });
    assert.equal(await startButton.count(), 1);
    assert.equal(await startButton.evaluate((bar, exact) => bar.querySelector('desc').textContent === exact, exactStart), true);
    await noOverflow(page, cases);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.waitForFunction(() => document.documentElement.dataset.motion === 'reduced');
    const animationDuration = await page.locator('.chart-waterfall-compact .waterfall-bar').first().evaluate(bar => getComputedStyle(bar).animationDuration);
    assert.equal(animationDuration, '0s', 'chart respects reduced motion');
    await recordThemes(page, '01-valuation-mobile');
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await page.setViewportSize({ width: 1440, height: 900 });
    await recordThemes(page, '01-valuation');
    const heroHint = page.locator('.report-hero .hero-value');
    const hintText = await heroHint.getAttribute('title');
    await heroHint.hover();
    await page.locator('.ui-tooltip').getByText(hintText, { exact: true }).waitFor();
    assert.equal(await heroHint.getAttribute('title'), null);
    await page.keyboard.press('Escape');
    await page.locator('.ui-tooltip').waitFor({ state: 'hidden' });
    const edit = page.getByRole('button', { name: 'Изменить параметры', exact: true });
    const settings = page.locator('#settings-dialog');
    const openResearch = page.getByRole('button', { name: 'Подробный анализ', exact: true });
    const openAI = page.getByRole('button', { name: 'Спросить AI', exact: true });
    const assistant = page.locator('#assistant-drawer');
    const applied = page.locator('.report-scope');
    assert.equal(await settings.isVisible(), false);
    assert.equal(await assistant.isVisible(), false);
    assert.equal(await page.locator('#analysis-tabs').count(), 0);
    assert.ok(await page.locator('#bridge-chart').evaluate((chart) => chart.getBoundingClientRect().top < innerHeight));
    const actualScope = await applied.locator('li').allTextContents();
    await edit.click();
    assert.equal(await settings.locator('[name=mode]').inputValue(), 'valuation');
    assert.equal(await settings.locator('[data-action=analysis-mode]').count(), 0);
    await settings.locator('#from').selectOption({ index: 0 });
    await page.keyboard.press('Escape');
    await settings.waitFor({ state: 'hidden' });
    assert.equal(await settings.isVisible(), false);
    assert.deepEqual(await applied.locator('li').allTextContents(), actualScope);
    const cash = page.locator('#bridge-chart [data-key="factor:cash_effect"]:visible');
    await cash.focus();
    await page.keyboard.press('Enter');
    const drawer = page.locator('#factor-drawer');
    await drawer.getByRole('heading', { name: 'Денежные потоки', exact: true }).waitFor();
    await drawer.getByText('Метод и источник', { exact: true }).click();
    await drawer.getByRole('button', { name: 'Детализация потоков и источник' }).waitFor();
    await recordThemes(page, '01-factor-drawer', undefined, false);
    await page.keyboard.press('Escape');
    await drawer.waitFor({ state: 'hidden' });
    assert.equal(await cash.evaluate((element) => element === document.activeElement), true);
    await cash.click();
    const factorAnswer = page.waitForRequest((request) => request.url().endsWith('/api/explain'));
    await drawer.getByRole('button', { name: 'Объяснить с помощью AI' }).click();
    assert.equal((await factorAnswer).postDataJSON().focusFactor, 'factor:cash_effect');
    await page.locator('#answer').getByText('Показаны проверенные факты расчёта.', { exact: true }).waitFor();
    assert.equal(await assistant.evaluate(dialog => dialog.matches(':modal')), false);
    await page.waitForFunction(() => {
      const panel = document.querySelector('#assistant-drawer').getBoundingClientRect();
      const workspace = document.querySelector('.workspace').getBoundingClientRect();
      return panel.left >= workspace.right;
    });
    const grip = assistant.getByRole('separator', { name: 'Ширина помощника' });
    const startWidth = Number(await grip.getAttribute('aria-valuenow'));
    await grip.press('ArrowLeft');
    assert.equal(Number(await grip.getAttribute('aria-valuenow')), startWidth + 24);
    await page.waitForFunction((width) => Math.abs(document.querySelector('#assistant-drawer').getBoundingClientRect().width - width) < 1,
      startWidth + 24);
    const handle = await grip.boundingBox();
    await page.mouse.move(handle.x + handle.width / 2, handle.y + handle.height / 2);
    await page.mouse.down();
    await page.mouse.move(handle.x + handle.width / 2 + 30, handle.y + handle.height / 2, { steps: 4 });
    await page.mouse.up();
    assert.ok(Number(await grip.getAttribute('aria-valuenow')) < startWidth + 24);
    await page.setViewportSize({ width: 1180, height: 780 });
    await page.locator('#bridge-chart .chart-waterfall-compact').waitFor();
    assert.equal(await page.locator('#bridge-chart .chart-waterfall').isVisible(), false);
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.locator('#bridge-chart .chart-waterfall').waitFor();
    await page.setViewportSize({ width: 1440, height: 900 });
    await assistant.locator('#question').fill('Черновик вопроса');
    await assistant.getByRole('button', { name: 'Свернуть помощника' }).click();
    await assistant.waitFor({ state: 'hidden' });
    await page.getByRole('button', { name: 'Восстановить AI' }).click();
    assert.equal(await assistant.locator('#question').inputValue(), 'Черновик вопроса');
    await noOverflow(page, [[1920, 1080], [1440, 900], [1280, 800]]);
    await page.setViewportSize({ width: 1440, height: 900 });
    await recordThemes(page, 'ai-valuation', undefined, false);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForFunction(() => document.querySelector('.assistant-composer').getBoundingClientRect().bottom <= innerHeight + 1);
    await page.waitForFunction(() => document.querySelector('#assistant-drawer').matches(':modal'));
    await record(page, 'ai-valuation-mobile', undefined, false);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.waitForFunction(() => !document.querySelector('#assistant-drawer').matches(':modal'));
    await page.locator('#answer').getByRole('button', { name: /^Открыть источник/ }).first().click();
    await drawer.getByRole('heading', { name: 'Денежные потоки', exact: true }).waitFor();
    await page.keyboard.press('Escape');
    await drawer.waitFor({ state: 'hidden' });
    assert.equal(await assistant.isVisible(), true, 'Follow a verified source and keep the assistant visible.');
    assert.equal(await page.getByRole('group', { name: 'Вид графика', exact: true }).count(), 0);
    await page.getByRole('group', { name: /^Водопад изменения показателя/ }).waitFor();
    assert.match(await page.locator('.driver-reading').textContent(), /Денежные потоки/);
    await record(page, '01-waterfall', '#waterfall');
    await cash.click();
    await drawer.getByRole('heading', { name: 'Денежные потоки', exact: true }).waitFor();
    await drawer.getByRole('button', { name: 'Закрыть детали', exact: true }).click();
    await drawer.waitFor({ state: 'hidden' });
    await assistant.getByRole('button', { name: 'Закрыть помощника' }).click();
    await assistant.waitFor({ state: 'hidden' });
    await openResearch.click();
    await page.locator('#balance-detail').waitFor();
    assert.match(page.url(), /#analysis\?view=details&tab=balance$/);
    await page.goBack();
    await openResearch.waitFor();
    await page.goForward();
    await page.locator('#balance-detail').waitFor();
    await page.locator('[data-action=tab][data-key=timeline]').click();
    await page.getByRole('img', { name: 'История выбранного показателя' }).waitFor();
    const trend = page.locator('#tab-body [data-chart-figure]');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.evaluate(() => document.fonts.ready);
    assert.ok(await trend.locator('.line-y-tick').evaluateAll(ticks => ticks.every(tick => tick.getBBox().x >= 0)));
    for (const tick of [trend.locator('[data-axis-x]').first(), trend.locator('[data-axis-x]').last()]) {
      assert.ok(await tick.isVisible(), 'Both ends of the time axis stay visible on mobile');
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.locator('.tab-body .chart-scroll').focus();
    await page.keyboard.press('ArrowRight');
    assert.match(await page.locator('[data-chart-announcement]').textContent(), /₽/);
    await page.keyboard.press('Enter');
    await page.locator('.chart-tooltip').getByText('Закреплено · Esc для сброса').waitFor();
    await trend.getByRole('button', { name: 'Увеличить масштаб' }).click();
    assert.match(await trend.locator('[data-plot]').getAttribute('transform'), /scale\(1.5,1\)/);
    await trend.getByRole('button', { name: 'Развернуть график' }).click();
    const chartFocus = page.locator('#chart-focus');
    assert.match(await chartFocus.locator('[data-plot]').getAttribute('transform'), /scale\(1.5,1\)/);
    const fullView = chartFocus.locator('.chart-scroll');
    await fullView.press('End');
    await page.waitForFunction(() => {
      const modal = document.querySelector('#chart-focus').getBoundingClientRect();
      const tip = document.querySelector('.chart-tooltip').getBoundingClientRect();
      return tip.width > 0 && tip.left >= modal.left && tip.right <= modal.right && tip.top >= modal.top && tip.bottom <= modal.bottom;
    });
    await chartFocus.getByRole('button', { name: 'Закрыть полноэкранный график' }).click();
    await trend.waitFor();
    const lastPoint = trend.locator('[data-date]').last();
    const lastPointValue = await lastPoint.getAttribute('data-value');
    const tabs = page.getByRole('group', { name: 'Разделы аналитики' });
    const indicatorJump = await tabs.evaluate(track => {
      const pill = track.firstElementChild;
      const timeline = track.querySelector('[data-key=timeline]');
      const factors = track.querySelector('[data-key=contributions]');
      factors.click();
      const flight = pill.getAnimations()[0];
      flight.pause();
      flight.currentTime = 66;
      const a = pill.getBoundingClientRect();
      timeline.click();
      const reversal = pill.getAnimations()[0];
      reversal.pause();
      reversal.currentTime = 0;
      const b = pill.getBoundingClientRect();
      reversal.play();
      return Math.abs(a.x - b.x) + Math.abs(a.width - b.width);
    });
    assert.ok(indicatorJump <= 1, 'the tab capsule continues from the previous pose');
    assert.match(await trend.locator('[data-plot]').getAttribute('transform'), /scale\(1.5,1\)/);
    await page.locator('.chart-tooltip').getByText(lastPointValue, { exact: false }).waitFor();
    await trend.getByRole('button', { name: 'Сбросить' }).click();
    await trend.getByRole('button', { name: 'Период', exact: true }).click();
    const firstAnalysisDay = await trend.getByLabel('Начало').locator('option').first().getAttribute('value');
    const lastAnalysisDay = await trend.getByLabel('Конец').locator('option').last().getAttribute('value');
    const plot = trend.locator('[data-plot-hit]');
    await plot.scrollIntoViewIfNeeded();
    const hit = await plot.boundingBox();
    const middlePoint = trend.locator('[data-date]').nth(3);
    const middleDay = await middlePoint.getAttribute('data-date');
    const first = await trend.locator('[data-date]').first().boundingBox();
    const middle = await middlePoint.boundingBox();
    const y = hit.y + hit.height / 2;
    await page.mouse.move(middle.x + middle.width / 2, y);
    await page.mouse.down();
    await page.mouse.move(first.x + first.width / 2 + 1, y, { steps: 8 });
    await page.mouse.up();
    assert.equal(await trend.getByLabel('Начало').inputValue(), firstAnalysisDay);
    assert.equal(await trend.getByLabel('Конец').inputValue(), middleDay);
    assert.equal(await trend.locator('[data-period-mark]').getAttribute('visibility'), 'visible');
    const keyboardPlot = trend.locator('.chart-scroll');
    await keyboardPlot.press('End');
    await keyboardPlot.press('Enter');
    await keyboardPlot.press('Home');
    await keyboardPlot.press('Enter');
    assert.equal(await trend.getByLabel('Начало').inputValue(), firstAnalysisDay);
    assert.equal(await trend.getByLabel('Конец').inputValue(), lastAnalysisDay);
    await trend.getByRole('button', { name: 'К параметрам расчёта' }).click();
    assert.equal(await settings.locator('#from').inputValue(), firstAnalysisDay);
    assert.deepEqual(await applied.locator('li').allTextContents(), [...actualScope, 'Расчётный анализ']);
    await page.keyboard.press('Escape');
    await settings.waitFor({ state: 'hidden' });
    if (engine === 'chromium') {
      const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, hasTouch: true });
      await phone.goto(origin + '/#analysis?view=details&tab=timeline');
      const phoneTrend = phone.locator('#tab-body [data-chart-figure]');
      await phoneTrend.getByRole('button', { name: 'Период', exact: true }).tap();
      const phonePlot = phoneTrend.locator('[data-plot-hit]');
      await phonePlot.scrollIntoViewIfNeeded();
      const bounds = await phonePlot.boundingBox();
      const endpoints = await phoneTrend.locator('[data-date]').evaluateAll(dots =>
        [dots[1], dots.at(-2)].map(dot => {
          const box = dot.getBoundingClientRect();
          return { x: box.x + box.width / 2, date: dot.dataset.date };
        }));
      for (const endpoint of endpoints) await phone.touchscreen.tap(endpoint.x, bounds.y + bounds.height / 2);
      assert.equal(await phoneTrend.getByLabel('Начало').inputValue(), endpoints[0].date);
      assert.equal(await phoneTrend.getByLabel('Конец').inputValue(), endpoints[1].date);
      await phone.close();
    }
    await trend.getByRole('button', { name: 'Период', exact: true }).click();
    if (screenshotDirectory) await page.keyboard.press('Escape');
    await recordThemes(page, '05-research');
    const calculation = page.getByRole('button', { name: 'Расчётный анализ', exact: true });
    await calculation.click();
    const ledger = page.getByRole('region', { name: 'Полное разложение' });
    assert.equal(await ledger.locator('.calculation-row').count(), 4);
    assert.equal(await ledger.locator('details[open]').count(), 0);
    await recordThemes(page, '08-calculation');
    await ledger.waitFor();
    await ledger.getByRole('button', { name: 'Денежные потоки', exact: true }).click();
    await drawer.getByRole('heading', { name: 'Денежные потоки', exact: true }).waitFor();
    await page.keyboard.press('Escape');
    const researchTabs = page.getByRole('group', { name: 'Разделы аналитики' });
    await page.locator('#calculation-deals > summary').click();
    const instruments = page.getByRole('table', { name: 'Разложение изменения по сделкам' });
    await instruments.waitFor();
    const nextInstruments = page.locator('#deal-attribution-results').getByRole('button', { name: 'Далее', exact: true });
    await nextInstruments.click();
    await page.getByText(/страница 2 из/).waitFor();
    const instrumentSearch = page.getByRole('search', { name: 'Найти вклад сделки' });
    await instrumentSearch.getByLabel('Состав').selectOption('added');
    await instrumentSearch.getByLabel('Сортировка').selectOption('id');
    await instrumentSearch.getByRole('button', { name: 'Найти', exact: true }).click();
    await instruments.getByText(/ · Новая$/).first().waitFor();
    const rejected = await page.request.get(origin + '/api/workspace', { headers: { 'Sec-Fetch-Site': 'cross-site' } });
    assert.equal(rejected.status(), 403);
    await recordThemes(page, '08-deal-attribution');
    await instruments.getByRole('button', { name: /^Платежи по сделке \d+/ }).first().click();
    await page.locator('#inspector').getByRole('heading', { name: /^Платежи по сделке № \d+/ }).waitFor();
    await page.keyboard.press('Escape');
    await page.locator('#inspector').waitFor({ state: 'hidden' });
    await instrumentSearch.getByLabel('ID сделки').fill('NO-SUCH-DEAL');
    const emptyResult = page.waitForResponse(response => {
      const request = new URL(response.url());
      return request.pathname.startsWith('/api/deal-attribution/') && request.searchParams.get('q') === 'NO-SUCH-DEAL';
    });
    await instrumentSearch.getByRole('button', { name: 'Найти', exact: true }).click();
    const emptyResponse = await emptyResult;
    assert.equal(emptyResponse.status(), 200, await emptyResponse.text());
    assert.equal((await emptyResponse.json()).total, 0);
    await page.getByText('По этому запросу сделок нет.', { exact: false }).waitFor();
    await instrumentSearch.getByLabel('ID сделки').fill('');
    await instrumentSearch.getByRole('button', { name: 'Найти', exact: true }).click();
    await instruments.waitFor();
    assert.equal(await page.locator('a[href$="deal-attribution.csv"]').count(), 0);
    await noOverflow(page, [[390, 844], [320, 720]]);
    await page.setViewportSize({ width: 390, height: 844 });
    await record(page, '08-deal-attribution-mobile', undefined, false);
    await page.setViewportSize({ width: 1440, height: 900 });
    const cashTab = page.locator('#calculation-cash > summary');
    const decompose = page.getByRole('button', { name: 'Разложить денежные потоки' });
    await cashTab.click();
    await decompose.click({ trial: true });
    await researchTabs.getByRole('button', { name: 'Динамика', exact: true }).click();
    await calculation.click();
    await cashTab.click();
    await decompose.click();
    await page.getByRole('table', { name: 'Вклады в изменение денежных потоков' }).waitFor();
    await noOverflow(page, cases);
    await page.setViewportSize({ width: 1440, height: 900 });
    await recordThemes(page, '08-cash-details', '#cash-details');
    const valuationWork = await (await page.request.get(origin + '/api/workspace')).json();
    const valuationPath = origin + '/api/export/' + valuationWork.id + '/reports/' + valuationWork.report.analysisId;
    for (const file of ['cash-details.csv', 'deal-attribution.csv']) {
      assert.equal((await page.request.get(valuationPath + '/' + file)).status(), 200);
    }
    const method = page.locator('#analysis-methodology');
    assert.equal(await method.count(), 0);
    await page.locator('[data-action=method]').click();
    await method.locator('#method-formulas > summary').click();
    await method.locator('#valuation-detail > summary').click();
    assert.match(await method.locator('.formula').textContent(), /C_CF/);
    await method.getByText('Вклады по срокам и видам платежей', { exact: true }).click();
    await method.getByRole('table', { name: 'Эффекты по срокам' }).waitFor();
    const downloaded = page.waitForEvent('download');
    await page.getByRole('link', { name: 'Вклады CSV' }).click();
    assert.equal((await downloaded).suggestedFilename(), 'factors.csv');
    const downloadedHtml = page.waitForEvent('download');
    await page.getByRole('link', { name: 'Отчёт HTML' }).click();
    assert.equal((await downloadedHtml).suggestedFilename(), 'analysis.html');
    await method.locator('#method-sources > summary').click();
    await method.getByRole('link', { name: 'Источники расчёта', exact: true }).click();
    await page.locator('#data-sources').getByRole('table', { name: 'Источники расчёта' }).waitFor();
    await openAI.click();
    await assistant.getByRole('button', { name: 'Есть ли пропуски и выбросы?' }).click();
    await assistant.locator('#answer').getByText(/Пропуски:/).waitFor();
    await page.keyboard.press('Escape');
    await page.getByRole('link', { name: 'Стресс-сценарии', exact: true }).click();
    const curve = page.getByRole('img', { name: 'Базовая и выбранная стрессовая кривые' });
    await curve.waitFor();
    assert.equal(await page.getByRole('group', { name: 'Выбор сценария' }).getByRole('button').count(), 6);
    const initialCurve = await curve.locator('polyline').last().getAttribute('points');
    const bucketDetail = page.locator('details[data-scenario-detail="buckets"]');
    const buckets = bucketDetail.getByRole('group', { name: 'Вклад сроков платежей', exact: true });
    assert.equal(await buckets.isVisible(), true);
    await bucketDetail.locator('summary').click();
    assert.equal(await buckets.isVisible(), false);
    await bucketDetail.locator('summary').click();
    const initialBuckets = await buckets.textContent();
    const steepener = page.getByRole('button', { name: /^Увеличение наклона кривой/ });
    const baseLine = await curve.locator('polyline').first().getAttribute('points');
    await curve.locator('polyline').first().evaluate(line => { line.dataset.identity = 'unchanged'; });
    if (screenshotDirectory && engine === 'chromium') await page.context().tracing.start({ screenshots: true, snapshots: true });
    await steepener.click();
    assert.equal(await steepener.getAttribute('aria-pressed'), 'true');
    const numberText = (input) => input.replace(/\s+/g, '');
    assert.equal(numberText(await page.locator('.scenario-values dd').last().textContent()),
      numberText(await steepener.locator('strong').textContent()), 'the selected amount stays exact during the visual transition');
    await page.waitForFunction((points) => document.querySelector('[data-morph-line] polyline').getAttribute('points') !== points, initialCurve);
    assert.equal(await curve.locator('polyline').first().getAttribute('points'), baseLine);
    assert.equal(await curve.locator('polyline').first().getAttribute('data-identity'), 'unchanged');
    if (screenshotDirectory && engine === 'chromium') {
      await page.locator('svg[data-morphing]').waitFor({ state: 'hidden' });
      await page.context().tracing.stop({ path: join(screenshotDirectory, 'scenario-transition.zip') });
    }
    assert.notEqual(await buckets.textContent(), initialBuckets);
    await bucketDetail.locator('summary').click();
    const scenarioFiles = page.locator('details[data-scenario-detail="results"]');
    await scenarioFiles.locator('summary').click();
    await scenarioFiles.getByRole('table', { name: 'PV всех сделок по сценариям' }).waitFor();
    await scenarioFiles.getByRole('link', { name: 'Снимок кривых' }).waitFor();
    await scenarioFiles.locator('summary').click();
    await page.setViewportSize({ width: 390, height: 844 });
    const mobileStress = page.getByLabel('Стресс-сценарий', { exact: true });
    await mobileStress.waitFor();
    assert.equal(await mobileStress.inputValue(), 'steepener');
    const worst = page.locator('[data-action="scenario-worst"]');
    const worstCode = await worst.getAttribute('data-key');
    await worst.click();
    assert.equal(await mobileStress.inputValue(), worstCode);
    await mobileStress.selectOption('steepener');
    assert.equal(await steepener.getAttribute('aria-pressed'), 'true');
    await noOverflow(page, cases);
    await page.setViewportSize({ width: 1440, height: 900 });
    await recordThemes(page, '02-scenarios');
    await openAI.click();
    await assistant.getByRole('button', { name: 'Какие сроки дали главный вклад?' }).click();
    await assistant.locator('#answer').getByText(/Бакет .* даёт/).first().waitFor();
    await assistant.getByRole('button', { name: /^Открыть источник · Срок/ }).first().click();
    assert.equal(await bucketDetail.evaluate((element) => element.open), true);
    await page.getByRole('button', { name: 'Разобрать изменение сценария' }).click();
    await settings.waitFor();
    assert.equal(await page.locator('#metric').inputValue(), 'stress_delta');
    assert.equal(await page.locator('#analysis-scenario').inputValue(), 'steepener');
    await page.getByRole('button', { name: 'Рассчитать вклады' }).click();
    await page.getByRole('heading', { name: 'ΔPV · Увеличение наклона кривой' }).waitFor();
    const periodBeforeModeSwitch = await applied.locator('li').first().textContent();
    assert.equal(await page.locator('[data-action="change-mode"][data-key="ml"]').count(), 0);
    await openDealModel(page, 'stress_delta');
    await page.locator('.quality-link').waitFor();
    assert.equal(await applied.locator('li').first().textContent(), periodBeforeModeSwitch);
    await page.getByRole('button', { name: 'К расчёту', exact: true }).click();
    await page.locator('.balance-overview').waitFor();
    await page.getByRole('heading', { name: 'ΔPV · Увеличение наклона кривой' }).waitFor();
    await openDealModel(page, 'npv');
    await page.locator('.quality-link').waitFor();
    await openResearch.click();
    await page.getByRole('button', { name: 'Качество', exact: true }).click();
    await page.getByRole('heading', { name: 'Проверка качества модели' }).waitFor();
    await page.getByRole('table', { name: 'Ошибки модели разложения' }).getByRole('columnheader', { name: 'RMSE' }).waitFor();
    await page.getByText('Устойчивость и ограничения', { exact: true }).click();
    await page.getByText(/Численная невязка проверяет/).waitFor();
    if (!await assistant.isVisible()) await openAI.click();
    await assistant.getByRole('button', { name: 'Насколько надёжен результат?', exact: true }).click();
    await assistant.locator('#answer').getByText(/MAE составила/).waitFor();
    await recordThemes(page, '10-model-quality');
    if (await assistant.isVisible()) {
      await assistant.getByRole('button', { name: 'Закрыть помощника' }).click();
      await assistant.waitFor({ state: 'hidden' });
    }
    await page.getByRole('link', { name: 'Портфель', exact: true }).click();
    const snapshots = page.getByRole('group', { name: 'Снимки портфеля' });
    const currentSnapshot = await snapshots.getByRole('button', { pressed: true }).getAttribute('data-key');
    const firstSnapshot = snapshots.getByRole('button', { pressed: false }).first();
    const earlierDate = await firstSnapshot.getAttribute('data-key');
    await firstSnapshot.click();
    await page.locator(`#portfolio-holdings[data-date="${earlierDate}"]`).waitFor();
    assert.equal(await page.locator('#portfolio-date').inputValue(), earlierDate);
    await snapshots.locator(`[data-key="${currentSnapshot}"]`).click();
    await page.locator(`#portfolio-holdings[data-date="${currentSnapshot}"]`).waitFor();
    await page.getByRole('searchbox', { name: 'ID сделки' }).fill('1');
    const results = page.waitForResponse((response) => response.url().includes('/api/deals/') && new URL(response.url()).searchParams.get('q') === '1');
    await page.getByRole('button', { name: 'Найти', exact: true }).click();
    assert.equal((await (await results).json()).rows[0].deal_id, '1');
    await page.getByRole('table', { name: 'Найденные сделки' }).getByRole('button', { name: '1', exact: true }).click();
    await page.getByRole('dialog').waitFor();
    await page.keyboard.press('Escape');
    await page.getByRole('dialog').waitFor({ state: 'hidden' });
    await page.getByRole('link', { name: 'Данные и источники', exact: true }).click();
    await recordThemes(page, '04-data');
    await page.locator('#data-sources > summary').click();
    await page.getByText('Идентификаторы расчётов и контрольные суммы', { exact: true }).click();
    await page.getByRole('table', { name: 'Идентификаторы исходных снимков' }).waitFor();
    await page.getByText('Подключения', { exact: true }).click();
    await page.locator('#services').getByText('Калькулятор', { exact: true }).waitFor();
    await page.getByText('Технический профиль колонок', { exact: true }).click();
    await page.getByRole('table', { name: 'Профиль колонок' }).waitFor();
    const downloadingHistory = page.waitForEvent('download');
    await page.getByRole('link', { name: 'Скачать историю ZIP' }).click();
    const history = await (await downloadingHistory).path();
    const sources = page.locator('#data-sources');
    await sources.evaluate(details => { details.dataset.identity = 'retained'; });
    await page.getByRole('button', { name: 'Таблица CSV', exact: true }).click();
    assert.equal(await sources.getAttribute('data-identity'), 'retained');
    assert.equal(await sources.evaluate(details => details.open), true);
    const mapping = page.locator('#data-setup');
    assert.ok(await mapping.evaluate(element => element.open), 'The extra deal study stays open when returning to its setup.');
    const features = mapping.locator('.mapping-step details');
    await features.locator('summary').click();
    const configured = mapping.getByLabel('Целевой показатель', { exact: true });
    const anotherTarget = await configured.locator('option').evaluateAll(items =>
      items.find(item => item.value && !item.selected).value);
    const staged = page.getByLabel('Файл истории');
    await staged.setInputFiles({ name: 'selected.csv', mimeType: 'text/csv', buffer: Buffer.from('date,value\n2026-10-30,1') });
    await configured.focus();
    await configured.selectOption(anotherTarget);
    assert.equal(await configured.evaluate(select => select === document.activeElement), true);
    assert.equal(await staged.evaluate(input => input.files[0].name), 'selected.csv');
    assert.equal(await sources.evaluate(details => details.open), true);
    assert.equal(await features.evaluate(details => details.open), true);
    const example = await (await page.request.get(origin + '/api/example.csv')).text();
    const untrusted = '<b data-column-name="test">Длинное пользовательское название укладывается на мобильном экране</b>';
    const quote = (value) => '"' + value.replaceAll('"', '""') + '"';
    const renamed = example.replace('размер', quote(untrusted));
    const picker = page.locator('#import-form .file-picker');
    await page.getByLabel('Файл истории').setInputFiles({ name: 'too-large.csv', mimeType: 'text/csv', buffer: Buffer.alloc(6_000_001) });
    await page.getByRole('button', { name: 'Загрузить CSV' }).click();
    await page.locator('#import-form').getByRole('alert').getByText('Выберите CSV размером до 6 МБ.').waitFor();
    assert.equal(await page.getByLabel('Файл истории').getAttribute('aria-invalid'), 'true');
    await recordThemes(page, '11-import-error');
    await picker.evaluate((target, csv) => {
      const transfer = new DataTransfer();
      transfer.items.add(new File([csv], 'данные.csv', { type: 'text/csv' }));
      target.dispatchEvent(new DragEvent('drop', { dataTransfer: transfer, bubbles: true, cancelable: true }));
    }, renamed);
    await page.getByText('данные.csv', { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Загрузить CSV' }).click();
    await page.getByText('CSV загружен.', { exact: false }).waitFor();
    await page.getByLabel('ID', { exact: true }).selectOption('наблюдение');
    await page.getByLabel('Целевой показатель').selectOption('стоимость');
    await page.getByLabel('Единица измерения').fill('ед.');
    await page.getByRole('button', { name: 'Проверить структуру' }).click();
    await page.getByText('Колонки проверены.', { exact: false }).waitFor();
    await page.locator('.feature-list').getByText(untrusted, { exact: false }).first().waitFor();
    assert.equal(await page.locator('b[data-column-name="test"]').count(), 0);
    await noOverflow(page, cases);
    await page.setViewportSize({ width: 1440, height: 900 });
    await record(page, '04-data-csv');
    await page.getByRole('button', { name: 'Рассчитать вклады' }).click();
    await openResearch.click();
    await page.getByRole('button', { name: 'Зависимости', exact: true }).click();
    await page.getByRole('button', { name: 'Рассчитать детализацию' }).click();
    await page.getByRole('heading', { name: 'Как меняется связь с показателем' }).waitFor();
    await noOverflow(page, cases);
    await page.setViewportSize({ width: 1440, height: 900 });
    await recordThemes(page, '06-nonlinearity');
    await page.locator('#effect-select').selectOption(untrusted);
    assert.equal(await page.locator('#effect-plot').count(), 0);
    await page.getByRole('img', { name: 'Накопленный локальный эффект' }).waitFor();
    await openAI.click();
    const selectedEffect = page.waitForRequest(request => request.url().endsWith('/api/explain'));
    await assistant.getByRole('button', { name: 'Какая форма зависимости у выбранного признака?' }).click();
    assert.deepEqual((await selectedEffect).postDataJSON().analysisFocus, { kind: 'effect', item: untrusted });
    await assistant.locator('button[data-key="#effects"]').first().click();
    assert.equal(await page.locator('#effect-select').inputValue(), untrusted);
    if (screenshotDirectory) {
      await page.locator('#effect-select').selectOption('темп');
      await record(page, '06-ale', '#tab-body');
    }
    await page.getByRole('button', { name: 'Важность', exact: true }).click();
    await page.getByRole('group', { name: 'Глобальная важность по среднему модулю SHAP' }).waitFor();
    assert.equal(await page.getByRole('group', { name: 'Глобальная важность по росту MAE' }).count(), 0);
    await recordThemes(page, '06-importance');
    await page.getByRole('button', { name: 'Взаимодействия', exact: true }).click();
    await page.getByRole('heading', { name: 'Совместное влияние факторов' }).waitFor();
    assert.equal(await page.locator('.heatmap, #higher-order').count(), 0);
    assert.ok(await page.locator('#interactions tbody tr').count() <= 3);
    await recordThemes(page, '07-interactions');
    await page.locator('[data-action=method]').click();
    assert.match(await method.locator('.formula').textContent(), /SHAP/);
    assert.equal(await method.locator('.report-downloads a').count(), 2);
    await openAI.click();
    assert.equal(await assistant.locator('#answer').textContent(), '');
    let releaseReply;
    const replyGate = new Promise(resolve => { releaseReply = resolve; });
    await page.route('**/api/explain', async (route) => {
      await replyGate;
      await route.continue();
    }, { times: 1 });
    const exchange = assistant.locator('.assistant-exchange');
    try {
      await assistant.getByRole('button', { name: 'Какие факторы главные?' }).click();
      await exchange.getByText('Готовлю ответ…', { exact: true }).waitFor();
      assert.equal(await exchange.locator('.user-question p').textContent(), 'Какие факторы главные?');
      assert.equal(await exchange.locator('.assistant-reply').count(), 0);
      assert.equal(await exchange.locator('.assistant-pending').evaluate(element =>
        element.getAnimations({ subtree: true }).some(animation => animation.playState === 'running')), true);
    } finally {
      releaseReply();
    }
    await assistant.getByText('Показаны проверенные факты расчёта.', { exact: true }).waitFor();
    assert.equal(await exchange.getByRole('article', { name: 'Ответ «Спектра»' }).getByText('Спектр AI').count(), 1);
    assert.equal(await exchange.getAttribute('data-enter'), 'reply');
    const followup = 'А без них?\nПоясни одним абзацем.';
    const input = assistant.locator('#question');
    await input.fill('А без них?');
    await input.press('Enter');
    await input.pressSequentially('Поясни одним абзацем.');
    assert.equal(await input.inputValue(), followup);
    assert.equal(await input.getAttribute('maxlength'), '4000');
    const sent = page.waitForRequest(request => request.url().endsWith('/api/explain'));
    await input.press('Control+Enter');
    const original = (await sent).postDataJSON();
    assert.equal(original.question, followup);
    assert.equal('aiMode' in original, false);
    assert.match(original.progressId, /^[a-f0-9]{32}$/);
    await exchange.last().getByText(/Сделки, потоки и кривые не пересчитывались/).waitFor();
    assert.deepEqual(await exchange.locator('.user-question p').allTextContents(), ['Какие факторы главные?', followup]);
    await page.evaluate(() => {
      Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
        writeText: async text => { window.spectrumCopied = text; },
      } });
    });
    await exchange.last().getByRole('button', { name: 'Копировать ответ' }).click();
    await assistant.getByText('Ответ скопирован.', { exact: true }).waitFor();
    assert.match(await page.evaluate(() => window.spectrumCopied), /Сделки, потоки и кривые не пересчитывались/);
    const regeneration = page.waitForRequest(request => request.url().endsWith('/api/explain'));
    await assistant.getByRole('button', { name: 'Ответить заново' }).click();
    const repeated = (await regeneration).postDataJSON();
    assert.equal(repeated.regenerate, true);
    assert.equal(repeated.dialogId, original.dialogId);
    assert.equal(repeated.question, followup);
    await exchange.last().getByText(/Сделки, потоки и кривые не пересчитывались/).waitFor();
    assert.equal(await exchange.count(), 2);
    await assistant.getByRole('button', { name: 'Новый диалог', exact: true }).click();
    assert.equal(await assistant.locator('#answer').textContent(), '');
    await assistant.getByRole('button', { name: 'Сформировать аналитическое резюме', exact: true }).click();
    await assistant.getByRole('heading', { name: 'Аналитическое резюме', exact: true }).waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    await record(page, 'ai-summary-mobile', undefined, false);
    await page.setViewportSize({ width: 1440, height: 900 });
    await record(page, 'ai-summary', undefined, false);
    const current = await (await page.request.get(origin + '/api/workspace')).json();
    const reportUrl = origin + `/api/export/${current.id}/reports/${current.report.analysisId}/analysis.json`;
    const report = await (await page.request.get(reportUrl)).json();
    assert.equal(report.unit, 'ед.');
    assert.equal(report.aiSummary.analysisId, report.analysisId);
    assert.equal(report.aiSummary.kind, 'summary');
    assert.equal((await (await page.request.get(reportUrl + '?includeSummary=0')).json()).aiSummary, null);
    await page.route('**/api/explain', async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 1600));
      await route.fulfill({ json: { analysisId: report.analysisId, facts: [{ text: 'Устаревший ответ' }], mode: 'facts' } }).catch(() => {});
    });
    await assistant.getByRole('button', { name: 'Какие факторы главные?' }).click();
    await assistant.getByText('Готовлю ответ…', { exact: true }).waitFor();
    await assistant.getByRole('button', { name: 'Отменить ожидание', exact: true }).click();
    await assistant.getByText('Ожидание отменено.', { exact: true }).waitFor();
    assert.equal(await assistant.locator('#question').inputValue(), 'Какие факторы главные?');
    assert.equal(await assistant.locator('.assistant-pending').count(), 0);
    await page.keyboard.press('Escape');
    await page.getByRole('button', { name: 'К обзору', exact: true }).click();
    await edit.click();
    await settings.locator('#from').selectOption('2026-05-25');
    await settings.getByRole('button', { name: 'Рассчитать вклады' }).click();
    await applied.getByText('25.05.2026 — 25.08.2026', { exact: true }).waitFor();
    const stale = await page.request.post(origin + '/api/explain', { data: {
      workspaceId: current.id, analysisId: report.analysisId, question: 'Почему изменился показатель?',
    } });
    assert.equal(stale.status(), 409);
    await openAI.click();
    assert.equal(await assistant.getByText('Показаны проверенные факты расчёта.', { exact: true }).count(), 0);
    assert.equal(await assistant.getByText('Устаревший ответ', { exact: true }).count(), 0);
    await page.keyboard.press('Escape');
    await page.getByRole('link', { name: 'Данные и источники', exact: true }).click();
    await page.getByRole('button', { name: 'Снимки ZIP', exact: true }).click();
    await page.getByLabel('Архив снимков').setInputFiles({ name: 'history.zip', mimeType: 'application/zip', buffer: await readFile(history) });
    const importStarted = page.waitForResponse(response => response.url().endsWith('/api/import-history') && response.request().method() === 'POST');
    await page.getByRole('button', { name: 'Загрузить ZIP', exact: true }).click();
    const importResponse = await importStarted;
    assert.equal(importResponse.status(), 202, await importResponse.text());
    const { job: importId } = await importResponse.json();
    const imported = await waitForJob(page, origin, importId);
    assert.equal(imported.state, 'ready', imported.message);
    await page.getByText('Сверено с калькулятором', { exact: true }).waitFor();
    await page.getByRole('heading', { name: 'NPV базы', exact: true }).waitFor();
    const restored = await (await page.request.get(origin + '/api/workspace')).json();
    assert.equal(restored.id, imported.workspaceId);
    assert.equal(restored.source, 'historical');
    assert.equal(restored.report.mode, 'valuation');
    assert.equal(restored.report.target, 'npv');
    assert.equal(restored.periods.length, 8);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    if (server.exitCode === null && server.signalCode === null) {
      server.kill();
      await once(server, 'close');
    }
    await rm(data, { recursive: true, force: true });
  }
});

test('share report, pair validation, and weighted revision', { timeout: 95_000 }, async () => {
  const data = await mkdtemp(join(tmpdir(), 'spectrum-quotient-'));
  const server = spawn(python, ['-m', 'service.server', '--port', '0'], {
    env: { ...process.env, SPECTRUM_DATA_DIR: data, SPECTRUM_LLM_ENABLED: '0',
      SPECTRUM_CURVES_URL: 'http://127.0.0.1:1' }, stdio: ['ignore', 'pipe', 'pipe'],
  });
  let browser;
  try {
    const origin = await waitForServer(server);
    browser = await browserType.launch({ headless: true, executablePath: process.env.SPECTRUM_CHROME || undefined });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(30_000);
    const lines = ['date,id,value,x,z,w,exposure'];
    let seed = 12;
    const draw = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 2 ** 32) * 4 - 2;
    for (let month = 1; month <= 8; month++) {
      for (let id = 0; id < 150; id++) {
        const [x, z, w, sample] = [draw(), draw(), draw(), draw()];
        lines.push(`2025-0${month}-25,d-${id},${160 + 15 * x * z + sample},${x},${z},${w},${390 + 10 * z}`);
      }
    }
    await page.goto(origin + '/#data');
    await page.getByRole('button', { name: 'Таблица CSV', exact: true }).click();
    await page.getByLabel('Файл истории').setInputFiles({
      name: 'share.csv', mimeType: 'text/csv', buffer: Buffer.from(lines.join('\n')),
    });
    await page.getByRole('button', { name: 'Загрузить CSV', exact: true }).click();
    const setup = page.locator('#mapping-form');
    await setup.getByLabel('ID', { exact: true }).selectOption('id');
    await setup.getByLabel('Агрегация', { exact: true }).selectOption('share');
    await setup.getByLabel('Числитель', { exact: true }).selectOption('value');
    await setup.getByLabel('Знаменатель', { exact: true }).selectOption('exposure');
    await setup.getByRole('button', { name: 'Рассчитать вклады' }).click();
    await page.locator('.report-scope').getByText('Доля, %', { exact: true }).waitFor();
    assert.match(await page.locator('.report-hero').innerText(), /п\. п\./);
    const modes = page.getByRole('group', { name: 'Вид графика', exact: true });
    const viewWaterfall = modes.getByRole('button', { name: 'Водопад', exact: true });
    const viewTimeline = modes.getByRole('button', { name: 'Динамика', exact: true });
    const transitionLayer = await viewTimeline.evaluate(control => {
      if (control.parentElement.querySelector('[data-key="contributions"]')) throw Error('Duplicate contribution chart');
      control.click();
      const chart = document.querySelector('#bridge-chart');
      const echo = chart.querySelector(':scope > .chart-echo');
      return echo && { position: getComputedStyle(echo).position, anchored: echo.offsetParent === chart };
    });
    assert.deepEqual(transitionLayer, { position: 'absolute', anchored: true },
      'The outgoing contribution chart overlays the plot without extending the layout.');
    const timeline = page.locator('#bridge-chart .line-figure');
    await timeline.getByRole('img', { name: 'Динамика показателя по отчётным датам' }).waitFor();
    await timeline.getByRole('button', { name: 'Увеличить масштаб', exact: true }).click();
    await viewWaterfall.click();
    await viewTimeline.click();
    assert.ok(await timeline.evaluate(element => element.classList.contains('is-zoomed')),
      'Returning to the overview timeline restores the selected scale.');
    await timeline.getByRole('button', { name: 'Сбросить', exact: true }).click();
    await viewWaterfall.click();
    await page.getByRole('button', { name: 'Подробный анализ', exact: true }).click();
    await page.locator('[data-action="tab"][data-key="contributions"]').click();
    const contributions = await page.locator('#tab-body').innerText();
    assert.match(contributions, /п\. п\./);
    assert.doesNotMatch(contributions, /Изменение за период/);
    await page.getByRole('button', { name: 'Взаимодействия', exact: true }).click();
    await page.getByRole('button', { name: 'Рассчитать детализацию' }).click();
    await page.locator('#interactions').waitFor();
    assert.equal(await page.locator('#higher-order').count(), 0);
    await noOverflow(page, [[1920, 1080], [1440, 900], [390, 844], [320, 720]]);
    await record(page, '12-pairs-mobile', '#interactions');
    await page.setViewportSize({ width: 1920, height: 1080 });
    await recordThemes(page, '12-pairs-desktop', '#interactions');
    const read = async () => (await page.request.get(origin + '/api/workspace')).json();
    const work = await read();
    assert.equal(work.report.selectionReused, true);
    assert.equal('higherOrder' in work.report, false);
    const confirmed = work.report.interactions.filter(p => p.stable).slice(0, 3);
    assert.equal(await page.locator('#interactions tbody tr').count(), confirmed.length);
    for (const p of confirmed) assert.ok(p.holdoutGain > 0);
    const exportUrl = `${origin}/api/export/${work.id}/reports/${work.report.analysisId}`;
    const downloaded = await (await page.request.get(exportUrl + '/analysis.html')).text();
    assert.match(downloaded, /Числитель и знаменатель/);
    assert.doesNotMatch(downloaded, /Тройные взаимодействия/);
    assert.match(downloaded, /Ошибка агрегата, п\. п\./);
    const csv = await (await page.request.get(exportUrl + '/factors.csv')).text();
    assert.match(csv, /denominator_change/);
    for (const output of [downloaded, csv]) {
      assert.match(output, /Новые наблюдения/);
      assert.match(output, /Выбывшие наблюдения/);
      assert.doesNotMatch(output, /(?:Новые|Выбывшие) сделки/);
    }
    assert.match(csv, /п\. п\./);
    const quality = await (await page.request.get(exportUrl + '/quality.csv')).text();
    assert.match(quality, /modelUnit,aggregateUnit,aggregateErrorUnit/);
    assert.match(quality, /,%,п\. п\./);
    await page.getByRole('button', { name: 'К обзору', exact: true }).click();
    await page.getByRole('button', { name: 'Изменить параметры', exact: true }).click();
    const drawer = page.locator('#compare-form');
    await drawer.getByLabel('Агрегация', { exact: true }).selectOption('weighted_mean');
    await drawer.getByLabel('Вес', { exact: true }).selectOption('exposure');
    await drawer.getByRole('button', { name: 'Рассчитать вклады' }).click();
    await page.locator('.report-scope').getByText('Взвешенное среднее', { exact: true }).waitFor();
    const weighted = await read();
    assert.equal(weighted.report.aggregation, 'weighted_mean');
    assert.equal(weighted.report.validationLoss, 'weighted_mae');
    assert.ok(weighted.report.validation.every(row => row.effectiveRows > 8));
    assert.notEqual(weighted.report.analysisId, work.report.analysisId);
    assert.equal(weighted.report.selectionReused, false);
    await recordThemes(page, '13-weighted-wide', undefined, false);
  } finally {
    try { await browser?.close(); } finally {
      server.kill();
      await once(server, 'exit');
      await rm(data, { force: true, recursive: true });
    }
  }
});

// An offline HTTP contract double. The browser, proxy, calculator and
// attribution underneath are real; the double supplies deterministic API states.
async function contractServer(reportDate) {
  const raw = execFileSync(python, ['-c', [
    'import json',
    'from datetime import date',
    'from service.integration import CODES, BUCKET_LABELS',
    'from service.fixtures import curve_fixture',
    `days = ['2026-05-29', '2026-06-30', '2026-07-31', '${reportDate}']`,
    'print(json.dumps([json.loads(curve_fixture(date.fromisoformat(day), CODES, BUCKET_LABELS)[1]) for day in days]))',
  ].join('\n')], { encoding: 'utf8' });
  const ready = new Map(JSON.parse(raw).map(value => [value.reportDate, {
    ...value, source: 'moex', runOrigin: 'automatic', dataProvenance: 'market',
  }]));
  const runs = new Map([...ready.values()].map(value => [value.runId, value]));
  const checks = new Map();
  const preparationFailures = new Map();
  const preparationRetries = new Map();
  let unavailable = false;
  const service = createServer(async (request, response) => {
    const url = new URL(request.url, 'http://127.0.0.1');
    const day = url.searchParams.get('reportDate');
    const base = preparationFailures.has(day) ? undefined : ready.get(day);
    const route = url.pathname.replace('/api/v1', '');
    const reply = (status, body) => {
      response.writeHead(status, { 'Content-Type': 'application/json' });
      response.end(JSON.stringify(body));
    };
    if (unavailable) return reply(503, { error: { code: 'SOURCE_UNAVAILABLE' } });
    if (route === '/openapi.json') return reply(200, {});
    if (route === '/input-rates') {
      const points = base?.curves[0].points.filter((_, index) => index % 4 === 0)
        .map(({ tenorYears, ratePercent }) => ({ tenorYears, ratePercent })) ?? [];
      return reply(200, { reportDate: day, source: 'moex', dataProvenance: 'market', available: !!base, points,
        sourceAsOf: base?.completedAt ?? null, loadedAt: base?.completedAt ?? null });
    }
    if (route === '/curve-preparations') {
      const data = [];
      for await (const chunk of request) data.push(chunk);
      const body = request.method === 'POST' ? JSON.parse(Buffer.concat(data).toString()) : null;
      const selected = day ?? body.reportDate;
      if (body?.retry) {
        preparationRetries.set(selected, (preparationRetries.get(selected) ?? 0) + 1);
        const failures = preparationFailures.get(selected);
        if (failures === 0) preparationFailures.delete(selected);
        else if (failures > 0) preparationFailures.set(selected, failures - 1);
      }
      if (preparationFailures.has(selected)) return reply(200, {
        reportDate: selected, status: 'failed', runId: null, errorCode: 'SOURCE_UNAVAILABLE',
      });
      const match = ready.get(selected);
      return reply(200, { reportDate: selected, status: match ? 'ready' : 'no_data',
        runId: match?.runId ?? null, errorCode: null });
    }
    const state = (run, status = 'ready') => ({
      reportDate: run.reportDate, runId: run.runId, usedParameters: run.usedParameters,
      runOrigin: run.runOrigin, dataProvenance: run.dataProvenance, status,
      stage: 'stress', createdAt: run.completedAt, baseCurve: run.curves[0],
    });
    if (route === '/curve-runs/standard-result' && base) return reply(200, base);
    if (route === '/curve-runs') return reply(200, { reportDate: day,
      runs: preparationFailures.has(day) ? [] : [...runs.values()].filter(run => run.reportDate === day).map(run => state(run)) });
    const [, pathId, subroute] = route.match(/^\/curve-runs\/([\da-f-]+)(?:\/(\w+))?$/) ?? [];
    const run = runs.get(pathId);
    if (!run) return reply(404, { error: { code: 'NOT_FOUND' } });
    if (subroute === 'result') return reply(200, run);
    if (subroute === 'recalculations' && request.method === 'POST') {
      const data = [];
      for await (const chunk of request) data.push(chunk);
      const { scenarioParameters } = JSON.parse(Buffer.concat(data).toString());
      const id = randomUUID();
      const created = { ...run, runId: id, runOrigin: 'manual',
        usedParameters: scenarioParameters.mode === 'standard' ? base?.usedParameters ?? { mode: 'standard', p: 4, k: 5, d: 3 } : scenarioParameters };
      checks.set(id, 1);
      runs.set(id, created);
      return reply(202, { runId: id, status: 'queued' });
    }
    const pending = checks.get(pathId) || 0;
    if (pending) checks.set(pathId, pending - 1);
    return reply(200, state(run, pending ? 'running' : 'ready'));
  });
  service.listen(0, '127.0.0.1');
  await once(service, 'listening');
  return { service, url: `http://127.0.0.1:${service.address().port}`,
    original: ready.get(reportDate).runId, fail: () => { unavailable = true; },
    failPreparation: (day, count) => preparationFailures.set(day, count),
    retries: day => preparationRetries.get(day) ?? 0 };
}

test('embedded curves share the shell and pin a validated run to portfolio valuation', { timeout: 110_000 }, async () => {
  const date = '2026-08-25';
  const upstream = await contractServer(date);
  const data = await mkdtemp(join(tmpdir(), 'spectrum-embedded-'));
  const prebuilt = process.env.SPECTRUM_TEST_CURVE_ASSETS;
  const env = { ...process.env, SPECTRUM_DATA_DIR: data, SPECTRUM_CURVES_DIR: join(data, 'curves-cache'),
    SPECTRUM_LLM_ENABLED: '0', DEEPSEEK_API_KEY: '',
    SPECTRUM_CURVES_URL: upstream.url, SPECTRUM_CURVE_ASSETS: prebuilt || join(data, 'curve-ui') };
  let browser, server;
  try {
    if (!prebuilt) execFileSync(python, ['-m', 'service.curve_ui'], { env, timeout: 40_000 });
    server = spawn(python, ['-m', 'service.server', '--port', '0'], { env, stdio: ['ignore', 'pipe', 'pipe'] });
    const origin = await waitForServer(server);
    browser = await browserType.launch({ headless: true, executablePath: process.env.SPECTRUM_CHROME || undefined });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
    page.setDefaultTimeout(9_000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const heading = page.getByRole('heading', { name: 'Кривые доходности', exact: true });
    const use = page.getByRole('button', { name: 'Использовать для оценки портфеля' });
    const graph = page.getByRole('group', { name: /^Базовая и стрессовые кривые/ });
    const workspace = async () => (await page.request.get(origin + '/api/workspace')).json();
    upstream.failPreparation(date, 0);
    await page.goto(origin + '/#curves?reportDate=' + date);
    assert.equal((await page.request.get(origin + '/curve-ui/curves.js')).status(), 200, 'native startup must provide the embedded entry');
    assert.equal((await page.request.get(origin + '/curve-ui/curves.css')).status(), 200, 'native startup must provide the embedded stylesheet');
    await heading.waitFor();
    const curveFailure = page.locator('.curve-preparation-error');
    await curveFailure.getByRole('alert').filter({ hasText: 'Источник MOEX временно недоступен' }).waitFor();
    await curveFailure.getByRole('button', { name: 'Повторить загрузку', exact: true }).click();
    await use.waitFor();
    assert.equal(upstream.retries(date), 1);
    assert.equal(await page.locator('iframe').count(), 0);
    await page.getByRole('button', { name: /^Отчётная дата/ }).click();
    const dayPicker = page.getByRole('dialog').filter({ has: page.getByRole('group', { name: 'Дни месяца' }) });
    await dayPicker.waitFor();
    await recordThemes(page, '09-calendar', undefined, false);
    const selectedDay = dayPicker.locator('[data-date="2026-08-25"]');
    await selectedDay.focus();
    await selectedDay.press('PageUp');
    await dayPicker.locator('[data-date="2026-07-25"]').waitFor();
    assert.equal(await dayPicker.isVisible(), true, 'changing the focused month keeps the calendar open');
    await dayPicker.getByRole('button', { name: 'Предыдущий месяц', exact: true }).click();
    await dayPicker.locator('[data-date="2026-06-01"]').waitFor();
    await dayPicker.getByRole('button', { name: 'Следующий месяц', exact: true }).click();
    await dayPicker.getByRole('button', { name: 'Следующий месяц', exact: true }).click();
    await dayPicker.locator('[data-date="2026-08-24"]').click();
    await page.getByText('Нет публикации MOEX за выбранную дату.', { exact: true }).waitFor();
    await recordThemes(page, '11-moex-no-publication');
    await page.getByRole('button', { name: /^Отчётная дата/ }).click();
    await dayPicker.locator('[data-date="2026-08-25"]').click();
    await use.waitFor();
    await page.getByRole('button', { name: 'Общий рост ставок', exact: true }).click();
    assert.equal(await graph.locator('polyline').count(), 2);
    const curveAssistant = page.locator('#assistant-drawer');
    await page.getByRole('button', { name: 'Спектр AI', exact: true }).click();
    await curveAssistant.getByText('Общий рост ставок', { exact: true }).waitFor();
    await curveAssistant.getByRole('button', { name: 'Что означают P, K и D?' }).click();
    await curveAssistant.locator('#answer').getByText(/P = 4,00, K = 5,00, D = 3,00/).waitFor();
    await page.getByRole('button', { name: 'Общее снижение ставок', exact: true }).click();
    await curveAssistant.getByText('Общее снижение ставок', { exact: true }).waitFor();
    assert.equal(await curveAssistant.locator('#answer').textContent(), '');
    await page.getByRole('button', { name: 'Общее снижение ставок', exact: true }).click();
    await curveAssistant.locator('#answer').getByText(/P = 4,00, K = 5,00, D = 3,00/).waitFor();
    await curveAssistant.locator('#question').focus();
    await page.keyboard.press('Escape');
    await curveAssistant.waitFor({ state: 'hidden' });
    await graph.locator('.curve-chart__hit').first().focus();
    await page.getByRole('tooltip').filter({ hasText: 'Общий рост ставок' }).waitFor();
    await graph.locator('.curve-chart__hit').first().press('Enter');
    await page.getByRole('tooltip').getByText('Закреплено · Esc для сброса').waitFor();
    await graph.locator('.curve-chart__hit').first().press('Escape');
    await page.getByRole('button', { name: 'Показать исходную MOEX' }).click();
    await page.getByText('К расчётным кривым', { exact: true }).click();
    const tenor = graph.locator('.curve-chart__hit').nth(10);
    const bucket = (await tenor.getAttribute('aria-label')).split(', тенор')[0];
    await tenor.press('Enter');
    await page.getByRole('tab', { name: 'Таблица', exact: true }).click();
    const rates = page.getByRole('region', { name: 'Таблица ставок с прокруткой', exact: true });
    assert.equal(await rates.getByRole('row').count(), 24);
    assert.equal(await rates.locator('[data-curve-pinned] th').textContent(), bucket);
    await recordThemes(page, '09-curve-table');
    const headerGeometry = await rates.evaluate(region => {
      const header = region.querySelector('thead');
      const cell = header.querySelector('th');
      const fits = header.scrollHeight <= header.clientHeight + 1;
      const before = cell.getBoundingClientRect();
      region.scrollTop = 180;
      const after = cell.getBoundingClientRect();
      const scrolled = region.scrollTop > 0 && Math.abs(before.top - after.top) < 1;
      region.scrollTop = 0;
      return { fits, scrolled };
    });
    assert.deepEqual(headerGeometry, { fits: true, scrolled: true });
    const curveDownload = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Скачать CSV' }).click();
    assert.match((await curveDownload).suggestedFilename(), /\.csv$/);
    const excelDownload = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Скачать Excel', exact: true }).click();
    const excel = await excelDownload;
    assert.equal(excel.suggestedFilename(), `curves_${date}.xlsx`);
    const workbook = JSON.parse(execFileSync(python, ['-c', `
import json, sys, zipfile, xml.etree.ElementTree as E
ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
with zipfile.ZipFile(sys.argv[1]) as z:
    assert z.testzip() is None
    sheets=E.fromstring(z.read('xl/workbook.xml')).findall('s:sheets/s:sheet',ns)
    grids=[]
    for i in range(1,4):
        root=E.fromstring(z.read(f'xl/worksheets/sheet{i}.xml'))
        assert not root.findall('.//s:f',ns)
        rows=[]
        for row in root.findall('s:sheetData/s:row',ns):
            rows.append([float(c.find('s:v',ns).text) if c.get('t')!='inlineStr' else c.find('s:is/s:t',ns).text for c in row])
        grids.append(rows)
    print(json.dumps({'sheets':[x.get('name') for x in sheets], 'grids':grids}))
`, await excel.path()], { encoding: 'utf8' }));
    assert.deepEqual(workbook.sheets, ['Ставки, % годовых', 'Дисконт-факторы', 'Параметры']);
    const exported = await (await page.request.get(origin + '/api/v1/curve-runs/standard-result?reportDate=' + date)).json();
    const scenarioCodes = ['base', 'parallel_up', 'parallel_down', 'steepener', 'flattener', 'short_rate_up', 'short_rate_down'];
    for (const [sheet, field] of [[0, 'ratePercent'], [1, 'discountFactor']]) {
      assert.equal(workbook.grids[sheet].length, 24);
      for (let i = 0; i < 23; i++) {
        const points = scenarioCodes.map(code => exported.curves.find(curve => curve.curveCode === code).points[i]);
        assert.deepEqual(workbook.grids[sheet][i + 1], [points[0].bucketLabel, points[0].tenorYears, ...points.map(point => point[field])]);
      }
    }
    assert.deepEqual(workbook.grids[2][1], ['Отчётная дата', date]);
    await page.getByRole('tab', { name: 'График', exact: true }).click();
    await noOverflow(page, [[1440, 900], [390, 844], [320, 720]]);
    await page.setViewportSize({ width: 390, height: 844 });
    await record(page, '09-curves-mobile');
    await page.setViewportSize({ width: 1440, height: 900 });
    await recordThemes(page, '09-curves-contract');
    if (screenshotDirectory) {
      await page.getByRole('button', { name: 'История', exact: true }).click();
      await page.locator('.run-history__panel').waitFor();
      await recordThemes(page, '09-run-history', undefined, false);
      await page.keyboard.press('Escape');
      await page.getByRole('button', { name: 'Редактировать параметры', exact: true }).click();
      await page.getByRole('dialog', { name: 'Смена параметров сценариев' }).waitFor();
      await recordThemes(page, '09-stress-parameters', undefined, false);
      await page.keyboard.press('Escape');
    }
    await page.locator('#curve-screen').evaluate(host => { host.shadowRoot.querySelector('.curve-app').dataset.mountCheck = 'retained'; });
    await page.getByRole('link', { name: 'Данные и источники', exact: true }).click();
    await page.goBack();
    await use.waitFor();
    assert.equal(await page.locator('.curve-app').getAttribute('data-mount-check'), 'retained');

    await use.click();
    await page.locator('#demo-builder[open]').waitFor();
    await page.getByLabel('Сделок на старте', { exact: true }).fill('30');
    await page.getByLabel('Число отчётных дат').fill('4');
    await page.getByLabel('Новых сделок в месяц').fill('2');
    const stalledDay = '2026-06-30';
    const recoveringDay = '2026-07-31';
    upstream.failPreparation(stalledDay, 1);
    upstream.failPreparation(recoveringDay, 0);
    const submitted = () => page.waitForRequest(request => request.method() === 'POST' && request.url().endsWith('/api/run'));
    const initialRequest = submitted();
    await page.getByRole('button', { name: 'Создать тестовый портфель', exact: true }).click();
    const portfolioFailure = page.locator('#portfolio-progress');
    await portfolioFailure.getByRole('alert').waitFor({ timeout: 20_000 });
    assert.match(await portfolioFailure.getByRole('alert').textContent(), /30\.06\.2026.*MOEX временно недоступен/);
    await recordThemes(page, '11-moex-retry');
    assert.equal(upstream.retries(stalledDay), 1);
    const retryRequest = submitted();
    await portfolioFailure.getByRole('button', { name: 'Повторить расчёт', exact: true }).click();
    assert.deepEqual((await retryRequest).postDataJSON(), (await initialRequest).postDataJSON());
    await page.getByRole('heading', { name: 'Состав портфеля', exact: true }).waitFor({ timeout: 40_000 });
    assert.equal(upstream.retries(stalledDay), 2);
    assert.equal(upstream.retries(recoveringDay), 1);
    const old = await workspace();
    assert.equal(old.periods.at(-1).runId, upstream.original);
    assert.equal(old.periods.at(-1).curveSource, 'pinned');
    assert.equal(new Set(old.periods.map(period => period.runId)).size, 4);
    await page.getByRole('table', { name: 'Найденные сделки' }).getByRole('button').first().click();
    const deal = page.locator('#inspector');
    await deal.getByText('Валюта', { exact: true }).waitFor();
    await deal.getByRole('img', { name: 'Договорные платежи по датам' }).waitFor();
    await deal.getByText('PV по стрессовым сценариям', { exact: true }).click();
    assert.equal(await deal.getByRole('table', { name: 'PV по стрессовым сценариям' }).getByRole('row').count(), 7);
    await page.keyboard.press('Escape');
    await page.getByRole('link', { name: 'Стресс-сценарии', exact: true }).click();
    await page.getByRole('link', { name: 'Открыть использованные кривые' }).click();
    await page.getByRole('heading', { name: 'Кривые из оценки портфеля' }).waitFor();
    await graph.waitFor();
    await page.getByRole('button', { name: 'Спектр AI', exact: true }).click();
    await curveAssistant.getByRole('button', { name: 'Откуда взяты кривые?' }).click();
    await curveAssistant.locator('#answer').getByText(/Архивный снимок портфеля/).waitFor();
    await page.keyboard.press('Escape');
    assert.ok(page.url().includes(old.id) && page.url().includes(upstream.original));
    await page.reload();
    await graph.waitFor();
    await page.getByRole('button', { name: 'К кривым за эту дату' }).click();
    await use.waitFor();

    const settings = page.getByRole('dialog', { name: 'Смена параметров сценариев', exact: true });
    const parameters = page.getByRole('button', { name: 'Редактировать параметры' });
    await parameters.click();
    const shock = settings.locator('input[name=p]');
    await shock.fill('0');
    await settings.getByRole('button', { name: 'Применить' }).click();
    await settings.getByRole('alert').waitFor();
    await shock.fill('6');
    await settings.getByRole('button', { name: 'Применить' }).click();
    const recalc = page.getByRole('button', { name: 'Пересчитать кривые', exact: true });
    await recalc.click();
    await page.getByText('Пересчитываем кривые', { exact: true }).waitFor();
    await page.getByText(/Этот запуск доступен для просмотра и выгрузки/).waitFor();
    const customRun = new URLSearchParams(new URL(page.url()).hash.split('?')[1]).get('runId');
    assert.ok(customRun && customRun !== upstream.original);
    assert.equal(await use.count(), 0);
    assert.equal((await workspace()).id, old.id);
    const refused = await page.request.post(origin + '/api/revalue', { data: {
      workspaceId: old.id, analysisId: old.report.analysisId, curveSelection: { reportDate: date, runId: customRun },
    } });
    const { job: rejectedId } = await refused.json();
    const failure = await waitForJob(page, origin, rejectedId);
    assert.equal(failure.state, 'failed');
    assert.match(failure.message, /стандартными/);
    assert.equal((await workspace()).id, old.id);
    const runHistory = page.getByRole('button', { name: 'История', exact: true });
    assert.equal(await runHistory.getAttribute('aria-controls'), null);
    await runHistory.click();
    const controlledPanel = await runHistory.getAttribute('aria-controls');
    assert.ok(controlledPanel);
    assert.equal(await page.locator('.run-history__panel').getAttribute('id'), controlledPanel);
    assert.match(await page.locator('.run-history__panel time').first().textContent(), /\d{2}\.\d{2}\.\d{4}.*\d{2}:\d{2}:\d{2}/);
    await page.getByRole('button', { name: /Стандартные · Автоматический/ }).click();
    await use.waitFor();
    assert.ok(page.url().endsWith(upstream.original));
    // A cited stress curve must remain selected when another run for the same day opens.
    await page.goto(page.url() + '&scenario=short_rate_up');
    const citedPoint = page.locator('.curve-chart__hit').first();
    await page.locator('.curve-chart__hit[aria-label*="Рост краткосрочных ставок"]').first().waitFor();
    await recalc.click();
    await page.waitForFunction(id => {
      const current = new URLSearchParams(location.hash.split('?')[1]).get('runId');
      return current && current !== id;
    }, upstream.original);
    assert.match(page.url(), /scenario=short_rate_up/);
    await use.waitFor();
    assert.match(await citedPoint.getAttribute('aria-label'), /Рост краткосрочных ставок/);
    await use.click();
    await page.getByText('Выбран новый запуск кривых', { exact: false }).waitFor();
    assert.equal((await workspace()).id, old.id);
    await page.getByRole('button', { name: 'Переоценить портфель', exact: true }).click();
    await page.getByRole('heading', { name: 'Расчёт завершён', exact: true }).waitFor({ timeout: 30_000 });
    const updated = await workspace();
    assert.notEqual(updated.id, old.id);
    assert.notEqual(updated.periods.at(-1).runId, upstream.original);
    assert.deepEqual(updated.periods.slice(0, -1).map(p => p.sha256), old.periods.slice(0, -1).map(p => p.sha256));
    const readFlows = async (workspaceId) => (await page.request.get(origin + `/api/export/${workspaceId}/${date}/cashflows.csv`)).text();
    assert.equal(await readFlows(updated.id), await readFlows(old.id));
    upstream.fail();
    await page.getByRole('link', { name: 'Кривые', exact: true }).click();
    await page.getByRole('alert').filter({ hasText: /MOEX временно недоступен|Сервер временно недоступен/ }).waitFor();
    assert.equal((await workspace()).id, updated.id);
    await page.route('**/api/v1/**', route => route.fulfill({ status: 503,
      json: { error: { code: 'AUTOMATION_UNAVAILABLE', message: 'internal configuration detail' } } }));
    await page.goto(origin + '/#curves?reportDate=2026-07-30');
    await curveFailure.getByRole('alert').filter({ hasText: 'не настроена подготовка ставок по дате' }).waitFor({ timeout: 15_000 });
    assert.doesNotMatch(await curveFailure.innerText(), /internal configuration detail/);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    if (server?.exitCode === null && server.signalCode === null) {
      server.kill();
      await once(server, 'close');
    }
    upstream.service.closeAllConnections();
    await new Promise(resolve => upstream.service.close(resolve));
    await rm(data, { recursive: true, force: true });
  }
});

test('offline demo opens a traceable report, restores the assistant and zooms only the visible tenors', { timeout: 160_000 }, async () => {
  const data = await mkdtemp(join(tmpdir(), 'spectrum-offline-'));
  const server = spawn(python, ['-m', 'service.server', '--port', '0'], {
    env: { ...process.env, SPECTRUM_DATA_DIR: data, SPECTRUM_CURVES_DIR: join(data, 'curves-cache'),
      SPECTRUM_LLM_ENABLED: '0', DEEPSEEK_API_KEY: '', SPECTRUM_CURVES_URL: 'http://127.0.0.1:1' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let browser;
  try {
    const origin = await waitForServer(server);
    browser = await browserType.launch({ headless: true, executablePath: process.env.SPECTRUM_CHROME || undefined });
    const page = await browser.newPage({ reducedMotion: 'reduce', viewport: { width: 1280, height: 800 } });
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const action = key => page.locator('[data-action="' + key + '"]');
    await page.goto(origin);
    await action('demo').waitFor();
    await record(page, '10-offline-start');
    page.on('console', message => {
      if (message.type() === 'error') errors.push(message.text());
    });
    await action('demo').click();
    await page.locator('#waterfall').waitFor({ timeout: 30_000 });
    const work = await (await page.request.get(origin + '/api/workspace')).json();
    assert.ok(work.periods.every(period => period.curveSource === 'fixture'));
    assert.equal(await page.locator('.source-label').textContent(), 'Демоданные');
    const amount = page.locator('.hero-value [data-number-value]');
    assert.equal(Number(await amount.getAttribute('data-number-value')), work.report.change);
    const scale = action('waterfall-scale');
    const initial = await scale.textContent();
    await scale.press('Enter');
    assert.notEqual(await scale.textContent(), initial);
    assert.equal(Number(await amount.getAttribute('data-number-value')), work.report.change);
    await action('method').press('Enter');
    await page.locator('.methodology-intro').waitFor();
    assert.match(page.url(), /#analysis\?view=method/);
    await page.goBack();
    await page.locator('#waterfall').waitFor();
    await page.setViewportSize({ width: 390, height: 844 });
    await action('open-global-assistant').click();
    await page.locator('#assistant-offline summary').click();
    await page.locator('#assistant-offline').getByText(/локальные ответы по проверенным расчётам/).waitFor();
    assert.equal(await page.locator('[name=allowExternal]').isDisabled(), true);
    await page.locator('#assistant-offline summary').click();
    await page.getByRole('button', { name: 'Почему изменился NPV?' }).click();
    const answer = page.locator('#answer');
    await answer.locator('.assistant-source-list').waitFor();
    assert.ok((await answer.locator('.assistant-copy p').first().textContent()).length > 20);
    assert.deepEqual(await answer.locator('h4').allTextContents(),
      ['Разложение изменения NPV', 'Главные факторы', 'Вывод', 'Источники данных']);
    const draft = page.getByRole('textbox', { name: 'Вопрос по расчёту' });
    await draft.fill('Поясни этот вклад');
    await action('minimize-assistant').click();
    await action('restore-assistant').click();
    assert.equal(await draft.inputValue(), 'Поясни этот вклад');
    await action('minimize-assistant').click();
    await page.locator('[data-route="scenarios"]').click();
    await page.locator('#scenario-select').selectOption('short_rate_up');
    await page.locator('.rate-panel > a').click();
    const points = page.locator('.curve-chart__hit');
    await points.first().waitFor();
    assert.match(page.url(), /scenario=short_rate_up/);
    assert.equal(await page.locator('.scenario-option[aria-pressed=true]').count(), 2);
    assert.match(await points.first().getAttribute('aria-label'), /Рост краткосрочных ставок/);
    const total = await points.count();
    await page.getByRole('button', { name: 'Увеличить масштаб кривых' }).press('Enter');
    assert.ok(await points.count() < total);
    const slider = page.getByRole('slider', { name: 'Начало диапазона сроков' });
    await slider.press('Home');
    assert.equal(await slider.inputValue(), '0');
    await points.first().press('Enter');
    await page.getByRole('tab', { name: 'Таблица' }).click();
    assert.equal(await page.locator('.curve-table tbody tr').count(), total);
    assert.equal(await page.locator('[data-curve-pinned]').count(), 1);
    await page.getByRole('tab', { name: 'График' }).click();
    await page.locator('.curve-scale').getByText('Сбросить').click();
    assert.equal(await points.count(), total);
    await noOverflow(page, cases);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.locator('[data-route="analysis"]').click();
    assert.equal(await page.locator('.balance-factors > div').count(), 8);
    await recordThemes(page, '10-overview');
    await page.setViewportSize({ width: 390, height: 844 });
    await record(page, '10-overview-mobile');
    await page.setViewportSize({ width: 1280, height: 800 });
    assert.equal(await page.getByRole('button', { name: 'ML сделок', exact: true }).count(), 0);
    await openDealModel(page);
    await page.locator('.quality-link').click({ timeout: 25_000 });
    await page.locator('#quality').waitFor();
    const { report } = await (await page.request.get(origin + '/api/workspace')).json();
    const scored = report.validationPeriods.filter(row => row.beatsMedian != null && row.controlSupported !== false);
    assert.equal(await page.locator('.quality-coverage strong').textContent(),
      scored.filter(row => row.beatsMedian).length + ' из ' + scored.length);
    assert.ok(scored.length >= 2);
    const cells = page.locator('#quality table').first().locator('tbody tr').first().locator('td');
    const r2 = report.validationPeriods[0].r2;
    const rendered = Number((await cells.nth(5).textContent()).replace(',', '.'));
    assert.ok(Math.abs(rendered - r2) < 0.000006);
    assert.equal(await page.locator('.validation-history').count(), 0);
    await page.locator('[data-action="change-mode"][data-key="structure"]').click();
    await action('study').click({ timeout: 15_000 });
    await page.locator('.study-totals').waitFor({ timeout: 75_000 });
    const current = (await (await page.request.get(origin + '/api/workspace')).json()).report;
    assert.equal(current.mode, 'valuation');
    assert.equal(current.scenario, 'base');
    assert.equal(current.change, work.report.change);
    const study = current.structureML;
    assert.equal(study.synthetic, true);
    assert.equal(study.curveComparison.policy, 'selectedOpening');
    assert.equal(study.curveComparison.runId, current.sources[0].runId);
    assert.equal(study.curveComparison.maxAbsoluteDfGap, 0);
    assert.equal(study.primaryKeys.length, 8);
    assert.equal(study.modelTarget, 'fixedChangeMinusPrincipal');
    assert.equal(study.methodVersion, 4);
    assert.equal(study.benchmarks.zero.prediction, 0);
    const change = side => current.balance[side].metrics.balance.change;
    assert.ok(Math.abs(study.benchmarks.principal.prediction - (change('ASSET') - change('LIABILITY'))) < 1e-6);
    assert.ok(Math.abs(study.local.prediction + study.local.residual - study.fixedChange) < 1e-6);
    const local = study.local;
    assert.equal(local.principal, study.benchmarks.principal.prediction);
    assert.ok(Math.abs(local.principal + local.correction - local.prediction) < 1e-6);
    assert.ok(Math.abs(local.correctionBaseline + local.factors.reduce((sum, row) => sum + row.value, 0) - local.correction) < 1e-6);
    assert.equal(await page.locator('.study-bridge').getByText('Изменение чистого остатка', { exact: true }).count(), 1);
    assert.equal(await page.locator('.study-bridge').getByText('Поправка модели', { exact: true }).count(), 1);
    assert.equal(study.interactions.length, 105);
    const panel = page.locator('#structure-study');
    const primary = panel.locator('.cash-chart .factor-row');
    assert.deepEqual(await primary.evaluateAll(rows => rows.map(row => row.dataset.factor)), study.primaryKeys);
    assert.equal(await panel.locator('table').count(), 0);
    assert.equal(await panel.locator('.study-totals dt').count(), 4);
    assert.match(await panel.locator('.study-totals').innerText(), /Переоценка по новой кривой/);
    assert.ok(await panel.locator(':scope > .status.warn').isVisible());
    assert.match(await panel.locator('.study-totals').innerText(), /% от модуля факта/);
    const strongest = study.interactions.filter(pair => study.primaryKeys.includes(pair.a) && study.primaryKeys.includes(pair.b)
      && pair.stable).slice(0, 3);
    assert.equal(await panel.locator('.pair-bars .quality-row').count(), strongest.length);
    if (!strongest.length) await panel.getByText(/Устойчивые взаимодействия основных факторов на контроле не подтверждены/).waitFor();
    assert.equal(await panel.locator('.quality-period').count(), 2);
    assert.equal(await panel.locator('.quality-period .quality-row').count(), 8);
    assert.equal(await panel.locator('.quality-period:has(.is-best)').count(), 2);
    const selectedModel = study.scores.find(row => row.name === study.model);
    assert.equal(study.controlShap.model, selectedModel.key);
    const periods = panel.locator('.quality-period');
    const methods = [study.scores[1], study.scores[2], study.scores[0], study.benchmarks.principal];
    for (const i of [0, 1]) {
      const expected = methods.map(row => row.tests[i].mae);
      const rendered = (await periods.nth(i).locator('.quality-row strong').allTextContents())
        .map(text => Number(text.replace(/\s/g, '').replace(',', '.')));
      assert.ok(expected.every((mae, j) => Math.abs(mae - rendered[j]) <= .005));
      assert.ok(await periods.nth(i).locator('.quality-row').nth(expected.indexOf(Math.min(...expected))).evaluate(
        element => element.classList.contains('is-best')));
    }
    const barCoords = await primary.evaluateAll(rows => rows.map(row => {
      const { left, width } = row.querySelector('i').style;
      return parseFloat(left) + parseFloat(width) / 2;
    }));
    assert.deepEqual(barCoords.map(x => Math.sign(x - 50)),
      study.primaryKeys.map(key => Math.sign(local.factors.find(item => item.key === key).value)));
    await recordThemes(page, '13-balance');
    await noOverflow(page, [[390, 844], [320, 720]]);
    await record(page, '13-balance-mobile', undefined, false);
    await page.setViewportSize({ width: 1280, height: 800 });
    await panel.getByRole('button', { name: 'SHAP-анализ' }).click();
    const swarm = panel.locator('.swarm-chart .factor-row');
    assert.deepEqual(await swarm.evaluateAll(rows => rows.map(row => row.dataset.factor)),
      study.importance.filter(item => study.primaryKeys.includes(item.key)).map(item => item.key));
    assert.equal(await panel.locator('.swarm-point').count(), study.controlRows * study.primaryKeys.length);
    for (const [key, values] of Object.entries(study.controlShap.features)) {
      const points = panel.locator('[data-factor="' + key + '"] .swarm-point');
      assert.deepEqual(await points.evaluateAll(dots => dots.map(dot => Number(dot.dataset.shap))), values.values);
      assert.deepEqual(await points.evaluateAll(dots => dots.map(dot => Number(dot.dataset.input))), values.inputs);
      assert.ok(await points.evaluateAll(dots => dots.every(dot => Math.sign(parseFloat(dot.style.left) - 50) === Math.sign(dot.dataset.shap))));
    }
    const first = panel.locator('.swarm-point').first();
    await first.focus();
    await page.keyboard.press('End');
    await page.locator('#ui-hint').waitFor();
    assert.match(await page.locator('#ui-hint').textContent(), /SHAP .*₽ на 1 млн ₽/);
    await page.keyboard.press('Escape');
    await first.blur();
    await recordThemes(page, '13-shap');
    await noOverflow(page, [[768, 1024], [390, 844], [320, 720]]);
    await page.setViewportSize({ width: 390, height: 844 });
    await panel.locator('#study-factors').evaluate(element => element.scrollIntoView({ block: 'start' }));
    if (screenshotDirectory) await page.screenshot({ path: join(screenshotDirectory, '13-shap-mobile.png'), animations: 'disabled' });
    await page.setViewportSize({ width: 1280, height: 800 });
    await panel.getByRole('button', { name: 'Денежные вклады' }).click();
    await panel.locator('[data-key="#study-context"]').click();
    const method = page.locator('#analysis-methodology');
    const rows = caption => method.locator('table[aria-label="' + caption + '"] tbody tr');
    assert.equal(await rows('Вспомогательные признаки').count(), 7);
    assert.ok(await rows('Вспомогательные признаки').first().isVisible());
    assert.deepEqual(await rows('Основные факторы баланса').locator('th').allTextContents(), study.primaryKeys.map(key => study.labels[key]));
    await page.locator('#study-quality > summary').click();
    assert.equal(await rows('Сравнение моделей структуры').count(), study.scores.length + Object.keys(study.benchmarks).length);
    await recordThemes(page, '13-method');
    for (const id of ['method-formulas', 'method-balance', 'method-models', 'study-support', 'method-sources']) {
      const item = method.locator('#' + id);
      await item.locator(':scope > summary').click();
      assert.ok(await item.evaluate(el => el.open));
    }
    await noOverflow(page, [[390, 844], [320, 720]]);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.locator('.analysis-levels [data-action=research]').click();
    assert.deepEqual(await page.locator('#effect-select option').evaluateAll(options => options.map(o => o.value)), study.primaryKeys);
    for (const key of study.primaryKeys) {
      await page.locator('#effect-select').selectOption(key);
      const effect = study.effects.find(item => item.key === key);
      if (effect?.points.length) {
        await page.locator('#effect-detail svg').first().waitFor();
        // A horizontal SVG line has zero bounding-box height even with a visible stroke.
        assert.ok(await page.locator('#effect-detail svg .zero').first().evaluate(line =>
          line.getTotalLength() > 0 && getComputedStyle(line).stroke !== 'none' && parseFloat(getComputedStyle(line).strokeWidth) > 0));
        assert.match(await panel.locator('#effect-detail').innerText(), /Предварительная|не подтверждена/);
      } else await panel.getByText(/Недостаточно данных для оценки этого фактора/).waitFor();
    }
    await page.locator('#effect-select').selectOption('asset_added');
    assert.match(await page.locator('#structure-study').innerText(), /Необъяснённый остаток/);
    for (const key of ['asset_share', 'asset_common', 'liability_common', 'coupon_term', 'maturity_discount']) {
      assert.ok(study.local.factors.some(item => item.key === key));
      assert.ok(!study.primaryKeys.includes(key));
    }
    assert.equal(study.trainingRows + study.controlRows, study.observations);
    assert.equal(study.windows, 8);
    assert.ok(study.controlThrough < current.before);
    assert.ok(Math.abs(study.fixedChange + study.repricing - current.change) < 1e-6);
    assert.deepEqual(study.scores.map(row => row.key).sort(), ['extra', 'linear', 'median']);
    for (const key of ['asset_added', 'asset_removed', 'liability_added', 'liability_removed']) {
      assert.equal(study.importance.find(item => item.key === key).folds.length, 2);
    }
    assert.equal(await page.locator('#effect-plot').count(), 0);
    await page.locator('#effect-detail svg').first().waitFor();
    await record(page, '13-balance-ale', '#study-dependencies');
    if (await action('restore-assistant').isVisible()) await action('restore-assistant').click();
    else if (!await draft.isVisible()) await action('open-global-assistant').click();
    await draft.fill('Какие нелинейные зависимости выявила модель структуры баланса?');
    await draft.press('Control+Enter');
    const citation = answer.locator('button[data-key="#structure-study"][data-detail^="asset_"], button[data-key="#structure-study"][data-detail^="liability_"]').first();
    await citation.waitFor();
    const feature = await citation.getAttribute('data-detail');
    await citation.click();
    await page.locator('#study-dependencies #effect-select').waitFor();
    assert.equal(await page.locator('#effect-select').inputValue(), feature);
    await page.getByRole('button', { name: 'Закрыть помощника' }).click();
    await page.locator('button[data-action="overview"]').click();
    await page.locator('.balance-overview').waitFor();
    for (const side of Object.values(current.balance)) {
      assert.ok(side.added.count > 0 && side.removed.count > 0);
    }
    await page.locator('.balance-overview [data-action="balance-deals"][data-key="removed"][data-side="LIABILITY"]').click();
    await page.locator('#deal-attribution-results table').waitFor();
    assert.equal(await page.locator('#deal-attribution-form select[name=side]').inputValue(), 'LIABILITY');
    assert.equal(await page.locator('#deal-attribution-form select[name=group]').inputValue(), 'removed');
    assert.equal(await page.locator('#deal-attribution-results tbody tr').count(), current.balance.LIABILITY.removed.count);
    await page.locator('[data-action="tab"][data-key="balance"]').click();
    await page.locator('#balance-detail').waitFor();
    assert.equal(await page.locator('.balance-detail').count(), 2);
    assert.deepEqual(await page.locator('#analysis-tabs .tabs button').allTextContents(),
      ['Баланс', 'ML баланса', 'Расчётный анализ', 'Динамика']);
    await recordThemes(page, '13-structure');
    for (const side of ['ASSET', 'LIABILITY']) {
      for (const part of ['means', 'common']) {
        await page.locator('#balance-' + part + '-' + side + ' > summary').click();
        await page.locator('#balance-' + part + '-' + side + ' table').waitFor();
      }
    }
    await page.locator('#balance-common-ASSET [data-key="#side-valuations"]').click();
    await page.locator('#side-valuations[open] table').first().waitFor();
    await action('tab').filter({ hasText: 'Расчётный анализ' }).waitFor();
    await recordThemes(page, '13-side-valuations');
    await page.locator('#side-valuations > summary').click();
    await recordThemes(page, '13-calculation');
    await page.locator('[data-action="tab"][data-key="balance"]').click();
    await noOverflow(page, [[768, 1024], [390, 844], [320, 720]]);
    await page.setViewportSize({ width: 1280, height: 800 });
    await action('tab').filter({ hasText: 'Расчётный анализ' }).click();
    await page.locator('.calculation-row [data-sort="discount"]').click();
    await page.locator('#deal-attribution-results table').waitFor();
    assert.equal(await page.locator('#deal-attribution-form select[name=group]').inputValue(), 'common');
    assert.equal(await page.locator('#deal-attribution-form select[name=sort]').inputValue(), 'discount');
    await page.locator('.calculation-row [data-key="factor:cash_effect"]').click();
    await page.locator('#factor-drawer [data-action=balance-deals]').click();
    await page.locator('#deal-attribution-results table').waitFor();
    assert.equal(await page.locator('#deal-attribution-form select[name=sort]').inputValue(), 'cash');
    await page.locator('.calculation-row [data-key="added"][data-action=balance-deals]').click();
    await page.locator('#deal-attribution-results table').waitFor();
    assert.equal(await page.locator('#deal-attribution-form select[name=group]').inputValue(), 'added');
    await page.locator('.calculation-row [data-key="removed"][data-action=balance-deals]').click();
    await page.locator('#deal-attribution-results table').waitFor();
    assert.equal(await page.locator('#deal-attribution-form select[name=group]').inputValue(), 'removed');
    await page.goto(origin + '/#analysis?view=details&tab=cash');
    await page.locator('#calculation-cash[open] #cash-details').waitFor();
    await page.goto(origin + '/#analysis?view=details&tab=instruments');
    await page.locator('#calculation-deals[open] #deal-attribution-results table').waitFor();
    await page.locator('.calc-check button').click();
    await page.locator('#valuation-detail[open] .score-strip').waitFor();
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    if (server.exitCode === null && server.signalCode === null) {
      server.kill();
      await once(server, 'close');
    }
    await rm(data, { recursive: true, force: true });
  }
});

test('recovers the current revision, clears stale holdings, and scopes external consent', { timeout: 65_000 }, async () => {
  const data = await mkdtemp(join(tmpdir(), 'spectrum-recovery-'));
  const server = spawn(python, ['-m', 'examples.serve_demo', '--port', '0', '--data-dir', data], {
    env: { ...process.env, DEEPSEEK_API_KEY: '', SPECTRUM_AI_BANK_FIELDS: '' }, stdio: ['ignore', 'pipe', 'pipe'],
  });
  let browser;
  try {
    const origin = await waitForServer(server);
    browser = await browserType.launch({ headless: true, executablePath: process.env.SPECTRUM_CHROME || undefined });
    const page = await browser.newPage({ reducedMotion: 'reduce', viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(7500);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const badGateway = route => route.fulfill({ status: 502, contentType: 'text/html', body: '<html>gateway</html>' });
    await page.route('**/api/workspace', badGateway, { times: 1 });
    await page.goto(origin);
    await page.getByRole('alert').getByText(/HTTP 502/).waitFor();
    assert.equal(await page.locator('[data-action=demo]').count(), 0);
    await record(page, '14-workspace-retry', undefined, false);
    await page.getByRole('button', { name: 'Повторить загрузку' }).click();
    await page.locator('#waterfall').waitFor();
    await page.locator('[data-action=edit-parameters]').click();
    const comparison = page.locator('#compare-form');
    await comparison.locator('#from').selectOption(await comparison.locator('#to').inputValue());
    await comparison.locator('button[type=submit]').click();
    assert.match(await comparison.locator('#to').evaluate(field => field.validationMessage), /позже/);
    await comparison.locator('#from').selectOption({ index: 0 });
    assert.equal(await comparison.evaluate(form => form.checkValidity()), true);
    await page.keyboard.press('Escape');

    // A failed job must unlock the page currently displayed, even if its form was mounted later.
    let release;
    const waiting = new Promise(resolve => { release = resolve; });
    await page.route('**/api/analyze', async route => { await waiting; await badGateway(route); }, { times: 1 });
    await openDealModel(page);
    await page.locator('[data-route=portfolio]').click();
    await page.locator('#demo-builder:not([open]) > summary').click();
    const builder = page.locator('#generate-form');
    const submit = builder.locator('button[type=submit]');
    assert.ok(await submit.isDisabled());
    release();
    await builder.locator('button[type=submit]:enabled').waitFor();
    await builder.locator('[name=count]').fill('1500');
    await submit.click();
    assert.match(await builder.locator('[name=count]').evaluate(field => field.validationMessage), /1 500/);
    await builder.locator('[name=count]').fill('120');
    const extras = builder.locator('.builder-advanced');
    await extras.locator('summary').click();
    await extras.locator('[name=fixed]').fill('0');
    await extras.locator('summary').click();
    await submit.click();
    await extras.locator('[name=fixed]').waitFor();
    assert.match(await extras.locator('[name=fixed]').evaluate(field => field.validationMessage), /100%/);
    assert.equal(await page.locator('#portfolio-curve-source').inputValue(), 'saved');
    await page.locator('[data-action=portfolio-tab][data-key=holdings]').click();
    await page.locator('#holding-overview dl').first().waitFor();
    await page.setViewportSize({ width: 360, height: 800 });
    await page.waitForFunction(() => {
      const strip = document.querySelector('.holdings-periods');
      const bounds = strip.getBoundingClientRect();
      const selected = strip.querySelector('[aria-pressed=true]').getBoundingClientRect();
      return selected.left >= bounds.left - 1 && selected.right <= bounds.right + 1;
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    const day = page.locator('[data-action=holding-date]').first();
    const date = await day.getAttribute('data-key');
    await page.route('**/api/deals/**', badGateway, { times: 1 });
    await day.click();
    await page.locator('#deal-table [role=alert]').waitFor();
    assert.equal(await page.locator('#holding-overview').innerText(), '');
    assert.equal(await page.locator('#deal-table tbody').count(), 0);
    for (const href of await page.locator('#portfolio-holdings a[download], #portfolio-holdings a[href^="/api/export/"]').evaluateAll(links => links.map(link => link.href))) {
      assert.ok(href.includes('/' + date + '/'), href);
    }
    await page.locator('[data-action=retry-deals]').click();
    await page.locator('#holding-overview dl').first().waitFor();
    await page.locator('#deal-table tbody').waitFor();
    await page.locator('[data-route=data]').click();
    await page.locator('#history').setInputFiles({ name: 'empty.zip', mimeType: 'application/zip', buffer: Buffer.alloc(0) });
    await page.locator('#history-form [role=alert]').getByText(/пуст/).waitFor();
    await page.locator('#history').setInputFiles({ name: 'invalid.zip', mimeType: 'application/zip', buffer: Buffer.from('not a zip') });
    await page.locator('#history-form button').click();
    await page.locator('#history-form [role=alert]').waitFor();
    assert.equal(await page.locator('#history').getAttribute('aria-invalid'), 'true');

    // The test server always runs offline. Simulate capability changes only in the browser.
    let configured = true;
    await page.route('**/api/services', route => configured
      ? route.fulfill({ json: { ai: { provider: 'deepseek', status: 'configured' }, llm: true } }) : route.continue());
    await page.goto(origin + '/#analysis');
    await page.reload();
    await page.locator('#waterfall').waitFor();
    await page.locator('[data-action=open-global-assistant]').click();
    const consent = page.locator('[name=allowExternal]');
    const modes = page.locator('#assistant-modes');
    await consent.waitFor();
    assert.equal(await modes.count(), 0);
    await page.setViewportSize({ width: 320, height: 750 });
    await record(page, '14-consent-mobile', undefined, false);
    await page.setViewportSize({ width: 1440, height: 900 });
    await consent.check();
    await record(page, '14-consent', undefined, false);
    const ask = async () => {
      const request = page.waitForRequest('**/api/explain');
      await page.locator('[data-action=question]').first().click();
      await page.locator('.assistant-pending').waitFor({ state: 'hidden' });
      return (await request).postDataJSON();
    };
    const sent = await ask();
    assert.equal(sent.allowExternal, true);
    assert.equal('aiMode' in sent, false);
    await page.locator('[data-action=new-dialogue]').click();
    assert.equal(await consent.isChecked(), false);
    await consent.check();
    configured = false;
    await page.evaluate(() => {
      window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));
      window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
    });
    await page.locator('#assistant-consent').waitFor({ state: 'hidden' });
    assert.equal(await consent.isChecked(), false);
    assert.equal((await ask()).allowExternal, false);

    // The local server retains its real default upload policy despite the configured UI fixture.
    configured = true;
    await page.goto(origin + '/#data');
    await page.reload();
    await page.getByRole('button', { name: 'Таблица CSV', exact: true }).click();
    const example = await page.request.get(origin + '/api/example.csv');
    await page.locator('#csvfile').setInputFiles({ name: 'sample.csv', mimeType: 'text/csv', buffer: await example.body() });
    const imported = page.waitForResponse('**/api/import');
    await page.locator('#import-form button').click();
    assert.equal((await (await imported).json()).assistantAccess, 'forbidden');
    await page.locator('#mapping-form [name=idColumn]').waitFor();
    await page.locator('[data-action=open-global-assistant]').click();
    await page.locator('#assistant-offline summary').getByText('Только локально').waitFor();
    assert.equal(await consent.isEnabled(), false);
    assert.equal(await modes.isVisible(), false);
    assert.equal((await ask()).allowExternal, false);
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    if (server.exitCode === null && server.signalCode === null) {
      server.kill();
      await once(server, 'close');
    }
    await rm(data, { recursive: true, force: true });
  }
});

test('bank CSV shows signed cash flows, per-deal rejection reasons and the discounting method', {timeout: 60000}, async () => {
  const upstream = await contractServer('2023-12-31');
  const data = await mkdtemp(join(tmpdir(), 'spectrum-bank-'));
  const server = spawn(python, ['-m', 'service.server', '--port', '0'], {
    env: { ...process.env, SPECTRUM_DATA_DIR: data, SPECTRUM_CURVES_URL: upstream.url, SPECTRUM_LLM_ENABLED: '0' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let browser;
  try {
    const origin = await waitForServer(server);
    browser = await browserType.launch({ headless: true, executablePath: process.env.SPECTRUM_CHROME || undefined });
    const page = await browser.newPage({ reducedMotion: 'reduce', viewport: {width: 390, height: 844} });
    await page.goto(origin + '/#portfolio');
    const header = 'deal_id;currency_id;report_dttm;deal_dttm;maturity_dttm;current_principal_amt;discriminator;rate_type_cd;interest_rate;day_convention_cd;accrued_interest;side';
    const terms = 'RUB;2023-12-31;2023-12-01;2024-02-01;36500;SIMPLE;FIXED;.1;ACT/365;0';
    const csv = [header, '1;' + terms + ';ASSET', '2;' + terms + ';LIABILITY'].join('\n');
    const upload = async text => {
      await page.locator('#bankfile').setInputFiles({name: 'pair.csv', mimeType: 'text/csv', buffer: Buffer.from(text)});
      assert.equal(await page.locator('#demo-builder[open]').count(), 0);
      await page.locator('#bank-upload button[type=submit]').click();
    };
    // Hold the first status on a known batch, then resume the real job across
    // a reload and a transient connection failure. The POST must be unique.
    let uploads = 0;
    page.on('request', request => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/portfolio') uploads++;
    });
    let reconnect = false;
    await page.route('**/api/job/*', route => {
      if (!reconnect) return route.fulfill({ json: {
        state: 'running', phase: 'compute', message: 'Рассчитываем платежи и PV по 7 кривым',
        done: 16384, total: 65536,
      }});
      return route.abort();
    });
    await upload(csv.replace('2;RUB', '2;USD'));
    const status = page.locator('#bank-feedback');
    await status.getByText('Этап 4 из 5').waitFor();
    assert.equal(await status.locator('progress').getAttribute('value'), '16384');
    assert.match(await status.innerText(), /25% этапа/);
    await page.reload();
    await status.getByText('Этап 4 из 5').waitFor();
    reconnect = true;
    await status.getByText(/Связь прервалась/).waitFor();
    await page.unroute('**/api/job/*');
    const issues = page.getByRole('table', {name: 'Ошибки сделок'});
    await page.getByText('Портфель рассчитан частично').waitFor();
    assert.equal(uploads, 1);
    assert.equal(await page.evaluate(() => sessionStorage.getItem('spectrum-bank-job')), null);
    assert.equal(await status.locator('progress').count(), 0);
    await page.getByText(/Причины отказов/).click();
    const errors = await page.request.get(await page.locator('#bank-results a[href$="errors.csv"]').getAttribute('href')
      .then(path => origin + path));
    assert.equal(errors.status(), 200);
    assert.match(await errors.text(), /2,normalization,UNSUPPORTED_CURRENCY/);
    await issues.getByText('UNSUPPORTED_CURRENCY').waitFor();
    assert.equal(await issues.getByRole('rowheader').innerText(), '2');
    await page.locator('[data-bc=new]').click();
    await page.getByText('Если кривые недоступны').click();
    await page.locator('#flows-only').check();
    await upload(csv);
    const results = page.locator('#bank-results');
    await results.locator('.bc-metrics').waitFor();
    assert.equal(await results.locator('.flow-panel, .bank-notices').count(), 0);
    await results.locator('[data-bc=gap]').click();
    await results.locator('.econ-gap tbody button').first().click();
    await results.locator('.econ-drill h3').waitFor();
    assert.equal(await results.locator('.econ-gap tbody tr').count(), 6);
    await results.locator('[data-bc=overview]').click();
    await results.locator('[data-side=LIABILITY]').click();
    await results.locator('.bank-deal[data-key="2"]').waitFor();
    assert.equal(await results.locator('.bank-deal').count(), 1);
    await results.locator('.bank-deal[data-key="2"]').click();
    const bucket = results.locator('.bank-bucket > summary');
    await bucket.waitFor();
    assert.match(await bucket.innerText(), /CF -36\s820,00/);
    assert.equal(await issues.count(), 0);
    await results.locator('[data-bc=new]').click();
    assert.equal(await page.locator('#flows-only').isChecked(),false);
    await upload(csv);
    await results.locator('.bc-metrics').waitFor();
    assert.equal(await results.locator('[data-bank=scenario] option').count(), 7);
    assert.equal(await results.locator('.flow-panel, .bank-notices').count(), 0);
    await results.locator('[data-bc=gap]').click();
    await results.locator('.econ-gap tbody button').first().click();
    await results.locator('.econ-drill h3').waitFor();
    assert.equal(await results.locator('.econ-gap tbody tr').count(), 6);
    await results.locator('[data-bc=risk]').click();
    await results.getByText(/Стресс меняет только дисконтирование/).waitFor();
    await results.locator('[data-curve=parallel_up]').click();
    await page.waitForFunction(() => document.querySelector('[data-bank=scenario]').value === 'parallel_up');
    assert.equal(await results.locator('[data-curve]').count(),7);
    const links = results.locator('.bank-downloads a');
    assert.equal(await links.count(), 8);
    for (const href of await links.evaluateAll(nodes => nodes.map(n => n.href))) {
      const file = await page.request.get(href);
      assert.equal(file.status(), 200);
      const content = await file.body();
      if (href.endsWith('.parquet')) {
        assert.equal(content.subarray(0, 4).toString(), 'PAR1');
        assert.equal(content.subarray(-4).toString(), 'PAR1');
      } else {
        assert.equal(file.headers()['transfer-encoding'], 'chunked');
        const lines = content.toString().trim().split(/\r?\n/);
        assert.equal(lines.length, 1 + (href.includes('discounted') ? 7 : 1) * (href.includes('summary') ? 2 : 4));
      }
    }
    await results.locator('.bank-downloads').first().locator('..').locator('summary').click();
    await noOverflow(page, [[390, 844]]);
    await results.locator('[data-bc=new]').click();
    await page.getByText('Если кривые недоступны').click();
    await page.locator('#flows-only').check();
    await upload([header, ...Array.from({ length: 101 }, (_, i) => (i + 1) + ';' + terms + ';ASSET')].join('\n'));
    await results.locator('[data-bc=list]').click();
    await results.locator('[data-deal-page="3"]').click();
    await results.locator('.bank-deal[data-key="101"]').waitFor();
    assert.equal(await results.locator('.bank-deal').count(), 1);
    await results.locator('[data-deal-page="2"]').click();
    await results.locator('.bank-deal[data-key="51"]').waitFor();
    assert.equal(await results.locator('.bank-deal').count(), 50);
    await results.locator('[data-deal-search]').fill('42');
    await results.locator('.bank-deal[data-key="42"]').waitFor();
    assert.equal(await results.locator('.bank-deal').count(), 1);
    assert.equal(await results.locator('.bank-downloads a').count(), 4);
    await page.locator('.bc-guide summary').click();
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('.bc-guide[open]').count(), 0);
    await results.locator('[data-bc=export]').click();
    const filters = results.locator('.bc-filters');
    await filters.locator('[name=table]').selectOption('cashflows');
    await filters.locator('[name=format]').selectOption('zip');
    await filters.locator('[name=deal]').fill('42');
    const archive = await page.request.get(await filters.locator('a').evaluate(link => link.href));
    assert.equal(archive.status(), 200);
    assert.equal((await archive.body()).subarray(0, 2).toString(), 'PK');
    await noOverflow(page, [[390, 844]]);
    const resultId = new URLSearchParams(new URL(page.url()).hash.split('?')[1]).get('result');
    await results.locator('[data-bc=new]').click();
    page.once('dialog', dialog => dialog.accept());
    const remove = page.locator('[data-remove-run="' + resultId + '"]');
    await remove.click();
    await remove.waitFor({state:'detached'});
    const stale = await page.request.post(origin + '/api/portfolio/' + resultId + '/preview', {data:{}});
    assert.equal(stale.status(), 404);
    await noOverflow(page, [[390, 844]]);
  } finally {
    await browser?.close();
    if (server.exitCode === null && server.signalCode === null) {
      server.kill();
      await once(server, 'close');
    }
    upstream.service.closeAllConnections();
    await new Promise(resolve => upstream.service.close(resolve));
    await rm(data, {recursive: true, force: true});
  }
});

test('synthetic history reopens the selected workspace, deals, curves, data and analysis', {timeout: 90000}, async () => {
  const data = await mkdtemp(join(tmpdir(), 'spectrum-synthetic-'));
  const server = spawn(python, ['-m', 'service.server', '--port', '0'], {
    env: { ...process.env, SPECTRUM_DATA_DIR: data, SPECTRUM_CURVES_DIR: join(data, 'cache'),
      SPECTRUM_CURVES_URL: 'http://127.0.0.1:1', SPECTRUM_LLM_ENABLED: '0' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let browser;
  try {
    const origin = await waitForServer(server);
    browser = await browserType.launch({headless: true, executablePath: process.env.SPECTRUM_CHROME || undefined});
    const page = await browser.newPage({ reducedMotion: 'reduce', viewport: {width: 390, height: 844} });
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    const workspace = async () => (await page.request.get(origin + '/api/workspace')).json();
    const generate = async count => {
      await page.locator('#demo-builder:not([open]) > summary').click();
      await page.getByLabel('Источник кривых').selectOption('fixture');
      await page.locator('#generate-form [name=count]').fill(String(count));
      await page.locator('#generate-form [name=periods]').fill('4');
      await page.locator('#generate-form button[type=submit]').click();
      await page.locator('#holding-overview dl').first().waitFor({timeout: 30000});
      return workspace();
    };
    await page.goto(origin + '/#portfolio');
    const first = await generate(40);
    assert.equal(first.portfolioSource, 'synthetic');
    await page.reload();
    await page.locator('#bank-upload').waitFor();
    assert.ok(await page.locator('[data-synthetic-id]').isVisible(), 'Generated portfolio must be visible after reload');
    const second = await generate(45);
    assert.notEqual(first.id, second.id);
    // An obsolete browser tab may not replace a more recent report.
    const activate = data => page.request.post(origin + '/api/workspace/activate', {data});
    assert.equal((await activate({workspaceId: first.id, currentId: first.id,
      analysisId: first.report.analysisId})).status(), 409);
    assert.equal((await activate({workspaceId: '0'.repeat(32), currentId: second.id,
      analysisId: second.report.analysisId})).status(), 404);
    assert.equal((await workspace()).id, second.id);
    await page.reload();
    await page.locator('[data-synthetic-id="' + first.id + '"]').click();
    await page.locator('#holding-overview dl').first().waitFor();
    assert.equal((await workspace()).report.analysisId, first.report.analysisId);
    await page.locator('[data-action=holding-date]').first().click();
    const period = first.periods[0];
    const curves = page.getByRole('link', {name:'Кривые оценки'});
    assert.ok((await curves.getAttribute('href')).includes('reportDate=' + period.date));
    await curves.click();
    await page.getByText(/Учебные кривые · снимок расчёта/).waitFor();
    await page.getByRole('group', {name:/^Базовая и стрессовые кривые/}).waitFor();
    assert.ok(page.url().includes(first.id));
    await page.locator('[data-route=data]').click();
    await page.locator('#data-quality').waitFor();
    await page.locator('[data-route=analysis]').click();
    await page.locator('#waterfall').waitFor();
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    server.kill();
    await rm(data, {recursive:true, force:true});
  }
});
