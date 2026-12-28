import { clear, confirmDialog, el, get, put, tagValue } from './core.js';
import { table } from './system.js';

const KINDS = [
  ['analog', 'Аналоговая величина'], ['flow', 'Расход'], ['stock', 'Запас'],
  ['counter', 'Счётчик'], ['state', 'Состояние'], ['event', 'Событие'],
  ['identifier', 'Идентификатор'], ['category', 'Категория'],
];
const MODES = [['unknown', 'Не подтверждён'], ['on_change', 'По изменению'],
  ['periodic', 'Периодически'], ['event', 'События']];
const QUALITY = {
  GOOD: 'Действительно', BAD: 'Плохое качество', MISSING: 'Нет значения', STALE: 'Устарело',
  OUT_OF_RANGE: 'Вне диапазона', UNSYNCED: 'Не скопировано', ESTIMATED: 'Оценка', UNKNOWN: 'Не подтверждено',
};
const PAGE_SIZE = 50;

const clock = (ts) => ts == null ? '—' : new Date(ts * 1000).toLocaleString('ru');
const inputDate = (date) => new Date(date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);

export async function tagsPage(view) {
  const list = el('section', { class: 'card tag-list' });
  const detail = el('section', { class: 'card tag-detail', hidden: true });
  const search = el('input', { type: 'search', placeholder: 'Имя или описание', 'aria-label': 'Поиск тега' });
  const source = el('select', { 'aria-label': 'Источник Historian' }, el('option', { value: '' }, 'Все источники'));
  const sources = await get('/sources');
  for (const item of sources.items) {
    source.append(el('option', { value: item.id }, item.id === 'main' ? 'Основной' : item.id));
  }
  source.onchange = () => { offset = 0; load(); };
  const form = el('form', { class: 'search-tags', onsubmit: (event) => {
    event.preventDefault();
    offset = 0;
    load();
  } }, search, source, el('button', { class:'primary' }, 'Найти'));
  let offset = 0;
  let selected = 0, request = 0, dirty = false;
  const leave = () => !dirty || confirmDialog('Паспорт изменён',
    'Несохранённые изменения паспорта будут потеряны.', 'Продолжить');
  view.append(el('h1', {}, 'Паспорта тегов'), form, list, detail);

  async function load() {
    const version = ++request;
    try {
      const data = await get(`/tags?${new URLSearchParams({
        q: search.value.trim(), offset, limit: PAGE_SIZE, inactive: 'true', ...(source.value ? { source: source.value } : {}),
      })}`);
      if (request !== version) return;
      const prev = el('button', { type: 'button', disabled: offset === 0,
        onclick: () => { offset -= PAGE_SIZE; load(); } }, 'Назад');
      const next = el('button', { type: 'button', disabled: offset + PAGE_SIZE >= data.total,
        onclick: () => { offset += PAGE_SIZE; load(); } }, 'Далее');
      clear(list).append(data.items.length ? table(['Тег', 'Источник', 'Значение', 'Единица', 'Последняя запись', 'Анализ'], data.items.map((row) => [
        el('button', { type: 'button', class: 'small', onclick: e => open(row.tag_id, e.currentTarget) }, row.name),
        row.source === 'main' ? 'Основной' : row.source, tagValue({ ...row, unit: '' }),
        row.unit || '—', row.ts ? new Date(row.ts).toLocaleString('ru') : '—',
        el('a', { href: '#/charts?ids=' + row.tag_id }, 'График'),
      ])) : el('p', { class: 'muted' }, 'Теги не найдены. Проверьте имя и выбранный источник.'),
      el('div', { class: 'row' }, prev, data.total ? (offset + 1) + '–' + (offset + data.items.length) + ' из ' + data.total : 'Нет записей', next));
    } catch (error) {
      if (request === version) list.textContent = error.message;
    }
  }

  async function open(id, trigger) {
    selected = id;
    const top = window.scrollY;
    form.hidden = list.hidden = true;
    detail.hidden = false;
    const back = el('button', { type:'button', class:'link', onclick:async () => {
      if (!await leave()) return;
      dirty = false;
      selected = 0;
      clear(detail).hidden = true;
      form.hidden = list.hidden = false;
      scrollTo(0, top);
      (trigger.isConnected ? trigger : search).focus({ preventScroll:true });
    } }, 'К списку тегов');
    const body = el('div', {}, 'Загрузка паспорта…');
    clear(detail).append(el('div', { class:'row' }, back, el('span', { class:'spacer' }),
      el('a', { href:'#/charts?ids=' + id }, 'Открыть график')), body);
    scrollTo(0, 0);
    back.focus({ preventScroll:true });
    try {
      const item = await get('/v2/tag-profiles/' + id);
      if (id !== selected) return;
      clear(body).append(el('h2', {}, item.name), profileForm(item, value => { if (id === selected && body.isConnected) dirty = value; }), qualityForm(id));
    } catch (error) {
      body.textContent = error.message;
    }
  }
  await load();
  const beforeUnload = e => { if (dirty) e.preventDefault(); };
  window.addEventListener('beforeunload', beforeUnload);
  return { leave, destroy: () => window.removeEventListener('beforeunload', beforeUnload) };
}

function profileForm(item, mark) {
  const spec = item.profile || {};
  const fields = {};
  const note = el('p', { 'aria-live': 'polite' });
  const label = (name, title, control, value) => {
    fields[name] = control;
    control.value = value;
    return el('label', { class: 'field' }, el('span', {}, title), control);
  };
  const input = (name, title, type = 'text', fallback = '') => label(name, title,
    el('input', { type, step: type === 'number' ? 'any' : null }), spec[name] ?? fallback);
  const select = (name, title, values) => label(name, title, el('select', {},
    values.map(([value, text]) => el('option', { value }, text))), spec[name] || values[0][0]);
  const save = el('button', { class:'primary' }, 'Сохранить паспорт');
  let revision = 0;
  return el('form', { oninput: () => { revision++; mark(true); note.textContent = ''; }, onsubmit: async (event) => {
    event.preventDefault();
    const sent = revision;
    save.disabled = true;
    try {
      await put(`/v2/tag-profiles/${item.tag_id}`, Object.fromEntries(
        Object.entries(fields).map(([key, field]) => [
          key, field.type === 'number' ? (field.value === '' ? null : field.valueAsNumber) : field.value,
        ])));
      if (sent === revision) {
        mark(false);
        note.textContent = 'Паспорт сохранён.';
      } else note.textContent = 'Паспорт сохранён. Есть более свежие правки.';
    } catch (error) {
      note.textContent = error.message;
    } finally {
      save.disabled = false;
    }
  } }, el('div', { class: 'fields' }, input('label', 'Название'), input('description', 'Описание'),
    input('unit', 'Единица после преобразования', 'text', item.unit || '')),
  el('div', { class: 'fields' }, select('kind', 'Тип величины', KINDS), select('archive', 'Архивирование', MODES)),
  el('div', { class: 'fields profile-rules' }, input('scale', 'Коэффициент', 'number', 1),
    input('offset', 'Смещение', 'number', 0), input('minimum', 'Минимум', 'number'),
    input('maximum', 'Максимум', 'number'), input('max_age_s', 'Допустимая давность, с', 'number')),
  el('p', { class: 'hint' }, 'Проверка применяет коэффициент и смещение к копии ряда. '
    + 'Для периодической записи задайте допустимую давность.'), save, note);
}

function qualityForm(id) {
  const from = el('input', { type: 'datetime-local', required: true, 'aria-label': 'Начало',
    value: inputDate(new Date(Date.now() - 3600000)) });
  const to = el('input', { type: 'datetime-local', required: true, 'aria-label': 'Конец', value: inputDate(new Date()) });
  const result = el('div', { 'aria-live': 'polite' });
  const check = el('button', {}, 'Проверить');
  return el('form', { onsubmit: async (event) => {
    event.preventDefault();
    check.disabled = true;
    try {
      const q = new URLSearchParams({ from: new Date(from.value).toISOString(), to: new Date(to.value).toISOString() });
      const data = await get(`/v2/quality/${id}?${q}`);
      const label = data.coverage_type === 'archive' ? 'Прочитано из архива' : 'Достоверное время';
      clear(result).append(el('p', {}, `${label} ${(data.coverage * 100).toFixed(1)}%. Скопировано до ${clock(data.synced_until)}.`),
        data.coverage_type === 'archive' && el('p', {}, `Записей с неподтверждённым качеством ${data.bad_samples}.`),
        table(['С', 'До', 'Качество', 'График'], data.intervals.slice(0, 100).map(([a, b, status]) => [
          clock(a), clock(b), QUALITY[status],
          el('a', { href: `#/charts?p=t${id}&range=custom&from=${a}&to=${b}` }, 'Открыть'),
        ])), data.intervals.length > 100 && el('p', {}, 'Показаны первые 100 интервалов. Сократите период для детализации.'));
    } catch (error) {
      result.textContent = error.message;
    } finally {
      check.disabled = false;
    }
  } }, el('h2', {}, 'Проверка периода'), el('div', { class: 'row' }, from, to, check), result);
}
