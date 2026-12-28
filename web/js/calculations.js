import { clear, el, get, post, put, fail, toast, confirmDialog } from './core.js';
import { catalogueTable, table } from './system.js';

const MODES = [['manual', 'Вручную'], ['periodic', 'По интервалу'], ['on_data', 'По мере копирования'],
  ['shift', 'После смены'], ['day', 'После производственных суток']];
const STATES = { queued: 'В очереди', running: 'Выполняется', waiting: 'Ожидает данных',
  done: 'Завершено', error: 'Ошибка', cancelled: 'Отменено' };
const QUALITY = { GOOD: 'Полный', INCOMPLETE: 'Неполный', MISSING: 'Без значения', PARTIAL: 'Частичный' };
const date = (x) => x ? new Date(x).toLocaleString('ru') : '—';
const local = (ms) => {
  const d = new Date(ms);
  return new Date(ms - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};
const field = (label, node) => el('label', { class: 'field' }, label, node);
const button = (text, onclick) => el('button', { type: 'button', class: 'small', onclick }, text);

export async function calculationsPage(view) {
  const catalogue = el('div', {});
  const workspace = el('div', { class: 'calculation-form' });
  const jobs = el('div', {});
  const scripts = await get('/scripts');
  const calendars = (await get('/v2/calendars')).items;
  let active = null;
  let dirty = false;
  const leave = () => !dirty || confirmDialog('Формула изменена', 'Изменения будут потеряны.', 'Продолжить');

  view.append(el('div', { class: 'page-head' }, el('h1', {}, 'Расчётные показатели'),
    button('Обновить состояние', async () => {
      await list();
      if (active) await renderJobs(active);
    }), el('button', { class: 'primary', type: 'button', onclick: async () => {
      if (await leave()) open(null);
    } }, 'Новый показатель')), catalogue, workspace, jobs);

  async function list() {
    try {
      const { items } = await get('/v2/calculations');
      clear(catalogue).append(items.length ? catalogueTable(
        ['Показатель', 'Режим', 'Версия', 'Последнее окно', 'Значение', 'Состояние'],
        items.map((item) => [button(item.name, async () => {
          if (await leave()) open(item);
        }), MODES.find(([x]) => x === item.options.mode)?.[1], item.version, date(item.ends_at),
          item.value == null ? '—' : [item.value, item.options.unit].join(' '),
          item.enabled ? [STATES[item.state] || 'Нет заданий', QUALITY[item.quality], item.detail]
            .filter(Boolean).join(' · ') : 'Приостановлен'])) : el('p', { class: 'hint' }, 'Сохраните первый показатель.'));
      return items;
    } catch (e) { fail(e); return []; }
  }

  function open(item) {
    active = item?.calculation_id ?? null;
    clear(jobs);
    dirty = false;
    const opt = item?.options || {};
    const name = el('input', { required: true, maxlength: 100, value: item?.name });
    const description = el('input', { maxlength: 1000, value: opt.description || '' });
    const output = el('input', { required: true, maxlength: 200, value: opt.output || 'Итог' });
    const unit = el('input', { maxlength: 32, value: opt.unit || '' });
    const mode = el('select', {}, MODES.map(([value, label]) => el('option', { value }, label)));
    mode.value = opt.mode || 'manual';
    const minutes = el('input', { type: 'number', min: 1, max: 1440, value: opt.minutes || 60, required: true });
    const initial = el('input', { type: 'number', min: 0, max: 400, value: opt.history_days || 0, required: true });
    const coverage = el('input', { type: 'number', min: 0.01, max: 100, step: 'any', required: true,
      value: (opt.min_coverage ?? 1) * 100 });
    const calendar = el('select', {}, el('option', { value: '' }, 'Выбрать'),
      calendars.map((x) => el('option', { value: x.calendar_id }, x.name)));
    calendar.value = opt.calendar_id || '';
    const code = el('textarea', { rows: 8, maxlength: 20000, spellcheck: 'false',
      style: 'font-family:var(--code)', value: item?.code || 'stat(1, "Итог")' });
    const saved = el('select', { 'aria-label': 'Сохранённый скрипт' }, el('option', { value: '' }, 'Выбрать скрипт'),
      scripts.items.map((x) => el('option', { value: x.script_id }, x.name)));
    const note = el('p', { role: 'status' });
    const submit = el('button', { class: 'primary' }, item ? 'Сохранить версию' : 'Создать показатель');
    const minuteField = field('Шаг, мин', minutes);
    const calField = field('Календарь', calendar);
    const historyField = field('Глубина начального расчёта, дни', initial);
    const visible = () => {
      minuteField.hidden = !['periodic', 'on_data'].includes(mode.value);
      calField.hidden = !['shift', 'day'].includes(mode.value);
      calendar.required = !calField.hidden;
      historyField.hidden = mode.value === 'manual';
    };
    mode.onchange = visible;
    visible();
    const form = el('form', { class: 'card', oninput: () => { dirty = true; },
      onsubmit: async (e) => {
        e.preventDefault();
        submit.disabled = true;
        const body = { name: name.value, output: output.value, code: code.value, unit: unit.value,
          description: description.value, mode: mode.value, minutes: minutes.valueAsNumber,
          calendar_id: Number(calendar.value) || null,
          history_days: initial.valueAsNumber, min_coverage: coverage.valueAsNumber / 100 };
        try {
          const result = await (item ? put('/v2/calculations/' + active, body) : post('/v2/calculations', body));
          const updated = await list();
          const found = updated.find((r) => r.calculation_id === result.calculation_id);
          if (found) open(found);
          toast('Формула сохранена', 'ok');
        } catch (error) { note.textContent = error.message; }
        finally { submit.disabled = false; }
      } }, el('h2', {}, item ? 'Настройка · ID ' + active : 'Новый показатель'),
    el('div', { class: 'fields' }, field('Название', name), field('Описание', description), field('Подпись в stat()', output),
      field('Единица', unit), field('Режим', mode), minuteField, calField, historyField,
      field('Минимальное общее покрытие, %', coverage)),
    el('div', { class: 'toolbar', style: 'margin-top:12px' }, saved, button('Вставить скрипт', () => {
      const source = scripts.items.find((x) => String(x.script_id) === saved.value);
      if (source) { code.setRangeText(source.code, code.selectionStart, code.selectionEnd, 'end'); dirty = true; }
    })),
    field('Формула', code),
    el('p', { class: 'hint' }, 'Итог должен совпадать с подписью числового stat(). Для ссылки на другой расчёт используйте calc(ID).'),
    submit, note);
    clear(workspace).append(form);
    if (catalogue.querySelector('table')) form.scrollIntoView({ block: 'start' });
    if (!active) return;
    const key = active;
    const start = el('input', { type: 'datetime-local', value: local(Date.now() - 86400000),
      'aria-label': 'Начало пересчёта' });
    const end = el('input', { type: 'datetime-local', value: local(Date.now()), 'aria-label': 'Конец пересчёта' });
    const jobStatus = el('p', { role: 'status' });
    const versions = el('details', {}, el('summary', {}, 'Версии формулы'));
    versions.ontoggle = async () => {
      if (!versions.open || versions.children.length > 1) return;
      try {
        const { items } = await get('/v2/calculations/' + key + '/versions');
        versions.append(...items.map((v) => el('details', {},
          el('summary', {}, '№ ' + v.version + ' · ' + date(v.created_at)), el('pre', { class: 'output' }, v.code))));
      } catch (e) { fail(e); }
    };
    workspace.append(el('section', { class: 'card' }, el('h2', {}, 'Пересчёт'),
      el('div', { class: 'row recalc-window' }, start, end, button('Поставить в очередь', async () => {
        try {
          const res = await post('/v2/calculations/' + key + '/jobs',
            { start: new Date(start.value).toISOString(), end: new Date(end.value).toISOString() });
          jobStatus.textContent = 'Окон в очереди · ' + res.windows;
          await renderJobs(key);
        } catch (e) { jobStatus.textContent = e.message; }
      }), button(item.enabled ? 'Приостановить' : 'Возобновить', async () => {
        if (!(await leave())) return;
        try {
          await put('/v2/calculations/' + key + '/enabled?value=' + !item.enabled, {});
          open((await list()).find((x) => x.calculation_id === key));
        } catch (e) { fail(e); }
      })), jobStatus, versions));
    renderJobs(key);
  }

  async function renderJobs(key) {
    try {
      const { items } = await get('/v2/calculations/' + key + '/jobs');
      if (active !== key) return;
      clear(jobs).append(el('h2', { class: 'section-title' }, 'Последние задания'),
        table(['Версия', 'С', 'До', 'Состояние', 'Итог', 'Покрытие', 'Доступно до', 'Сообщение', 'Действие'],
          items.map((x) => [x.version, date(x.starts_at), date(x.ends_at),
            x.freshness === 'stale' && x.state === 'done' ? 'Итог устарел' : STATES[x.state],
            x.state === 'done' ? x.value ?? '—' : '—', x.coverage == null ? '—' : (100 * x.coverage).toFixed(1) + '%',
            date(x.available_until), x.detail || QUALITY[x.quality] || '',
            ['queued', 'running', 'waiting'].includes(x.state) ? button('Отменить', async () => {
              try {
                await post('/v2/calculations/' + key + '/jobs/' + x.job_id + '/cancel');
                await renderJobs(key);
              } catch (e) { fail(e); }
            }) : ''])));
    } catch (e) { fail(e); }
  }
  if (!(await list()).length) open(null);
  return { leave };
}
