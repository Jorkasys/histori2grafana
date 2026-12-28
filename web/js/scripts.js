// Страница «Скрипты»: выборки по тегам (пики, пороги, связи). Результат сразу на
// графике; сохранённый скрипт можно положить на любой график страницы «Графики».

import {
  arrowKeys, clear, confirmDialog, dateTime, debounce, del, el, fail, get, keepFocus, num,
  shared, post, put, recall, remember, saveCsv, toast,
} from './core.js';
import { loadPeriod, periodPicker, savePeriod, spanOf } from './period.js';
import { PENS, Trend, moveLooks } from './trend.js';
import { metricCards } from './metrics.js';
import { editorTools, revisionTools } from './editor.js';

const STORE = 'scripts';
const iso = (seconds) => new Date(seconds * 1000).toISOString();

const BLANK = '# Новый скрипт. Например:\n# t = tag("имя тега")\n# show(peaks(t, level=80), "пики")\n';

const EXAMPLES = [
  { name: 'Итоги по сменам', calendar: true, code: (a, calendar) => `# Укажите календарь и проверьте паспорт сигнала.
x = profiled(${JSON.stringify(a)})
stat(coverage(x), "Покрытие", "%")
show(aggregate_shift(x, "mean", calendar=${JSON.stringify(calendar)}), "Среднее за полные смены")
` },
  { name: 'Среднее по дням и неделям', code: (a) => `t = tag("${a}")
show(aggregate(t, "day", "time_mean", tz="Europe/Moscow"), "По суткам")
show(aggregate(t, "week", "time_mean", tz="Europe/Moscow"), "По неделям")
` },
  { name: 'Накопленные отклонения', code: (a) => `# Укажите опорное значение. В расчёт входит каждая запись.
target = 50
d = samples(${JSON.stringify(a)}) - target
show(cum_sum(d), "Суммарное отклонение")
show(cum_sum(clip(d, low=0)), "Выше цели")
show(cum_sum(clip(-d, low=0)), "Ниже цели")
stat(sum(d), "Итог за период")
stat(sum(clip(d, low=0)), "Сумма превышений")
stat(sum(clip(-d, low=0)), "Сумма снижений")
` },
  { name: 'Одно число за период', code: (a) => `# stat показывает число карточкой в приложении и отдаёт его в Grafana.
# Замените mean(t) нужным расчётом. Для sum используйте отдельные события/записи.
t = tag("${a}")
stat(mean(t), "Среднее за период")
` },
  { name: 'Значение в момент включения', code: (a, _b, run) => `# Когда один тег переходит из 0 в 1, запоминаем значение другого
# и держим его до следующего включения: на графике получаются ступени
run = tag("${run}")
value = tag("${a}")
on = crossings(run, 0.5, "up")
show(hold(where(value, on)), "значение при включении")
print("включений за период:", count(on))
` },
  { name: 'Пики выше порога', code: (a) => `# Пики выше уровня, который превышают лишь 5 % значений,
# не чаще одного за 10 минут. Уровень можно задать числом: level = 80
t = tag("${a}")
level = quantile(t, 0.95)
p = peaks(t, level=level, distance="10m")
show(t)
show(p, "пики")
print("уровень:", level)
print("пиков за период:", count(p))
` },
  { name: 'Выше порога и сколько времени', code: (a) => `# Участки выше порога и общее время над ним.
# Порог можно задать числом: limit = 80
t = tag("${a}")
limit = quantile(t, 0.8)
show(t)
show(const(limit, t), "порог")
show(above(t, limit), "выше порога")
print("порог:", limit)
print("выше порога всего, ч:", duration(t > limit))
print("пересечений снизу вверх:", count(crossings(t, limit, "up")))
` },
  { name: 'Разность двух тегов', code: (a, b) => `# Например, приход и расход: разность и её среднее
a = tag("${a}")
b = tag("${b}")
d = a - b
show(d, "разность")
show(smooth(d, "15m"), "среднее за 15 мин")
print("средняя разность:", mean(d))
` },
  { name: 'Связь тегов и модель', code: (a, b) => `# Как один тег зависит от другого: корреляция и линейная модель
y = tag("${a}")
x = tag("${b}")
print("корреляция:", corr(y, x))
show(y)
show(fit(y, x), "модель")
` },
];

export async function scriptsPage(view) {
  const sandbox = shared.user.role==='analyst';
  const saved = recall(STORE, {});
  let list = [];
  let help = [];
  let current = { script_id: null };
  let dirty = false;
  // Период общий со страницей «Графики»: скрипт считается за то же окно времени
  let span = loadPeriod(saved.range);
  let trend = null;

  // --- разметка ---------------------------------------------------------------
  const savedList = el('ul', { class: 'script-list' });
  const examples = el('ul', { class: 'script-list' });
  const nameInput = el('input', { id: 'script-name',
    placeholder: 'Например, итог за период' });
  const btnSave = el('button', { type: 'button', onclick: () => save(),
    title: 'Сохранить скрипт (Ctrl+S)' }, 'Сохранить');
  const btnDelete = el('button', { class: 'danger', type: 'button', onclick: () => remove() },
    'Удалить');
  const tagSearch = el('input', { type: 'search', placeholder: 'Вставить тег: начните вводить имя',
    'aria-label': 'Вставить тег в скрипт', autocomplete: 'off' });
  const suggest = el('div', { class: 'suggest-list', hidden: true, id: 'tag-suggest' });
  tagSearch.setAttribute('aria-controls', 'tag-suggest');
  const picker = periodPicker({ get: () => span, onPreset: (key) => setPeriod({ range: key }),
    onCustom: (from, to) => setPeriod({ range: 'custom', from, to }) });
  const gutter = el('pre', { class: 'gutter', 'aria-hidden': 'true' });
  const code = el('textarea', { spellcheck: 'false', autocomplete: 'off', autocapitalize: 'off',
    'aria-label': 'Текст скрипта', 'aria-describedby': 'code-keys' });
  const codeKeys = el('span', { class: 'muted', id: 'code-keys' }, 'Ctrl+Enter выполняет, ' +
    (sandbox?'':'Ctrl+S сохраняет, ')+'Tab вставляет отступ. Выйти из редактора с клавиатуры: Esc, затем Tab.');
  const btnRun = el('button', { class: 'primary', type: 'button', onclick: () => run() },
    'Выполнить');
  const runState = el('span', { class: 'muted', role: 'status' });
  const errorBox = el('div', {});
  const chartBox = el('div', {});
  const outputBox = el('div', {});
  const eventsBox = el('div', {});
  const reference = el('div', { class: 'reference' });
  const editor = editorTools(code, () => help);
  const revisions = revisionTools(() => current, code, (old) => run(old));
  const duplicate = el('button', { type: 'button', class: 'small', onclick: () => {
    current = { script_id: null };
    nameInput.value += ' (копия)';
    markDirty();
    drawList();
    nameInput.focus();
  } }, 'Создать копию');

  view.append(
    el('div', { class: 'page-head' }, el('h1', {}, 'Скрипты'),
      el('a', { href: 'help/scripts.html', target: '_blank', rel: 'noopener' }, 'Руководство по скриптам'),
      el('button', { type: 'button', onclick: () => open(null) }, 'Новый скрипт')),
    el('div', { class: 'scripts-layout' },
      el('aside', {},
        el('p', { class: 'side-title' }, 'Сохранённые'),
        savedList,
        el('p', { class: 'side-title' }, 'Примеры'),
        examples),
      el('section', {},
        el('div', { class: 'toolbar', style: 'align-items:flex-end' },
          el('label', { class: 'name-field', for: 'script-name' },
            el('span', { class: 'side-title' }, 'Название · для папки укажите Папка/Имя'), nameInput),
          sandbox ? el('span',{class:'muted'},'Проверка формулы без сохранения') : [btnSave, duplicate, btnDelete]),
        el('div', { class: 'toolbar' },
          el('div', { class: 'suggest', style: 'flex:1;min-width:240px' }, tagSearch, suggest),
          picker.segs, picker.calendar, picker.box),
        el('div', { class: 'editor' }, gutter, editor.box),
        editor.choices,
        el('div', { class: 'toolbar', style: 'margin-top:12px' }, btnRun, editor.format,
          el('span', { class: 'muted' }, 'Ctrl+Пробел — функции'), runState),
        el('p', { class: 'editor-keys' }, codeKeys),
        revisions,
        // Ошибка сразу под кнопкой «Выполнить», а не за справкой
        errorBox,
        // Справка рядом с редактором, а не под результатами
        el('details', { class: 'card reference-box' },
          el('summary', {}, 'Справка: что можно писать в скрипте'),
          el('p', { class: 'hint' }, 'Язык похож на Python. Строка без присваивания показывает ' +
            'результат: ряд — на графике, число — карточкой. stat(число, "подпись", "ед.") ' +
            'задаёт единицу показателя для приложения и Grafana. Комментарии — после #. Дробные числа ' +
            'в скрипте пишутся через точку (60.5), а вывод показывает их по-русски, с запятой. ' +
            'Подробно, с примерами и разбором ошибок — в ',
          el('a', { href: 'help/scripts.html', target: '_blank', rel: 'noopener' },
            'руководстве для начинающих'), '.'),
          reference),
        chartBox, outputBox, eventsBox)),
  );

  // --- редактор ----------------------------------------------------------------
  function drawGutter(errorLine = null) {
    editor.render();
    const n = code.value.split('\n').length;
    clear(gutter);
    for (let i = 1; i <= n; i += 1) {
      gutter.append(i === errorLine ? el('span', { class: 'err' }, String(i)) : String(i),
        i < n ? '\n' : '');
    }
    gutter.scrollTop = code.scrollTop;
  }

  function markDirty() {
    dirty = true;
    keep();
  }

  function keep() {
    remember(STORE, { id: current.script_id,
      draft: dirty ? { name: nameInput.value, code: code.value } : null });
  }

  code.addEventListener('input', () => { markDirty(); drawGutter(); });
  code.addEventListener('scroll', () => { gutter.scrollTop = code.scrollTop; });
  let escaped = false;
  code.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      run();
    } else if (e.key === 'Tab' && !e.shiftKey && !e.ctrlKey && !e.altKey) {
      // Tab вставляет отступ; Esc, затем Tab — уйти из редактора к следующей кнопке
      if (escaped) return;
      e.preventDefault();
      code.setRangeText('    ', code.selectionStart, code.selectionEnd, 'end');
      markDirty();
      drawGutter();
    }
    escaped = e.key === 'Escape';
  });
  // Ctrl+S сохраняет скрипт, а не страницу браузера
  for (const node of [code, nameInput]) {
    node.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && (e.key === 's' || e.key === 'ы' || e.code === 'KeyS')) {
        e.preventDefault();
        save();
      }
    });
  }
  nameInput.addEventListener('input', markDirty);

  // --- вставка тега ---------------------------------------------------------------
  let options = [];
  async function lookup() {
    const q = tagSearch.value.trim();
    if (!q) {
      suggest.hidden = true;
      return;
    }
    try {
      const data = await get(`/tags?${new URLSearchParams({ q, limit: 12 })}`);
      options = data.items.filter((t) => t.datatype !== 'string');
      clear(suggest);
      for (const t of options) {
        suggest.append(el('button', { type: 'button', onmousedown: (e) => e.preventDefault(),
          onclick: () => insertTag(t.name) }, t.name,
        t.description ? el('span', { class: 'desc' }, t.description) : null));
      }
      if (!options.length) suggest.append(el('p', { class: 'muted', style: 'margin:8px 10px' },
        'Числовых тегов с таким именем нет'));
      suggest.hidden = false;
    } catch (error) { fail(error); }
  }

  function insertTag(name) {
    code.focus();
    code.setRangeText(`tag(${JSON.stringify(name)})`, code.selectionStart, code.selectionEnd, 'end');
    tagSearch.value = '';
    suggest.hidden = true;
    markDirty();
    drawGutter();
  }

  tagSearch.addEventListener('input', debounce(lookup, 250));
  tagSearch.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && options.length && !suggest.hidden) {
      e.preventDefault();
      insertTag(options[0].name);
    } else if (e.key === 'ArrowDown' && !suggest.hidden) {
      // Стрелка вниз — в список вариантов, там стрелками и Enter
      const first = suggest.querySelector('button');
      if (first) {
        e.preventDefault();
        first.focus();
      }
    } else if (e.key === 'Escape') {
      suggest.hidden = true;
    }
  });
  arrowKeys(suggest, 'button');
  suggest.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      suggest.hidden = true;
      tagSearch.focus();
    } else if (e.key === 'ArrowUp' && document.activeElement === suggest.querySelector('button')) {
      tagSearch.focus();
    }
  });
  // Список прячется, когда фокус ушёл и из поля, и из вариантов
  const hideSoon = () => setTimeout(() => {
    if (!suggest.contains(document.activeElement) && document.activeElement !== tagSearch) {
      suggest.hidden = true;
    }
  }, 150);
  tagSearch.addEventListener('blur', hideSoon);
  suggest.addEventListener('focusout', hideSoon);

  // --- период ----------------------------------------------------------------------
  const drawPeriod = () => picker.draw();

  // Новый период — результат сразу пересчитывается, как на странице «Графики»
  function setPeriod(next) {
    if (next.range !== 'custom' && span.range === next.range) return;
    span = { from: null, to: null, ...next };
    savePeriod(span);
    drawPeriod();
    if (code.value.trim()) run();
  }

  const period = () => spanOf(span);

  // --- список скриптов ---------------------------------------------------------------
  function drawList() {
    keepFocus(savedList, () => {
      clear(savedList);
      const groups = new Map();
      for (const s of list) {
        const on = s.script_id === current.script_id;
        const path = s.name.indexOf('/');
        const folder = path > 0 && path < s.name.length - 1 ? s.name.slice(0, path) : '';
        if (folder && !groups.has(folder)) {
          const contents = el('ul', { class: 'script-list' });
          groups.set(folder, contents);
          savedList.append(el('li', {}, el('details', { open: true }, el('summary', {}, folder), contents)));
        }
        (groups.get(folder) || savedList).append(el('li', {}, el('button', {
          type: 'button', class: on ? 'on' : '', dataset: { key: String(s.script_id) },
          'aria-current': on ? 'true' : null, onclick: () => open(s),
        }, folder ? s.name.slice(path + 1) : s.name)));
      }
      if (!list.length) savedList.append(el('li', { class: 'muted', style: 'padding:7px 4px' },
        'Пока ни одного'));
    });
    clear(examples);
    for (const ex of EXAMPLES) {
      examples.append(el('li', {}, el('button', { type: 'button', onclick: () => example(ex) },
        ex.name)));
    }
    btnDelete.hidden = !current.script_id;
    duplicate.hidden = revisions.hidden = !current.script_id;
    revisions.open = false;
    editor.choices.hidden = true;
  }

  async function confirmLeave() {
    return !dirty || confirmDialog('Изменения не сохранены',
      'Текст скрипта изменён и не сохранён. Если продолжить, изменения пропадут.',
      'Продолжить без сохранения');
  }

  async function open(script) {
    if (!(await confirmLeave())) return;
    current = script ? { ...script } : { script_id: null };
    nameInput.value = script ? script.name : '';
    code.value = script ? script.code : BLANK;
    dirty = false;
    keep();
    drawGutter();
    drawList();
    clearResults();
    if (script) run();
  }

  async function example(ex) {
    if (!(await confirmLeave())) return;
    let names = ['имя тега', 'имя второго тега'];
    try {
      const data = await get('/tags?limit=50');
      const numeric = data.items.filter((t) => t.datatype === 'float64').map((t) => t.name);
      if (numeric.length) names = [numeric[0], numeric[1] || numeric[0]];
      const flags = data.items.filter((t) => t.datatype === 'bool').map((t) => t.name);
      names.push(flags[0] || 'имя дискретного тега');
    } catch { /* останутся заглушки */ }
    if (ex.calendar) {
      try {
        const { items } = await get('/v2/calendars');
        const calendar = items.find((c) => !c.archived);
        if (!calendar) {
          fail(new Error('Сначала создайте календарь смен.'));
          return;
        }
        names[1] = calendar.name;
      } catch (e) { fail(e); return; }
    }
    current = { script_id: null };
    nameInput.value = ex.name;
    code.value = ex.code(...names);
    dirty = true;
    keep();
    drawGutter();
    drawList();
    clearResults();
    run();
  }

  async function refreshList() {
    const data = await get('/scripts');
    list = data.items;
    help = data.help;
    drawList();
  }

  async function save() {
    if (sandbox) return toast('Сохранять общие скрипты может инженер или администратор');
    const name = nameInput.value.trim();
    if (!name) {
      fail(new Error('Укажите название скрипта'));
      nameInput.focus();
      return;
    }
    try {
      btnSave.disabled = true;
      const body = { name, code: code.value };
      const result = current.script_id ? await put(`/scripts/${current.script_id}`, body)
        : await post('/scripts', body);
      if (!current.script_id) moveLooks('n:', `s:${result.script_id}:`);
      current = result;
      dirty = false;
      keep();
      await refreshList();
      toast('Скрипт сохранён', 'ok');
    } catch (error) { fail(error); } finally { btnSave.disabled = false; }
  }

  async function remove() {
    if (!current.script_id) return;
    const ok = await confirmDialog(`Удалить скрипт «${current.name}»?`,
      'Скрипт пропадёт и с графиков, куда он был добавлен. Данные тегов не меняются.',
      'Удалить скрипт');
    if (!ok) return;
    try {
      await del(`/scripts/${current.script_id}`);
      dirty = false;
      current = { script_id: null };
      await refreshList();
      await open(null);
      toast('Скрипт удалён', 'ok');
    } catch (error) { fail(error); }
  }

  // --- выполнение -------------------------------------------------------------------
  function clearResults() {
    clear(errorBox);
    clear(outputBox);
    clear(eventsBox);
    runState.textContent = '';
    if (trend) {
      trend.destroy();
      trend = null;
    }
  }

  async function run(previous = null) {
    const [from, to] = period();
    btnRun.disabled = true;
    clear(runState).append(el('span', { class: 'spinner' }), ' Выполняю…');
    clear(errorBox);
    drawGutter();
    try {
      const evaluate = (source) => post('/scripts/run', { code: source, from: iso(from), to: iso(to),
        points: 1200, tz: new Date().getTimezoneOffset() });
      const result = await evaluate(code.value);
      if (typeof previous === 'string') {
        const old = await evaluate(previous);
        for (const key of ['outputs', 'metrics']) {
          result[key] = [result, old].flatMap((data, i) => data[key].map((x) =>
            ({ ...x, name: (i ? 'Версия · ' : 'Редактор · ') + x.name })));
        }
        result.text = [...result.text, ...old.text.map((line) => 'Версия · ' + line)];
        result.elapsed_ms += old.elapsed_ms;
      }
      runState.textContent = `Готово за ${result.elapsed_ms.toLocaleString('ru-RU')} мс`;
      showResult(result, [from, to]);
    } catch (error) {
      // Старый результат рядом с ошибкой сбивает с толку: убираем его
      clearResults();
      const line = (error.message.match(/^строка (\d+)/) || [])[1];
      drawGutter(line ? Number(line) : null);
      runState.textContent = line ? `Ошибка в строке ${line}` : 'Ошибка';
      errorBox.append(el('div', { class: 'note bad', role: 'alert', style: 'margin-top:4px' },
        error.message));
      errorBox.scrollIntoView({ block: 'nearest' });
    } finally {
      btnRun.disabled = false;
    }
  }

  function showResult(result, window) {
    clear(outputBox);
    clear(eventsBox);
    if (result.metrics?.length) outputBox.append(metricCards(result.metrics));
    // Каждая линия своим цветом, события (пики) цветом линии своего тега
    const colors = [];
    const lineOf = new Map();
    result.outputs.forEach((out, k) => {
      if (out.kind === 'events') return;
      colors[k] = PENS[lineOf.size % PENS.length];
      lineOf.set(`o${k}`, colors[k]);
      if (out.source && !lineOf.has(out.source)) lineOf.set(out.source, colors[k]);
    });
    // Пики без своей линии берут следующее свободное перо: первое — синее, а не красное,
    // которое читается как авария
    let spare = lineOf.size;
    result.outputs.forEach((out, k) => {
      if (out.kind !== 'events') return;
      colors[k] = (out.source && lineOf.get(out.source)) || PENS[spare++ % PENS.length];
    });
    const specs = result.outputs.map((out, k) => ({
      key: `o${k}`, look: `${current.script_id ? `s:${current.script_id}` : 'n'}:${out.name}`,
      label: out.name, title: out.name, unit: out.unit || '', bool: out.logical,
      color: colors[k], end: out.end,
      scale: out.unit ? `u:${out.unit}` : out.source ? `src:${out.source}` : `own:${k}`,
      kind: out.kind === 'events' ? 'events' : 'line', t: out.t, v: out.v, count: out.count,
      removable: false,
    }));
    if (specs.length) {
      if (!trend) {
        clear(chartBox);
        trend = new Trend(chartBox, { title: 'Результат', height: 300, sync: 'scripts',
          empty: 'Скрипт ничего не показал' });
        trend.node.style.marginTop = '14px';
      }
      trend.update(specs, window);
    } else if (trend) {
      trend.destroy();
      trend = null;
    }
    if (result.text.length) {
      outputBox.append(el('p', { class: 'side-title', style: 'margin-top:14px' }, 'Вывод'),
        el('pre', { class: 'output' }, result.text.join('\n')));
    }
    if (!specs.length && !result.text.length && !result.metrics?.length) {
      outputBox.append(el('p', { class: 'muted', style: 'margin-top:14px' },
        'Скрипт выполнен, но ничего не показал. Добавьте show(…) или print(…).'));
    }
    for (const out of result.outputs.filter((o) => o.kind === 'events')) {
      const rows = out.t.map((t, i) => [t, out.v[i]]);
      eventsBox.append(el('div', { style: 'margin-top:14px' },
        el('div', { class: 'row', style: 'margin-bottom:6px' },
          el('span', { class: 'side-title', style: 'margin:0' },
            `${out.name}: ${out.count.toLocaleString('ru-RU')} шт.`),
          out.truncated ? el('span', { class: 'muted' }, 'показаны первые 5000') : null,
          el('span', { class: 'spacer' }),
          rows.length ? el('button', { class: 'small', type: 'button', onclick: () => saveCsv(
            `${out.name.replace(/[^\wа-яё -]+/gi, '_').slice(0, 60)}.csv`, ['Время', 'Значение'],
            rows.map(([t, v]) => [dateTime(t), v])) }, 'Скачать CSV') : null),
        rows.length ? el('div', { class: 'table-wrap', style: 'max-height:240px' }, el('table', {},
          el('thead', {}, el('tr', {}, el('th', {}, 'Время'), el('th', {}, 'Значение'))),
          el('tbody', {}, rows.slice(0, 500).map(([t, v]) => el('tr', {},
            el('td', { style: 'width:200px' }, dateTime(t)),
            el('td', {}, v === null ? '—' : `${num(v)}${out.unit ? ` ${out.unit}` : ''}`))))))
          : el('p', { class: 'muted' }, 'За период не найдено')));
    }
  }

  function drawReference() {
    clear(reference);
    for (const h of help) {
      reference.append(el('div', {}, el('code', {}, h.signature), el('p', {}, h.text)));
    }
    reference.append(
      el('div', {}, el('code', {}, '+  -  *  /  **'), el('p', {}, 'Арифметика с рядами и ' +
        'числами. Ряды с разными моментами значений сводятся сами: значение держится до ' +
        'следующего изменения.')),
      el('div', {}, el('code', {}, '>  <  >=  <=  ==  !=  and  or  not'), el('p', {},
        'Условие: 1 — выполняется, 0 — нет. Например, where(t, p > 5 and r == 1).')),
      el('div', {}, el('code', {}, '"30s"  "5m"  "2h"  "1d"'), el('p', {}, 'Интервалы ' +
        '(можно и по-русски: "5мин", "2ч").')));
  }

  // --- запуск -------------------------------------------------------------------------
  drawPeriod();
  try {
    await refreshList();
  } catch (error) { fail(error); }
  drawReference();
  const last = list.find((s) => s.script_id === saved.id);
  if (saved.draft) {
    current = last ? { ...last } : { script_id: null };
    nameInput.value = saved.draft.name;
    code.value = saved.draft.code;
    dirty = true;
  } else if (last) {
    current = { ...last };
    nameInput.value = last.name;
    code.value = last.code;
  } else {
    code.value = BLANK;
  }
  drawGutter();
  drawList();
  if (current.script_id && !dirty) run();

  return {
    async leave() {
      const ok = await confirmLeave();
      if (ok && dirty) {
        // Ушли без сохранения, черновик больше не нужен
        dirty = false;
        keep();
      }
      return ok;
    },
    destroy() {
      if (trend) trend.destroy();
    },
  };
}
