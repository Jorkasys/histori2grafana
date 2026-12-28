import { clear, el, get, post, confirmDialog, grafanaBase, shared, fail } from './core.js';
import { catalogueTable, table } from './system.js';
import { field, input, number, numeric, button, select, iso } from './balance_fields.js';

const endpoint = '/v2/dashboards';
const types = {
  stat: 'Число', timeseries: 'График', table: 'Таблица', gauge: 'Шкала',
  bargauge: 'Полоса', barchart: 'Столбцы', 'state-timeline': 'Лента качества',
  heatmap: 'Тепловая карта', canvas: 'Число на холсте', text: 'Пояснение',
};
const periods = {
  dashboard: 'Период дашборда', last: 'Последние N минут', current: 'Текущая смена',
  previous: 'Предыдущая смена', day: 'Производственные сутки',
  fixed: 'Фиксированные даты', offset: 'Сдвиг назад на N минут',
};
const needsBalance = (id) => ['balance','compare','overview','investigate'].includes(id);
const hint = (...text) => el('p', {class:'hint'}, ...text);
const openLink = (row) => el('a', {href:grafanaBase(shared.info)+row.path, target:'_blank', rel:'noopener'}, row.title);

function metricEditor(metrics, calendars, remove) {
  const metric = select(metrics.map((m) => [m.calculation_id, m.name + (m.unit ? ' · '+m.unit : '')]));
  const kind = select(Object.entries(types).filter(([id]) => id !== 'text'));
  const period = select(Object.entries(periods));
  const calendar = select(calendars.filter((c) => !c.archived).map((c) => [c.calendar_id,c.name]));
  const minutes = number(60, {min:1, max:576000, step:1, required:true});
  const dates = Array.from({length:2}, () => input('', {type:'datetime-local',required:true}));
  const min = number(0, {required:true});
  const max = number(100, {required:true});
  const fields = el('div', {class:'fields'});
  function draw() {
    const axis = ['timeseries','heatmap','state-timeline'].includes(kind.value);
    if (axis) period.value = 'dashboard';
    period.disabled = axis;
    clear(fields).append(field('Показатель',metric), field('Вид панели',kind), field('Период',period));
    if (['gauge','bargauge'].includes(kind.value)) fields.append(field('Минимум',min),field('Максимум',max));
    if (['last','offset'].includes(period.value)) fields.append(field('Минуты',minutes));
    if (['previous','current','day'].includes(period.value)) {
      calendar.required = true;
      fields.append(field('Календарь',calendar));
      if (!calendar.options.length) fields.append(el('a',{href:'#/calendar'},'Создать календарь'));
    }
    if (period.value === 'fixed') fields.append(field('Начало по времени браузера',dates[0]),
      field('Конец по времени браузера',dates[1]));
  }
  kind.onchange = period.onchange = draw;
  draw();
  const node = el('div', {class:'board-metric'}, fields, button('Убрать',remove));
  function read() {
    const spec = {calculation_id:+metric.value, kind:kind.value, period:period.value};
    if (fields.contains(min)) {
      if (!(numeric(min)<numeric(max))) throw Error('Максимум должен быть больше минимума.');
      Object.assign(spec, {minimum:numeric(min), maximum:numeric(max)});
    }
    if (fields.contains(minutes)) spec.minutes = numeric(minutes);
    if (fields.contains(calendar)) spec.calendar_id = +calendar.value;
    if (fields.contains(dates[0])) {
      const ms = Date.parse(dates[1].value)-Date.parse(dates[0].value);
      if (!(ms>0 && ms<=400*86400000)) throw Error('Выберите интервал от одной минуты до 400 суток.');
      Object.assign(spec, {start:iso(dates[0]),end:iso(dates[1])});
    }
    return spec;
  }
  return {node, read};
}

export async function boardsPage(view) {
  const [data, balances, calendars, states] = await Promise.all([
    get(endpoint),get('/v2/balances'),get('/v2/calendars'),get('/v2/states')]);
  const asset = select(states.items.filter((r) => r.enabled).map((r) => [r.asset_id, r.name+' · #'+r.asset_id]));
  const active = balances.items.filter((b) => b.enabled);
  const template = select(Object.entries(data.templates), active.length ? 'balance' : 'sources');
  const balance = select(active.map((b) => [b.calculation_id, [b.name,b.asset,b.material].join(' · ')]));
  const title = input('', {maxlength:100,placeholder:'По шаблону'});
  const header = el('div', {class:'fields'});
  const guidance = el('div');
  const extra = el('div', {class:'grid'});
  const editors = new Set();
  const preview = el('div', {'aria-live':'polite'});
  const result = el('div', {role:'status'});
  const inventory = el('section', {class:'card'});
  const add = button('Добавить показатель', () => {
    const editor = metricEditor(data.metrics, calendars.items, () => {
      editor.node.remove();
      editors.delete(editor);
      add.disabled = false;
      reset();
    });
    editors.add(editor);
    extra.append(editor.node);
    add.disabled = editors.size >= 12;
    reset();
  });
  const publish = el('button', {class:'primary',type:'submit'}, 'Опубликовать');
  const copy = button('Создать личную копию', () => submit('copy'));
  const inspect = button('Посмотреть состав', () => submit('preview'));
  const form = el('form',{class:'card grid',oninput:reset,onsubmit:(e) => {
    e.preventDefault();
    submit('publish');
  }},header,guidance,el('div',{class:'row'},el('h2',{},'Дополнительные панели'),
    data.metrics.length ? add : el('a',{href:'#/calculations'},'Создать расчёт')),
    hint('Числа показывают последний итог с проверкой качества. После изменения формулы опубликуйте эти панели заново. Для независимого периода выберите число, шкалу, таблицу, холст или столбцы.'),
    extra,el('div',{class:'row'},publish,inspect,copy),preview,result);
  view.append(el('h1',{},'Панели Grafana'),
    el('p',{class:'lead'},'Соберите дашборд из локальных расчётов. Для ручных изменений в Grafana создайте личную копию.'),
    form,inventory);

  function reset() { clear(preview); clear(result); }
  function draw() {
    const needs = needsBalance(template.value);
    title.required = template.value === 'metric';
    title.placeholder = title.required ? 'Укажите название' : 'По шаблону';
    clear(header).append(field('Шаблон',template));
    if (needs && active.length) header.append(field('Баланс',balance));
    const events = template.value==='events';
    if (events && asset.options.length) header.append(field('Объект',asset));
    header.append(field('Название дашборда',title));
    clear(guidance);
    if (events && !asset.options.length) guidance.append(el('a',{href:'#/events'},'Настроить состояния объекта'));
    else if (events) guidance.append(hint('Дашборд работает без календаря. Для сравнения смен выберите расписание в Grafana.'));
    else if (needs && !active.length) guidance.append(el('a',{href:'#/balances'},'Настроить первый баланс'));
    else if (needs) guidance.append(hint('В Grafana выберите смену. Для текущей смены видна готовность архива. Итог появится после закрытия и расчёта. Переход к расследованию сохраняет интервал.'));
    else if (title.required) guidance.append(hint('Добавьте хотя бы один показатель. Название определяет, какой дашборд будет обновлён.'));
    else guidance.append(hint('Состояние источников и очереди обновляется каждые 30 секунд. Снимок приложения старше 90 секунд отмечается как устаревший.'));
    for (const control of [publish,inspect,copy]) control.disabled = (needs && !active.length) || (events && !asset.options.length);
  }
  template.onchange = draw;
  function show({items, invalid}) {
    data.items = items;
    clear(inventory).append(el('h2',{},'Опубликованные дашборды'),
      ...(invalid.length ? [el('div',{class:'note bad'},'Проверьте файлы в папке дашбордов — '+invalid.join(', '))] : []),
      hint('В Grafana они находятся в папке «Сохранённые». Личные копии доступны пользователям с правами на эту папку.'),
      items.length ? catalogueTable(['Открыть в Grafana','Управление','Версия файла'],items.map((row) =>
        [openLink(row),row.copy ? 'Копия в Grafana' : 'Приложение',row.version])) : hint('Пока нет опубликованных шаблонов.'));
  }
  async function submit(action) {
    if (!form.reportValidity()) return;
    reset();
    for (const control of [publish,inspect,copy]) control.disabled = true;
    try {
      const body = {template:template.value,title:title.value.trim(),panels:[...editors].map((e) => e.read())};
      if (needsBalance(template.value)) body.balance_id = +balance.value;
      if (template.value==='events') body.asset_id = +asset.value;
      const info = await post(endpoint+'/preview',body);
      if (action === 'preview') {
        preview.append(el('h2',{},info.title),table(['Панель','Вид'],info.panels.map((p) => [p.title,types[p.type]])));
        return;
      }
      const existing = data.items.find((row) => row.uid === info.uid);
      if (action === 'copy') body.copy = true;
      else if (existing) {
        if (!await confirmDialog('Заменить «'+existing.title+'»?',
          'Текущий файл будет сохранён в истории. Все панели будут собраны заново. Личные копии сохранятся.', 'Заменить')) return;
        body.replace_revision = existing.revision;
      }
      const saved = await post(endpoint,body);
      result.append(el('div',{class:'note'},'Файл сохранён. Дайте Grafana несколько секунд на загрузку. ',openLink(saved)));
      show(await get(endpoint));
    } catch (error) {
      result.append(el('div',{class:'note bad'},error.message));
      if (error.message.includes('Обновите список')) get(endpoint).then(show).catch(fail);
    } finally { draw(); }
  }
  draw();
  show(data);
}
