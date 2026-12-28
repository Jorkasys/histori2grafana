import { clear, el, get, post, put, fail, toast, confirmDialog, grafanaBase, shared } from './core.js';
import { table } from './system.js';

const field = (label, input) => el('label', { class: 'field' }, label, input);
const button = (text, onclick) => el('button', { type: 'button', class: 'small', onclick }, text);
const minutes = (clock) => Number(clock.slice(0, 2)) * 60 + Number(clock.slice(3, 5));
const hhmm = (n) => [Math.floor(n / 60) % 24, n % 60].map((x) => String(x).padStart(2, '0')).join(':');
const dateKey = (d) => new Date(+d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const today = () => dateKey(new Date());
const plusDay = (date) => new Date(Date.parse(date) + 86400000).toISOString().slice(0, 10);

export async function calendarPage(view) {
  const selector = el('select', { 'aria-label': 'Календарь' });
  const panel = el('div', {});
  const history = el('div', {});
  const preview = el('section', { class: 'card' });
  let items, dirty = false;
  const leave = () => !dirty || confirmDialog('Расписание изменено',
    'При переходе несохранённые изменения пропадут.', 'Продолжить');
  let active = '';
  selector.onchange = async () => {
    if (await leave()) await open();
    else selector.value = active;
  };
  view.append(el('h1', {}, 'Календарь смен'),
    el('div', { class: 'toolbar' }, selector, button('Новый календарь', async () => {
      if (await leave()) { selector.value = ''; await open(); }
    }), el('a', { href: grafanaBase(shared.info) + '/d/h2g-shifts/', target: '_blank',
      rel: 'noopener' }, 'Открыть смены в Grafana')), history, panel, preview);

  async function load(id) {
    items = (await get('/v2/calendars')).items;
    clear(selector).append(el('option', { value: '' }, 'Создание календаря'),
      ...items.map((item) => el('option', { value: item.calendar_id },
        item.name + (item.archived ? ' (архив)' : ''))));
    selector.value = String(id ?? items[0]?.calendar_id ?? '');
    await open();
  }

  async function open() {
    active = selector.value;
    dirty = false;
    clear(panel);
    clear(history);
    preview.hidden = true;
    const item = items.find((c) => String(c.calendar_id) === active);
    if (!item) {
      panel.append(form(null, null));
      return;
    }
    const path = '/v2/calendars/' + item.calendar_id;
    const versions = (await get(path + '/versions')).items;
    if (selector.value !== String(item.calendar_id)) return;
    const revision = el('select', { 'aria-label': 'Расписание с даты' }, versions.map((v, i) =>
      el('option', { value: i }, 'С ' + v.effective)));
    const render = () => {
      const current = versions[revision.value];
      clear(panel).append(form(item, current));
    };
    revision.onchange = async () => {
      if (await leave()) { dirty = false; render(); }
      else revision.value = panel.firstChild.dataset.version;
    };
    history.append(el('div', { class: 'toolbar' }, field('Версии расписания', revision),
      button(item.archived ? 'Вернуть из архива' : 'В архив', async () => {
        if (!(await leave())) return;
        try {
          await put(path + '/archive?archived=' + !item.archived, {});
          await load(item.calendar_id);
        } catch (e) { fail(e); }
      })));
    render();
    showWindow(item);
  }

  function form(item, version) {
    const name = el('input', { value: item?.name, maxlength: 100, required: true,
      disabled: !!item, placeholder: 'Название календаря' });
    const zone = el('input', { value: item?.zone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
      disabled: !!item, required: true });
    const day = el('input', { type: 'time', value: item?.day_start.slice(0, 5) || '00:00',
      disabled: !!item, required: true });
    const effective = el('input', { type: 'date', required: true,
      value: item ? plusDay(item.latest > today() ? item.latest : today()) : today() });
    const cycle = el('div', {});
    const exceptions = el('div', {});
    const note = el('div', { role: 'alert' });
    const submit = el('button', { class: 'primary' }, item ? 'Сохранить новую версию' : 'Создать календарь');
    const root = el('form', { class: 'card calendar-form', oninput: () => { dirty = true; },
      dataset: { version: history.querySelector('select')?.value || '' } });
    const body = el('fieldset', { disabled: item?.archived });
    root.append(body, note);
    const changed = () => { dirty = true; };
    function addDay(container, shifts, date = null) {
      const group = el('div', { class: 'calendar-day' });
      const dateBox = date === null ? null : el('input', { type: 'date', required: true,
        value: date, 'aria-label': 'Дата исключения' });
      const rows = el('div', {});
      const strip = el('div', { class: 'day-strip', 'aria-hidden': 'true' });
      const offset = (control, end) => {
        const d = (minutes(control.value) - minutes(day.value) + 1440) % 1440;
        return end && d === 0 ? 1440 : d;
      };
      const read = () => Array.from(rows.children, (node) => node.read()).sort((a, b) => a.start-b.start);
      const draw = () => {
        clear(strip);
        for (const s of read()) {
          if (!(s.start < s.end)) continue;
          const part = (a, b, text, cls) => el('span', { class: cls,
            style: 'left:' + a/14.4 + '%;width:' + (b-a)/14.4 + '%' }, text);
          strip.append(part(s.start, s.end, s.name, 'shift-slot'));
          for (const [a, b] of s.breaks) strip.append(part(a, b, '', 'break-slot'));
        }
        if (!rows.children.length) strip.textContent = 'Выходной';
      };
      function addShift(s) {
        const time = (title, offset) => el('input', { type: 'time', required: true,
          'aria-label': title, value: hhmm(minutes(day.value) + offset) });
        const label = el('input', { value: s.name, required: true, 'aria-label': 'Название смены',
          placeholder: 'Название смены', maxlength: 100 });
        const a = time('Начало смены', s.start);
        const b = time('Конец смены', s.end);
        const rests = el('div', {});
        const addRest = ([start, end]) => {
          const left = time('Начало перерыва', start);
          const right = time('Конец перерыва', end);
          const row = el('div', { class: 'row calendar-rest' }, 'Перерыв', left, '—', right,
            button('Убрать', () => { row.remove(); changed(); draw(); }));
          row.read = () => [offset(left), offset(right, true)];
          rests.append(row);
        };
        const row = el('div', {}, el('div', { class: 'row' }, label, a, '—', b,
          button('+ Перерыв', () => { addRest([offset(a), offset(b, true)]); changed(); draw(); }),
          button('Убрать смену', () => { row.remove(); changed(); draw(); })), rests);
        row.read = () => ({ name: label.value, start: offset(a), end: offset(b, true),
          breaks: Array.from(rests.children, (n) => n.read()).sort((x, y) => x[0]-y[0]) });
        rows.append(row);
        (s.breaks || []).forEach(addRest);
      }
      group.read = () => ({ date: dateBox?.value, shifts: read() });
      group.draw = draw;
      group.append(el('div', { class: 'row' }, dateBox || el('strong', { class: 'cycle-number' }),
        button('+ Смена', () => {
          addShift({ name: '', start: read().at(-1)?.end || 0, end: 1440 }); changed(); draw();
        }), button('Убрать день', () => { group.remove(); changed(); })), strip, rows);
      group.oninput = draw;
      container.append(group);
      shifts.forEach(addShift);
      draw();
    }
    day.oninput = () => root.querySelectorAll('.calendar-day').forEach((n) => n.draw());
    body.append(el('div', { class: 'toolbar' }, field('Название', name), field('Часовой пояс', zone),
      field('Начало суток', day), field('Действует с', effective)),
    el('h2', {}, 'Повторяющийся цикл'),
    el('p', { class: 'hint' }, 'Первый день совпадает с датой начала версии. Все смены должны помещаться в производственные сутки. Пустой день считается выходным.'),
    cycle, el('div', { class: 'toolbar' }, button('+ День цикла', () => { addDay(cycle, []); changed(); }),
      button('Повторить день', () => { addDay(cycle, cycle.lastChild?.read().shifts || []); changed(); })),
    el('h2', {}, 'Исключения'),
    el('p', { class: 'hint' }, 'Заменяют один день без сдвига цикла. Перерывы видны на шкале и входят в полный итог смены.'),
    exceptions, button('+ Особая дата', () => { addDay(exceptions, [], effective.value); changed(); }),
    el('hr'), submit);
    (version?.schedule.cycle || [[{ name: 'A', start: 0, end: 1440 }]]).forEach((d) => addDay(cycle, d));
    for (const [date, shifts] of Object.entries(version?.schedule.exceptions || {})) {
      if (!item || date >= effective.value || item.archived) addDay(exceptions, shifts, date);
    }
    if (item) {
      body.prepend(el('p', { class: 'hint' }, 'Основа новой версии — расписание от ' + version.effective +
        '. Сохранённые версии неизменны. Выберите будущую дату позже ' + item.latest + '.'));
    }
    if (item?.archived) submit.hidden = true;
    root.onsubmit = async (e) => {
      e.preventDefault();
      submit.disabled = true;
      try {
        const schedule = { effective: effective.value, cycle: Array.from(cycle.children, (n) => n.read().shifts),
          exceptions: {} };
        for (const row of exceptions.children) {
          const { date, shifts } = row.read();
          if (date in schedule.exceptions) throw new Error('Дата исключения повторяется');
          schedule.exceptions[date] = shifts;
        }
        if (!schedule.cycle.length) throw new Error('Добавьте день цикла');
        const result = item ? await post('/v2/calendars/' + item.calendar_id + '/versions', schedule)
          : await post('/v2/calendars', { name: name.value, zone: zone.value, day_start: day.value, schedule });
        dirty = false;
        await load(result.calendar_id);
        toast('Расписание сохранено', 'ok');
      } catch (err) {
        note.className = 'note bad';
        note.textContent = err.message;
        try { note.textContent = JSON.parse(err.message).map((x) => x.msg.replace('Value error, ', '')).join(' '); }
        catch { /* текстовое сообщение API */ }
      } finally { submit.disabled = false; }
    };
    return root;
  }

  function showWindow(item) {
    const date = el('input', { type: 'date', value: today(), 'aria-label': 'Показать смены с даты' });
    const results = el('div', {});
    const format = (stamp) => new Date(stamp).toLocaleString('ru', { timeZone: item.zone,
      day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
    async function refresh() {
      try {
        const start = Date.parse(date.value);
        const params = new URLSearchParams({ calendar_id: item.calendar_id,
          from: new Date(start - 86400000).toISOString(), to: new Date(start + 9 * 86400000).toISOString() });
        const { items } = await get('/v2/shifts?' + params);
        const rows = items.filter((x) => Date.parse(x.work_date) >= start && Date.parse(x.work_date) < start + 7 * 86400000)
          .map((x) => [x.work_date, x.shift_name, format(x.starts_at), format(x.ends_at),
            (Date.parse(x.ends_at) - Date.parse(x.starts_at)) / 3600000, x.effective]);
        clear(results).append(rows.length ? table(['Сутки', 'Смена', 'Начало', 'Конец', 'Часы', 'Версия'], rows)
          : 'За эту неделю сохранённых смен нет.');
      } catch (e) { results.textContent = e.message; }
    }
    preview.hidden = false;
    clear(preview).append(el('div', { class: 'toolbar' }, el('h2', {}, 'Сохранённые смены за неделю'), date,
      item.zone), results);
    date.onchange = refresh;
    refresh();
  }
  await load();
  return { leave };
}
