import { clear, el, get } from './core.js';

export const field = (label, node) => {
  node.setAttribute('aria-label', label);
  return el('label', { class: 'field' }, label, node);
};
export const input = (value, attrs = {}) => el('input', { ...attrs, value: value ?? '' });
export const number = (value, attrs = {}) => input(value, { type: 'number', step: 'any', ...attrs });
export const numeric = (node) => node.value === '' ? null : node.valueAsNumber;
export const button = (text, onclick) => el('button', { type: 'button', class: 'small', onclick }, text);
export const select = (items, value) => {
  const node = el('select', {}, items.map(([id, name]) => el('option', { value: id }, name)));
  if (value != null) node.value = String(value);
  return node;
};
export const date = (x) => x ? new Date(x).toLocaleString('ru') : '—';
const local = (ms) => {
  const d = new Date(ms);
  return new Date(ms - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};
export const iso = (node) => new Date(node.value).toISOString();
export const roles = { inlet: 'Вход', outlet: 'Выход', stock: 'Запас' };
export const methods = { flow: 'Интеграл расхода', counter: 'Приращение счётчика',
  events: 'Сумма событий', stock: 'Изменение запаса' };
export const states = { queued: 'В очереди', waiting: 'Ожидает архива',
  error: 'Ошибка', running: 'Выполняется', cancelled: 'Отменён', done: 'Рассчитан',
  GOOD: 'Полный', INCOMPLETE: 'Недостаточно данных', PARTIAL: 'Частичный баланс' };

export function tagPicker(label, id, includeText = false) {
  const query = input('', { type: 'search', placeholder: 'Имя или описание', 'aria-label': 'Поиск ' + label });
  const result = select([['', 'Выбрать тег'], ...(id ? [[id, '#' + id]] : [])], id);
  const hint = el('small', { class: 'muted', role: 'status' });
  let timer = 0;
  let generation = 0;
  async function resolve() {
    const current = ++generation;
    try {
      const url = '/tags?' + new URLSearchParams({ q: query.value.trim(), limit: 30 });
      const { items } = await get(url);
      if (current !== generation) return;
      const previous = result.selectedOptions[0];
      const tags = includeText ? items : items.filter((t) => t.datatype !== 'string');
      clear(result).append(el('option', { value: '' }, 'Выбрать тег'));
      if (previous?.value && !tags.some((t) => String(t.tag_id) === previous.value)) result.append(previous);
      result.append(...tags.map((t) => el('option', { value: t.tag_id },
        t.name + ' · ' + (t.source ? t.source + ' · ' : '') + '#' + t.tag_id + (t.unit ? ' · ' + t.unit : ''))));
      if (previous?.value) result.value = previous.value;
      hint.textContent = tags.length ? '' : 'Подходящих тегов нет';
    } catch (e) { hint.textContent = e.message; }
  }
  query.oninput = () => { clearTimeout(timer); timer = setTimeout(resolve, 200); };
  result.onfocus = () => { if (result.options.length <= 2) resolve(); };
  if (id) get('/v2/tag-profiles/' + id).then((t) => {
    const item = [...result.options].find((o) => o.value === String(id));
    if (item) item.textContent = t.name + ' · ' + (t.source_id ? t.source_id + ' · ' : '') + '#' + id;
  }).catch((e) => { hint.textContent = e.message; });
  return { node: el('div', { class:'tag-choice' }, field(label, result), query, hint),
    input: result, value: () => Number(result.value) || null };
}

export function componentEditor(data, remove) {
  const name = input(data.name, { required: true, maxlength: 100 });
  const role = select(Object.entries(roles), data.role || 'inlet');
  const mode = select(Object.entries(methods).filter(([id]) => id !== 'stock'),
    data.method && data.method !== 'stock' ? data.method : 'flow');
  const unit = select([], data.unit);
  const tag = tagPicker('Источник', data.tag_id);
  tag.input.required = true;
  const factor = number(data.factor ?? 1, { required: true, min: 0.000000001 });
  const gate = tagPicker('Условие', data.gate_id);
  const gateValue = number(data.gate_value ?? 1);
  const counter = select([['strict','Неоднозначное уменьшение'],['zero','Сброс до нуля'],
    ['wrap','Переполнение'],['correction','Отрицательная поправка']], data.counter_mode);
  const modulus = number(data.modulus, { min: 0.000000001 });
  const bias = number(data.bias ?? 0);
  const absolute = number(data.uncertainty_abs, { min: 0 });
  const relative = number(data.uncertainty_rel, { min: 0 });
  const group = input(data.uncertainty_group, { maxlength: 64 });
  const source = input(data.uncertainty_source, { maxlength: 200 });
  const condition = el('div', { class: 'fields' }, gate.node, field('Включать при значении', gateValue));
  const counterRules = el('div', { class: 'fields' }, field('Правило счётчика', counter), field('Модуль', modulus));
  function redraw() {
    const current = unit.value || data.unit;
    const method = role.value === 'stock' ? 'stock' : mode.value;
    mode.disabled = method === 'stock';
    condition.hidden = !['flow', 'events'].includes(method);
    counterRules.hidden = method !== 'counter';
    modulus.required = method === 'counter' && counter.value === 'wrap';
    const units = ['g','kg','t','L','m3'];
    const values = method === 'flow' ? units.flatMap((u) => ['h','min','s'].map((t) => u+'/'+t)) : units;
    clear(unit).append(...values.map((u) => el('option', { value: u }, u)));
    unit.value = values.includes(current) ? current : method === 'flow' ? 'kg/h' : 'kg';
  }
  role.onchange = mode.onchange = counter.onchange = redraw;
  redraw();
  const node = el('fieldset', { class: 'balance-component' }, el('legend', {}, 'Составляющая'),
    el('div', { class: 'fields' }, field('Название', name), field('Роль', role), field('Метод', mode),
      tag.node, field('Единица тега', unit), field('Коэффициент', factor)),
    el('details', { open: Boolean(data.gate_id || data.modulus || data.bias) },
      el('summary', {}, 'Условия, поправка и неопределённость'), condition, counterRules,
      el('div', { class: 'fields' }, field('Смещение в единицах баланса', bias),
        field('Стандартная абсолютная неопределённость', absolute),
        field('Стандартная относительная неопределённость, %', relative),
        field('Группа связанных погрешностей', group), field('Основание оценки', source))),
    button('Убрать составляющую', remove));
  return { node, read() {
    const method = role.value === 'stock' ? 'stock' : mode.value;
    return { name: name.value, role: role.value, method, unit: unit.value,
      tag_id: tag.value(), factor: factor.valueAsNumber, bias: numeric(bias) ?? 0,
      gate_id: ['flow','events'].includes(method) ? gate.value() : null, gate_value: numeric(gateValue) ?? 1,
      counter_mode: method === 'counter' ? counter.value : 'strict',
      modulus: method === 'counter' && counter.value === 'wrap' ? numeric(modulus) : null,
      uncertainty_abs: numeric(absolute), uncertainty_rel: numeric(relative),
      uncertainty_group: group.value, uncertainty_source: source.value };
  } };
}

export function periodPicker(calendar) {
  const a = input(local(Date.now()-86400000), { type: 'datetime-local', required: true });
  const b = input(local(Date.now()), { type: 'datetime-local', required: true });
  const pick = select([['', 'Выбрать смену']]);
  pick.setAttribute('aria-label','Завершённые смены');
  const note = el('span', { role: 'status' });
  pick.onchange = () => {
    if (!pick.value) return;
    const [start, end] = pick.value.split('|');
    a.value = local(Date.parse(start));
    b.value = local(Date.parse(end));
  };
  async function load() {
    const key = calendar.value;
    try {
      const search = Date.parse(a.value);
      const params = new URLSearchParams({calendar_id:key,
        from:new Date(search-86400000).toISOString(),to:new Date(search+7*86400000).toISOString()});
      const { items } = await get('/v2/shifts?' + params);
      const shifts = items.filter((x) => Date.parse(x.ends_at) <= Date.now());
      clear(pick).append(el('option', {value:''}, 'Выбрать смену'),
        ...shifts.map((x) => el('option',{value:x.starts_at+'|'+x.ends_at},date(x.starts_at)+' · '+x.shift_name)));
      note.textContent = shifts.length ? '' : 'Завершённых смен на эту неделю нет';
    } catch (e) { note.textContent = e.message; }
  }
  return { node: el('div', { class:'toolbar' }, field('Начало проверки', a), field('Конец проверки', b),
    button('Найти смены возле даты начала', load), pick, note),
    window: () => ({start:iso(a),end:iso(b)}) };
}
