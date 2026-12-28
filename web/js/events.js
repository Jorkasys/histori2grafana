import { hashParams, el, clear, get, post, confirmDialog, fail, shared, grafanaBase, toast, num } from './core.js';
import { field, input, number, select, tagPicker, button, iso, date } from './balance_fields.js';
import { table } from './system.js';
import { metricCards } from './metrics.js';

const kinds = {run:'Работа', wait:'Ожидание', stop:'Остановка', other:'Другое', alarm:'Предупреждение'};
const colors = {run:'#19856d',wait:'#b98729',stop:'#c84e44',other:'#367ec1',alarm:'#9148be'};
const ops = {gt:'>',ge:'≥',lt:'<',le:'≤',eq:'=',ne:'≠'};
const hint = (...body) => el('p',{class:'hint'},...body);
const section = (name,...body) => el('section',{class:'card'},el('h2',{},name),...body);
const local = (ms) => {
  const d = new Date(ms);
  return new Date(ms-d.getTimezoneOffset()*60000).toISOString().slice(0,16);
};
const duration = (s) => s == null ? '—' : s<60 ? num(s)+' с' : num(s/60)+' мин';
const grafana = (uid,from,to,text,params={}) => el('a',{target:'_blank',rel:'noopener',
  href:grafanaBase(shared.info)+'/d/'+uid+'/detail?'+new URLSearchParams({
    from:Date.parse(from),to:Date.parse(to),...params})},text);

function condition(data, index, remove) {
  const name = input(data.name,{required:true,maxlength:100});
  const kind = select(Object.entries(kinds),data.kind || 'run');
  const op = select(Object.entries(ops),data.op || 'gt');
  const tag = tagPicker('Сигнал',data.tag_id);
  tag.input.required = true;
  const threshold = number(data.threshold ?? 0,{required:true});
  const priority = number(data.priority ?? (index+1)*10,{min:1,max:999,step:1,required:true});
  const color = input(data.color || colors[kind.value],{type:'color'});
  const description = input(data.description,{maxlength:300});
  const delays = ['confirm_s','minimum_s','release_s'].map((key) =>
    number(data[key] ?? 0,{min:0,max:3600,step:1,required:true}));
  kind.onchange = () => { color.value = colors[kind.value]; priority.disabled = kind.value==='alarm'; };
  priority.disabled = kind.value==='alarm';
  const node = el('fieldset',{class:'balance-component event-rule'},el('legend',{},'Условие'),
    el('div',{class:'fields'},field('Название состояния',name),field('Категория',kind),
      field('Приоритет',priority),field('Цвет',color)),
    el('div',{class:'fields'},tag.node,field('Сравнение',op),field('Порог после преобразования',threshold)),
    el('details',{open:delays.some((d) => +d.value>0)},el('summary',{},'Задержки и описание'),
      el('div',{class:'fields'},field('Подтверждение, с',delays[0]),field('Минимум, с',delays[1]),
        field('Подавлять разрывы короче, с',delays[2]),field('Описание',description))),
    button('Убрать условие',remove));
  return {node, read:() => ({name:name.value.trim(),kind:kind.value,op:op.value,tag_id:tag.value(),
    threshold:threshold.valueAsNumber,priority:+priority.value,color:color.value,description:description.value,
    confirm_s:+delays[0].value,minimum_s:+delays[1].value,release_s:+delays[2].value})};
}

function editor(asset, current, onSave) {
  const definition = current?.definition || {};
  const rules = new Set();
  const list = el('div',{class:'grid'});
  function add(data) {
    const item = condition(data,rules.size,() => {
      item.node.remove(); rules.delete(item); list.dispatchEvent(new Event('input',{bubbles:true}));
    });
    list.append(item.node);
    rules.add(item);
    list.dispatchEvent(new Event('input',{bubbles:true}));
  }
  (definition.rules || [{}]).forEach(add);
  const short = number(definition.short_s ?? 60,{min:0,max:3600,step:1,required:true});
  const enabled = input('',{type:'checkbox',checked:definition.enabled!==false});
  const save = el('button',{class:'primary',type:'submit'},'Сохранить правила');
  const note = el('div',{role:'alert'});
  const form = el('form',{class:'grid'},hint('Меньший приоритет по номеру выигрывает при совпадении. Предупреждения считаются независимо. Без подходящего состояния или при плохом качестве выводится «Неизвестно».'),
    el('div',{class:'row'},field('Краткая остановка до, с',short),el('label',{},enabled,' Вести журнал')),
    list,el('div',{class:'row'},button('Добавить условие',() => {
      if (rules.size<16) add({});
      else toast('Допустимо до 16 условий на объект');
    }),save,el('a',{href:'#/tags'},'Паспорта тегов')),note);
  form.onsubmit = async (e) => {
    e.preventDefault();
    const rows = [...rules].map((r) => r.read());
    const states = rows.filter((r) => r.kind!=='alarm');
    if (!states.length || new Set(states.map((r) => r.priority)).size!==states.length) {
      note.textContent = 'Задайте хотя бы одно состояние и разные приоритеты состояний.';
      return;
    }
    if (new Set(rows.map((r) => r.name.toLowerCase())).size!==rows.length) {
      note.textContent = 'Названия условий должны различаться.';
      return;
    }
    if (current && !await confirmDialog('Сохранить новую версию?',
      'Журнал покажет новую версию. Для проверки прошлого периода запустите пересчёт. Старые правила и комментарии сохранятся.', 'Сохранить')) return;
    save.disabled = true;
    try {
      await post('/v2/states',{asset_id:asset,short_s:+short.value,enabled:enabled.checked,
        rules:rows,previous_version:current?.version || 0});
      await onSave();
    } catch (error) { note.textContent = error.message; }
    finally { save.disabled = false; }
  };
  return form;
}

function track(data,definition,drill) {
  const {start,end,shares} = data.summary;
  const first = Date.parse(start), size = Date.parse(end)-first;
  const palette = new Map(definition.rules.map((r) => [r.name,r.color]));
  const bar = el('div',{class:'state-bar',role:'group','aria-label':'Состояния за период'});
  const dot = (name) => palette.get(name) || '#88929c';
  for (const r of data.items) {
    if (r.kind==='alarm') continue;
    const a = Math.max(0,Date.parse(r.starts_at)-first), b = Math.min(size,Date.parse(r.ends_at)-first);
    if (b <= a) continue;
    const label = r.name + ' · ' + date(first+a) + ' — ' + date(first+b);
    const link = drill(r);
    // Те же ссылки есть в таблице с названиями и длительностями.
    link.tabIndex = -1;
    link.title = label + ' · ' + link.textContent;
    link.setAttribute('aria-label', link.title);
    link.textContent = '';
    link.style.left = 100*a/size+'%';
    link.style.width = 100*(b-a)/size+'%';
    link.style.background = dot(r.name);
    bar.append(link);
  }
  const marks = Array.from({length:5}, (_,i) => {
    const time = new Date(first + size * i / 4);
    return el('time', {title:date(time),style:'left:'+(i * 25)+'%'}, time.toLocaleString('ru', {
      ...(size >= 86400000 ? {day:'2-digit',month:'2-digit'} : {}),
      hour:'2-digit',minute:'2-digit', ...(size < 240000 ? {second:'2-digit'} : {}),
    }));
  });
  return el('div',{},bar,el('div',{class:'ticks'},marks),
    el('div',{class:'row state-key'},Object.entries(shares).map(([name,value]) =>
      el('span',{},el('i',{style:'background:'+dot(name)}),name+' · '+num(value*100)+' %'))));
}

function notesForm(row, refresh) {
  const body = el('textarea',{required:true, maxlength:1500,rows:3,'aria-label':'Комментарий'});
  const confirm = input('',{type:'checkbox',disabled:row.active || row.kind==='unknown'});
  const submit = el('button',{type:'submit',class:'primary'},'Записать');
  const box = el('form',{class:'grid'},el('b',{},row.name+' · '+date(row.starts_at)+' — '+date(row.ends_at)),
    field('Комментарий',body),el('div',{class:'row'},el('label',{},confirm,' Подтвердить причину'),
    submit,button('Отмена',() => box.remove())));
  box.onsubmit = async (e) => {
    e.preventDefault();
    submit.disabled = true;
    try {
      await post('/v2/events/'+row.event_id+'/comments',{body:body.value,confirmed:confirm.checked,
        start:row.starts_at,end:row.ends_at});
      box.remove();
      await refresh();
    } catch (error) { fail(error); }
    finally { submit.disabled = false; }
  };
  return box;
}

export async function eventsPage(view) {
  const [assets,calendars,boards] = await Promise.all([get('/v2/assets'),get('/v2/calendars'),get('/v2/dashboards')]);
  const actions = el('div',{class:'row'});
  view.append(el('div',{class:'page-head'}, el('h1',{},'Состояния и события'),actions));
  if (!assets.items.length) {
    view.append(el('p',{},'Сначала создайте объект в разделе ',el('a',{href:'#/assets'},'Объекты'),'.'));
    return;
  }
  const asset = select(assets.items.map((a) => [a.asset_id,a.name+' · #'+a.asset_id]));
  const params = hashParams();
  if (assets.items.some(a => String(a.asset_id) === params.get('asset'))) asset.value = params.get('asset');
  const until = Date.parse(params.get('at')) || Date.now();
  const calendar = select([['','Без расписания'],...calendars.items.filter((c) => !c.archived)
    .map((c) => [c.calendar_id,c.name])]);
  const boundary = ms => params.has('at')
    ? new Date(ms-new Date(ms).getTimezoneOffset()*60000).toISOString().slice(0,23) : local(ms);
  const start = input(boundary(until-86400000),{type:'datetime-local',step:'any',required:true});
  const end = input(boundary(until),{type:'datetime-local',step:'any',required:true});
  const category = select([['','Все события'],...Object.entries(kinds),['unknown','Неизвестно']]);
  const active = input('',{type:'checkbox'});
  const body = el('div'), content = el('div'), notice = el('div',{role:'status'});
  const controls = el('div',{class:'toolbar'},field('Объект',asset),field('Группировка по сменам',calendar),
    field('Начало периода',start),field('Конец периода',end));
  const settingsBox = el('div', { class:'event-settings' });
  view.append(controls,settingsBox,notice,body);
  let current, dirty = false, request = 0, selected = asset.value;
  const leave = () => !dirty || confirmDialog('Правила изменены','Несохранённые условия будут потеряны.','Продолжить');
  const period = () => ({asset_id:+asset.value,start:iso(start),end:iso(end),
    ...(calendar.value ? {calendar_id:+calendar.value} : {})});
  async function refresh(queue=false) {
    if (!current?.enabled) return;
    const id = ++request;
    clear(content);
    try {
      if (!start.reportValidity() || !end.reportValidity()) return;
      const p = period();
      if (queue) await post('/v2/events/recalculate',p);
      const [data,notes] = await Promise.all([get('/v2/events?'+new URLSearchParams(p)),
        get('/v2/events/'+asset.value+'/comments')]);
      if (id!==request) return;
      if (current.version!==data.version) throw Error('Версия правил изменилась. Обновите страницу.');
      notice.textContent = queue ? 'Период добавлен в очередь. Через несколько секунд нажмите «Обновить».' : '';
      draw(data,notes.items);
    } catch(error) { if (id===request) notice.textContent = error.message; }
  }
  async function load() {
    const id = ++request;
    current = null;
    clear(actions); clear(settingsBox); clear(body); clear(content); clear(notice);
    const result = await get('/v2/states/'+asset.value+'/versions');
    if (id!==request) return;
    current = result.items[0];
    const form = editor(+asset.value,current,async () => {
      dirty = false;
      toast('Правила сохранены','ok');
      await load();
    });
    form.oninput = () => { dirty=true; };
    const settings = el('details',{class:'card',open:!current?.enabled},
      el('summary',{},'Правила объекта'+(current ? ' · версия '+current.version : '')),form,
      result.items.length>1 && el('details',{},el('summary',{},'История правил'),
        table(['Версия','Сохранено','Условия'],result.items.map((r) => [r.version,date(r.created_at),
          r.definition.rules.map((s) => s.name+' · #'+s.tag_id+' '+ops[s.op]+' '+s.threshold).join(', ')]))));
    settingsBox.append(settings);
    if (!current?.enabled) return;
    actions.append(button('Обновить',() => refresh()),
      button('Последние сутки',() => { start.value=local(Date.now()-86400000); end.value=local(Date.now()); refresh(); }),
      button('Пересчитать период',() => refresh(true)),el('a',{href:'#/boards'},'Панели Grafana'));
    body.append(content);
    await refresh();
  }
  asset.onchange = async () => {
    if (!await leave()) { asset.value=selected; return; }
    dirty=false;
    selected=asset.value;
    load().catch(fail);
  };
  calendar.onchange = start.onchange = end.onchange = () => refresh();

  function draw(data,notes) {
    const s = data.summary;
    const m = (name,seconds) => ({name,value:seconds==null ? null : seconds/60,unit:'мин'});
    const rules = current.definition.rules;
    const uid = 'h2g-events-'+asset.value;
    const published = boards.items.some((x) => x.uid===uid);
    const warning = data.days.filter((x) => x.conflict_s>0 || x.error);
    const tags = [...new Set(rules.map(x => 't'+x.tag_id))];
    function drill(r) {
      const first = Math.max(Date.parse(s.start),Date.parse(r.starts_at));
      const last = Math.min(Date.parse(s.end),Date.parse(r.ends_at));
      if (published) return grafana(uid,new Date(first).toISOString(),new Date(last).toISOString(),'Grafana',{'var-calendar':calendar.value || 0});
      const url = new URLSearchParams({p:[tags.slice(0,8),tags.slice(8)].filter(a => a.length)
        .map(a => a.join('.')).join('~'),range:'custom',
        from:first/1000,to:last/1000});
      return el('a',{href:'#/charts?'+url},'Графики');
    }
    const summary = el('section', { class:'event-summary' });
    content.append(summary);
    summary.append(el('div',{class:'row'},el('h2',{class:'section-title'},'Состояния за период'),
      published && grafana(uid,s.start,s.end,'Открыть в Grafana',{'var-calendar':calendar.value || 0})),
      s.pending_s>0 ? el('div',{class:'note'},'Пока не рассчитано — '+duration(s.pending_s)+'. Для прошлых дат нажмите «Пересчитать период».') : '',
      ...warning.map((x) => el('div',{class:'note'},x.day+' UTC · '+(x.error ||
        'Совпадение условий за сутки — '+duration(x.conflict_s)+'. Применён приоритет.'))),
      track(data,current.definition,drill),
      metricCards([m('Остановки',s.coverage ? s.durations.stop : null),m('Ожидание',s.coverage ? s.durations.wait || 0 : null),
        m('Неизвестно',s.durations.unknown),{name:'Покрытие',value:s.coverage*100,unit:'%'}]),
      !s.coverage ? hint('Нет подтверждённых интервалов для анализа остановок.') :
      hint('Остановок в периоде — '+s.stop_count+', кратких — '+s.short_count+
        '. Средняя длительность — '+duration(s.average_s)+', максимум — '+duration(s.longest_s)+
        '. Без подтверждения причины — '+duration(s.unconfirmed_s)+'.'));
    if (calendar.value) content.append(section('Смены в выбранном периоде',data.shifts.length ?
        table(['Смена','Начало','Конец','Остановки','Из них в перерыв','Ожидание','Неизвестно'],
          data.shifts.map((x) => [x.name,date(x.start),date(x.end),duration(x.durations.stop),
            duration(x.planned_stop_s),duration(x.durations.wait || 0),duration(x.durations.unknown)])) :
        hint('В выбранном интервале нет смен.')));
    const journal = el('div'), note = el('div');
    let limit = 100;
    function list() {
      const rows = data.items.filter((r) => (!category.value || r.kind===category.value) && (!active.checked || r.active)).reverse();
      clear(journal).append(hint('Записей — '+rows.length+'. Время местное. Интервалы разделены в 00:00 UTC.'),
        table(['Начало','Конец','Событие','В периоде','Причина','Разбор','Комментарий'],
        rows.slice(0,limit).map((r) => {
          const first = Math.max(Date.parse(s.start),Date.parse(r.starts_at));
          const last = Math.min(Date.parse(s.end),Date.parse(r.ends_at));
          const color = rules.find(rule => rule.name === r.name)?.color || '#88929c';
          return [date(r.starts_at),r.active ? 'Активно' : date(r.ends_at),el('span',{class:'state-key'},el('i',{style:'background:'+color}),r.name),duration((last-first)/1000),
            r.reason || (r.confirmed ? 'Подтверждена' : '—'), drill(r),button('Добавить · '+r.notes,() => {
                clear(note).append(notesForm(r,refresh)); note.querySelector('textarea').focus();
              })];
        })),...(rows.length>limit ? [button('Ещё 100',() => { limit+=100; list(); })] : []));
    }
    category.onchange = active.onchange = list;
    list();
    category.setAttribute('aria-label','Фильтр');
    content.append(el('section',{class:'card event-journal'},
      el('div',{class:'row'},el('h2',{},'Журнал событий'),category,
        el('label',{class:'check'},active,'Только активные')),note,journal));
    if (notes.length) content.append(section('Комментарии · последние 500',
      table(['Дата','Версия','Событие','Исходный интервал','Запись','Связь'],
        notes.map((n) => [date(n.created_at),n.version,n.name,date(n.starts_at)+' — '+date(n.ends_at),
          (n.confirmed?'Подтверждение · ':'')+n.body,n.retired?'Архив':n.version!==data.version?'Прежняя версия':
          n.starts_at!==n.current_start || n.ends_at!==n.current_end ? 'Границы изменились':'Сохранена']))));
    if (data.balances.length) content.append(section('Отклонения балансов · последние 200',
      table(['Баланс','Начало','Конец','Код','Разбор'],data.balances.map((r) => {
        const detail = 'h2g-investigate-'+r.calculation_id;
        return [r.name,date(r.starts_at),date(r.ends_at),r.reason,boards.items.some((x) => x.uid===detail) ?
          grafana(detail,r.starts_at,r.ends_at,'Grafana',{'var-shift':r.job_id}) : el('a',{href:'#/balances'},'Балансы')];
      }))));
  }
  await load();
  return {leave,destroy:() => { request++; }};
}
