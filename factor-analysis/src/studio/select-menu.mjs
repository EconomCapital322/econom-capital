// Styled drop-down for every single-choice <select> in the studio.
// The native control stays visible and focused: it keeps its label, form value,
// programmatic `.value` updates and change events. Only the pop-up list is replaced,
// so the dark system menu no longer appears on desktop browsers.
const supportsPopover = typeof HTMLElement !== 'undefined' && Object.hasOwn(HTMLElement.prototype, 'popover');
const PAGE = 8;
let current = null;
let serial = 0;
let pointer = 'mouse';

function eligible(target) {
  const select = target?.closest?.('select');
  if (!(select instanceof HTMLSelectElement) || select.multiple || select.size > 1 || select.disabled) return null;
  return select.closest('[data-native-select]') ? null : select;
}

function listFor(select) {
  let list = select.nextElementSibling;
  if (list?.classList.contains('select-menu')) return list;
  list = document.createElement('div');
  list.className = 'select-menu';
  list.id = 'select-menu-' + (++serial);
  list.setAttribute('role', 'listbox');
  list.setAttribute('data-glass', 'dense');
  if (supportsPopover) list.popover = 'manual';
  else list.hidden = true;
  list.addEventListener('mousedown', (event) => event.preventDefault());
  list.addEventListener('click', (event) => {
    event.preventDefault();
    const item = event.target.closest('[role="option"]');
    if (item && item.getAttribute('aria-disabled') !== 'true') choose(Number(item.dataset.index));
  });
  list.addEventListener('pointermove', (event) => {
    const item = event.target.closest('[role="option"]');
    if (item && item.getAttribute('aria-disabled') !== 'true') highlight(Number(item.dataset.index), false);
  });
  select.after(list);
  return list;
}

function render(select, list) {
  const items = [];
  let group = null;
  [...select.options].forEach((option, index) => {
    const parent = option.parentElement;
    if (parent instanceof HTMLOptGroupElement && parent !== group) {
      group = parent;
      const heading = document.createElement('div');
      heading.className = 'select-menu-group';
      heading.setAttribute('role', 'presentation');
      heading.textContent = parent.label;
      items.push(heading);
    }
    const item = document.createElement('div');
    item.className = 'select-menu-option';
    item.id = list.id + '-' + index;
    item.dataset.index = String(index);
    item.setAttribute('role', 'option');
    item.setAttribute('aria-selected', String(option.selected));
    if (option.disabled || option.parentElement?.disabled) item.setAttribute('aria-disabled', 'true');
    if (option.hidden) item.hidden = true;
    const text = document.createElement('span');
    text.textContent = option.label || option.text;
    item.innerHTML = '<svg class="select-menu-check" viewBox="0 0 16 16" aria-hidden="true"><path d="m3.5 8.5 3 3 6-7"/></svg>';
    item.prepend(text);
    items.push(item);
  });
  list.replaceChildren(...items);
}

function enabledIndexes(select) {
  return [...select.options].flatMap((option, index) =>
    option.disabled || option.hidden || option.parentElement?.disabled ? [] : [index]);
}

function place() {
  if (!current) return;
  const { select, list } = current;
  const rect = select.getBoundingClientRect();
  if (rect.bottom < 0 || rect.top > innerHeight || !select.isConnected) return close(false);
  const gap = 6;
  const margin = 8;
  const below = innerHeight - rect.bottom - gap - margin;
  const above = rect.top - gap - margin;
  list.style.minWidth = Math.round(rect.width) + 'px';
  list.style.maxWidth = Math.max(rect.width, Math.min(440, innerWidth - 2 * margin)) + 'px';
  list.style.maxHeight = '';
  const natural = Math.min(list.scrollHeight + 2, 340);
  const upward = below < Math.min(natural, 200) && above > below;
  const room = Math.max(120, upward ? above : below);
  const height = Math.min(natural, room);
  list.style.maxHeight = height + 'px';
  const width = list.offsetWidth;
  list.style.left = Math.max(margin, Math.min(rect.left, innerWidth - width - margin)) + 'px';
  list.style.top = (upward ? rect.top - gap - height : rect.bottom + gap) + 'px';
  list.dataset.side = upward ? 'top' : 'bottom';
}

function highlight(index, scroll = true) {
  if (!current) return;
  current.active = index;
  const { select, list } = current;
  for (const item of list.querySelectorAll('[role="option"]')) {
    item.classList.toggle('is-active', Number(item.dataset.index) === index);
  }
  const item = list.querySelector('[data-index="' + index + '"]');
  if (item) {
    select.setAttribute('aria-activedescendant', item.id);
    if (scroll) item.scrollIntoView({ block: 'nearest' });
  } else select.removeAttribute('aria-activedescendant');
}

function open(select) {
  if (current?.select === select) return;
  close(false);
  const list = listFor(select);
  render(select, list);
  current = { select, list, active: -1, typed: '', typedAt: 0 };
  select.setAttribute('aria-expanded', 'true');
  select.setAttribute('aria-controls', list.id);
  select.classList.add('is-open');
  if (supportsPopover) list.showPopover();
  else list.hidden = false;
  place();
  const enabled = enabledIndexes(select);
  highlight(enabled.includes(select.selectedIndex) ? select.selectedIndex : enabled[0] ?? -1);
  list.querySelector('.is-active')?.scrollIntoView({ block: 'center' });
}

function close(focus = true) {
  if (!current) return;
  const { select, list } = current;
  current = null;
  select.setAttribute('aria-expanded', 'false');
  select.removeAttribute('aria-activedescendant');
  select.classList.remove('is-open');
  if (supportsPopover) { if (list.matches(':popover-open')) list.hidePopover(); }
  else list.hidden = true;
  if (focus && select.isConnected) select.focus({ preventScroll: true });
}

function choose(index) {
  if (!current) return;
  const { select } = current;
  close();
  if (index < 0 || index === select.selectedIndex) return;
  select.selectedIndex = index;
  select.dispatchEvent(new Event('input', { bubbles: true }));
  select.dispatchEvent(new Event('change', { bubbles: true }));
}

function move(step) {
  const enabled = enabledIndexes(current.select);
  if (!enabled.length) return;
  const position = enabled.indexOf(current.active);
  if (step === -Infinity) return highlight(enabled[0]);
  if (step === Infinity) return highlight(enabled.at(-1));
  const next = position < 0 ? 0 : Math.max(0, Math.min(enabled.length - 1, position + step));
  highlight(enabled[next]);
}

function typeahead(key) {
  const now = Date.now();
  current.typed = (now - current.typedAt > 700 ? '' : current.typed) + key.toLowerCase();
  current.typedAt = now;
  const options = [...current.select.options];
  const match = enabledIndexes(current.select).find((index) =>
    (options[index].label || options[index].text).trim().toLowerCase().startsWith(current.typed));
  if (match !== undefined) highlight(match);
}

function onKeydown(event) {
  const select = eligible(event.target);
  if (!select || event.target !== select) return;
  const isOpen = current?.select === select;
  if (!isOpen) {
    if ([' ', 'Enter', 'ArrowDown', 'ArrowUp', 'F4'].includes(event.key) && !event.ctrlKey && !event.metaKey) {
      event.preventDefault();
      open(select);
    }
    return;
  }
  const keys = {
    ArrowDown: () => move(1), ArrowUp: () => move(-1), PageDown: () => move(PAGE), PageUp: () => move(-PAGE),
    Home: () => move(-Infinity), End: () => move(Infinity),
    Enter: () => choose(current.active), ' ': () => current.typed && Date.now() - current.typedAt < 700 ? typeahead(' ') : choose(current.active),
    Escape: () => close(),
  };
  if (event.key === 'Tab') return close(false);
  if (event.altKey && event.key === 'ArrowUp') { event.preventDefault(); return choose(current.active); }
  if (keys[event.key]) {
    event.preventDefault();
    event.stopPropagation();
    keys[event.key]();
  } else if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
    event.preventDefault();
    typeahead(event.key);
  }
}

export function installSelectMenus(scope = document) {
  scope.addEventListener('pointerdown', (event) => { pointer = event.pointerType; }, true);
  scope.addEventListener('mousedown', (event) => {
    // Phones and tablets keep their own picker: it is already large and touch friendly.
    if (event.button !== 0 || pointer === 'touch') return;
    const select = eligible(event.target);
    if (!select) {
      if (current && !current.list.contains(event.target)) close(false);
      return;
    }
    event.preventDefault();
    select.focus({ preventScroll: true });
    if (current?.select === select) close();
    else open(select);
  }, true);
  scope.addEventListener('keydown', onKeydown, true);
  scope.addEventListener('focusout', (event) => {
    if (current && event.target === current.select) close(false);
  });
  scope.addEventListener('scroll', (event) => {
    if (current && event.target !== current.list) place();
  }, { capture: true, passive: true });
  window.addEventListener('resize', () => place(), { passive: true });
  window.addEventListener('blur', () => close(false));
  new MutationObserver(() => {
    if (current && !current.select.isConnected) close(false);
  }).observe(document.body, { childList: true, subtree: true });
}
