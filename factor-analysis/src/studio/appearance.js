(() => {
  const root = document.documentElement;
  const themeColor = document.querySelector('meta[name="theme-color"]');
  const storageKey = 'spectrum-appearance';
  const choices = {
    theme: ['system', 'light', 'dark'], motion: ['full', 'reduced'], density: ['comfortable', 'compact'],
    transparency: ['full', 'reduced'],
  };
  const system = {
    dark: matchMedia('(prefers-color-scheme: dark)'),
    reducedMotion: matchMedia('(prefers-reduced-motion: reduce)'),
    reducedTransparency: matchMedia('(prefers-reduced-transparency: reduce)'),
  };
  let preferences;
  function read(value) {
    let saved;
    try { saved = JSON.parse(value); } catch { /* Ignore invalid saved preferences. */ }
    return Object.fromEntries(Object.entries(choices).map(([key, allowed]) =>
      [key, allowed.includes(saved?.[key]) ? saved[key] : allowed[0]]));
  }
  function apply() {
    const theme = preferences.theme === 'system' ? (system.dark.matches ? 'dark' : 'light') : preferences.theme;
    root.dataset.theme = theme;
    root.dataset.transparency = system.reducedTransparency.matches ? 'reduced' : preferences.transparency;
    root.dataset.motion = system.reducedMotion.matches ? 'reduced' : preferences.motion;
    root.dataset.density = preferences.density;
    themeColor.content = theme === 'dark' ? '#141e2d' : '#edf2f8';
    const button = document.querySelector('[data-action="toggle-theme"]');
    if (button) {
      const label = theme === 'dark' ? 'Включить светлую тему' : 'Включить тёмную тему';
      button.setAttribute('aria-label', label);
      button.dataset.tooltip = label;
      button.querySelector('use').setAttribute('href', theme === 'dark' ? '#icon-sun' : '#icon-moon');
    }
  }
  function select(key, value) {
    if (!choices[key]?.includes(value)) return;
    preferences[key] = value;
    apply();
    try { localStorage.setItem(storageKey, JSON.stringify(preferences)); } catch { /* Keep the choice in this tab. */ }
  }
  try { preferences = read(localStorage.getItem(storageKey)); } catch { preferences = read(null); }
  apply();
  for (const media of Object.values(system)) media.addEventListener('change', apply);
  document.addEventListener('DOMContentLoaded', () => {
    apply();
    requestAnimationFrame(() => { root.dataset.interactive = ''; });
  }, { once: true });
  document.addEventListener('click', event => {
    if (event.target.closest('[data-action="toggle-theme"]')) select('theme', root.dataset.theme === 'dark' ? 'light' : 'dark');
  });
  document.addEventListener('spectrum-appearance', ({ detail }) => select(detail?.key, detail?.value));
  window.addEventListener('storage', event => {
    if (event.key !== storageKey) return;
    preferences = read(event.newValue);
    apply();
  });
})();
