// Переключатель периода, общий для «Графиков» и «Скриптов»: готовые периоды и «свой»
// с полями «с … по». Сам период хранит страница, здесь только разметка и ввод.

import { RANGES, clear, el, get as request, keepFocus, recall, remember } from './core.js';

function calendarPicker(apply) {
  const choice = el('select', { 'aria-label': 'Выбор календаря' });
  const n = el('input', { type: 'number', min: 1, max: 366, value: 2, hidden: true,
    'aria-label': 'Количество смен', style: 'width:80px' });
  const kind = el('select', { 'aria-label': 'Период календаря',
    onchange: () => { n.hidden = kind.value !== 'last'; } },
  [['current', 'Текущая смена'], ['previous', 'Предыдущая смена'], ['last', 'Последние N завершённых смен'],
    ['day', 'Текущие сутки'], ['previous_day', 'Предыдущие сутки'], ['week', 'Текущая неделя'],
    ['previous_week', 'Предыдущая неделя'], ['month', 'Текущий месяц']]
    .map(([value, name]) => el('option', { value }, name)));
  const note = el('span', { role: 'alert' });
  const submit = el('button', { type: 'button', class: 'small', onclick: async () => {
    submit.disabled = true;
    try {
      if (!n.hidden && !n.reportValidity()) return;
      const data = await request('/v2/calendars/' + choice.value + '/period?' +
        new URLSearchParams({ kind: kind.value, count: n.hidden ? 1 : n.value }));
      apply(Date.parse(data.from) / 1000, Date.parse(data.to) / 1000);
      panel.open = false;
      note.textContent = '';
    } catch (e) { note.textContent = e.message; }
    finally { submit.disabled = false; }
  } }, 'Выбрать период');
  const panel = el('details', { class: 'period-calendar' }, el('summary', {}, 'По календарю'),
    el('div', { class: 'row' }, choice, kind, n, submit),
    el('small', { class: 'muted' }, 'Границы фиксируются при выборе. Поля времени используют часовой пояс браузера.'), note);
  panel.ontoggle = async () => {
    if (!panel.open) return;
    submit.disabled = true;
    try {
      const data = await request('/v2/calendars');
      const available = data.items.filter((x) => !x.archived);
      const old = choice.value;
      clear(choice).append(...available.map((x) => el('option', { value: x.calendar_id }, x.name)));
      if (available.some((x) => String(x.calendar_id) === old)) choice.value = old;
      submit.disabled = !available.length;
      clear(note);
      if (!available.length) note.append(el('a', { href: '#/calendar' }, 'Создайте календарь смен'));
    } catch (e) { note.textContent = e.message; }
  };
  return panel;
}

const SESSION = 'historian2grafana.period';

function localInput(seconds) {
  const d = new Date(seconds * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// Начало и конец периода { range, from, to } в секундах
export function spanOf(p) {
  if (p.range === 'custom') return [p.from, p.to];
  const seconds = (RANGES.find((r) => r[0] === p.range) || RANGES[1])[2];
  const now = Date.now() / 1000;
  return [now - seconds, now];
}

// Период один на обе страницы: скрипт считается за то же окно, что и график. Готовый
// период запоминается насовсем, свой — до закрытия вкладки, чтобы назавтра не открылся
// вчерашний участок
export function loadPeriod(fallback = '1h') {
  try {
    const p = JSON.parse(sessionStorage.getItem(SESSION));
    if (p && (p.range !== 'custom' || (p.from && p.to && p.from < p.to))) return p;
  } catch { /* недоступно */ }
  const range = recall('period', fallback);
  return { range: RANGES.some((r) => r[0] === range) ? range : '1h', from: null, to: null };
}

export function savePeriod(p) {
  try { sessionStorage.setItem(SESSION, JSON.stringify(p)); } catch { /* недоступно */ }
  if (p.range !== 'custom') remember('period', p.range);
}

// get() — текущий период страницы; onPreset(key) — выбран готовый период;
// onCustom(from, to) — свой, в секундах; tail — что поставить после кнопки «Показать»
export function periodPicker({ get, onPreset, onCustom, tail = null }) {
  const segs = el('div', { class: 'segs', role: 'group', 'aria-label': 'Период' });
  const from = el('input', { type: 'datetime-local', 'aria-label': 'Начало периода' });
  const to = el('input', { type: 'datetime-local', 'aria-label': 'Конец периода' });
  // Ошибку пишем у полей, а не всплывающим уведомлением
  const error = el('span', { class: 'period-error', role: 'alert', hidden: true });
  const box = el('span', { class: 'row custom-range', style: 'gap:6px' },
    el('span', { class: 'muted' }, 'с'), from, el('span', { class: 'muted' }, 'по'), to,
    el('button', { class: 'small', type: 'button', onclick: () => apply() }, 'Показать'),
    tail, error);
  let editing = false;          // нажата «свой», но период ещё не применён

  function apply() {
    const a = from.value ? new Date(from.value).getTime() / 1000 : null;
    const b = to.value ? new Date(to.value).getTime() / 1000 : Date.now() / 1000;
    if (!a || a >= b) {
      error.textContent = 'Начало периода должно быть раньше конца';
      error.hidden = false;
      from.setAttribute('aria-invalid', 'true');
      from.focus();
      return;
    }
    editing = false;
    onCustom(a, b);
  }

  function draw() {
    const p = get();
    keepFocus(segs, () => {
      clear(segs);
      for (const [key, label] of RANGES) {
        const on = p.range === key && !editing;
        segs.append(el('button', { class: `seg small${on ? ' on' : ''}`, type: 'button',
          dataset: { key }, 'aria-pressed': String(on),
          onclick: () => { editing = false; onPreset(key); } }, label));
      }
      const own = p.range === 'custom' || editing;
      segs.append(el('button', { class: `seg small${own ? ' on' : ''}`, type: 'button',
        dataset: { key: 'custom' }, 'aria-pressed': String(own), 'aria-expanded': String(own),
        title: 'Задать начало и конец периода',
        onclick: () => { editing = true; draw(); from.focus(); } }, 'свой'));
    });
    box.hidden = !(p.range === 'custom' || editing);
    const [a, b] = spanOf(p);
    from.value = localInput(a);
    to.value = localInput(b);
    error.hidden = true;
    from.removeAttribute('aria-invalid');
  }

  const calendar = calendarPicker((a, b) => { editing = false; onCustom(a, b); });
  return { segs, box, draw, calendar, reset() { editing = false; } };
}
