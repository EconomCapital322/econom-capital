import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { snapshotDates } from './src/studio/portfolio-dates.mjs';

const modules = ['portfolio', 'csv', 'calculator'].map((name) =>
  readFileSync(new URL('./src/' + name + '.js', import.meta.url), 'utf8'));
const { Portfolio, Calculator } = vm.runInNewContext(
  modules.join('\n') + '\n({ Portfolio, Calculator })',
);

// Batch independent books for two C++ calls per historical window. No PV or target enters generation.
function studyBooks({ before, after, seed, books }) {
  const opening = [], arrivals = [];
  const millisecondsPerDay = 86_400_000;
  const horizon = (Date.parse(after) - Date.parse(before)) / millisecondsPerDay;
  let ordinal = 0;
  for (let i = 0; i < books; i += 1) {
    const draw = Portfolio.seededRandom(seed + '-' + i);
    const calendar = Portfolio.seededRandom(seed + '-' + i + '-calendar');
    const share = .2 + .6 * draw();
    const count = 28 + Math.floor(25 * draw());
    const growth = .02 + .20 * draw();
    for (const date of [before, after]) {
      const initial = date === before;
      const rateMin = 4 + Math.floor(12 * draw());
      const settings = { ...Portfolio.defaults, valuationDate: date, seed: seed + '-' + i + '-' + date,
        count: initial ? count : Math.round(count * growth), rateMin, rateMax: rateMin + 8,
        termMin: 1, termMax: 12 + Math.floor(61 * draw()), termProfile: draw() < .5 ? 'short' : 'uniform' };
      const deals = Portfolio.generate(settings).deals;
      for (const deal of deals) {
        // A book is observed between payment dates. Stagger contracts within their first
        // month so that 30-day windows can contain maturities even in 31-day months.
        const age = Math.floor(calendar() * (initial ? 28 : Math.min(28, horizon)));
        deal.issueDate = new Date(Date.parse(date) - age * millisecondsPerDay).toISOString().slice(0, 10);
        deal.maturityDate = Portfolio.addMonths(deal.issueDate, deal.months);
        deal.id = 'SYN-' + (++ordinal);
        deal.portfolioKey = i;
        deal.side = draw() < share ? 'LIABILITY' : 'ASSET';
        (initial ? opening : arrivals).push(deal);
      }
    }
  }
  return { opening: Calculator.exportInput(opening), arrivals: Calculator.exportInput(arrivals) };
}

function history(settings) {
  const { periods, monthly, valuationDate, liabilityShare = 0, regimes = [] } = settings;
  if (!Number.isInteger(periods) || periods < 4 || periods > 12 ||
      !Number.isInteger(monthly) || monthly < 0 || monthly > 250 ||
      !Portfolio.isDate(valuationDate) || valuationDate < '2020-01-01') {
    throw new Error('Укажите конец истории, от 4 до 12 периодов и от 0 до 250 новых сделок в месяц.');
  }
  const validShare = (value) => Number.isFinite(value) && value >= 0 && value <= 100;
  if (!validShare(liabilityShare)) {
    throw new Error('Доля обязательств должна быть от 0 до 100%.');
  }
  const validated = Portfolio.validate({ ...Portfolio.defaults, ...settings });
  if (!validated.valid) throw new Error(Object.values(validated.errors).join(' '));
  const base = validated.settings;
  if (base.count < 20 || base.count + (periods - 1) * monthly > 1500) {
    throw new Error('Начните минимум с 20 сделок. Новый и исходный портфели вместе могут содержать до 1 500 сделок.');
  }
  const dates = snapshotDates(valuationDate, periods);
  const allowed = new Set(['from', 'liabilityShare', 'rateMin', 'rateMax', 'benchmark',
    'termMin', 'termMax', 'termProfile', 'fixed', 'floating']);
  if (!Array.isArray(regimes) || regimes.length > dates.length ||
      regimes.some((regime) => !regime || !dates.includes(regime.from) ||
        Object.keys(regime).some((key) => !allowed.has(key)) ||
        !validShare(regime.liabilityShare ?? liabilityShare)) ||
      new Set(regimes.map((regime) => regime.from)).size !== regimes.length) {
    throw new Error('Для каждого режима задайте отдельную дату снимка и допустимые параметры выдачи.');
  }
  const changes = new Map(regimes.map(({ from, liabilityShare: share, ...parameters }) => {
    const regime = Portfolio.validate({ ...base, ...parameters });
    if (!regime.valid) throw new Error(Object.values(regime.errors).join(' '));
    return [from, { portfolio: regime.settings, share: share ?? liabilityShare }];
  }));
  let active = { portfolio: base, share: liabilityShare };
  let ordinal = 0;
  const batches = dates.map((date, index) => {
    active = changes.get(date) ?? active;
    const count = index === 0 ? base.count : monthly;
    const deals = count ? Portfolio.generate({
      ...active.portfolio, count, valuationDate: date, seed: index === 0 ? base.seed : base.seed.slice(0, 53) + '-' + date,
    }).deals : [];
    for (const deal of deals) {
      deal.id = 'SYN-' + String(++ordinal).padStart(5, '0');
      // Independent deterministic split keeps the same unsigned contracts when changing sides.
      const draw = (Math.imul(ordinal, 2654435761) >>> 0) / (2 ** 32);
      deal.side = draw * 100 < active.share ? 'LIABILITY' : 'ASSET';
    }
    return { date, newDeals: Calculator.exportInput(deals) };
  });
  return { batches, uniqueDeals: ordinal,
    settings: { ...base, liabilityShare, ...(regimes.length ? { regimes } : {}) } };
}

try {
  const settings = JSON.parse(readFileSync(0, 'utf8'));
  process.stdout.write(JSON.stringify(process.argv.includes('--study') ? studyBooks(settings) : history(settings)));
} catch (cause) {
  process.stderr.write(cause.message);
  process.exitCode = 1;
}
