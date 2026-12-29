import { clear, el, hashParams, get, post, put, fail, toast, num, confirmDialog } from './core.js';
import { catalogueTable, table } from './system.js';
import { PENS, Trend } from './trend.js';
import { metricCards } from './metrics.js';
import { field, input, number, numeric, button, select, date, tagPicker, componentEditor,
  periodPicker, roles, methods, states } from './balance_fields.js';

const alerts = { QUALITY:'Недостаточно данных', UNSYNCED:'Архив не догружен',
  CHANGE:'Резкое изменение', DEVIATION:'Невязка выше порога', RETURN:'Возврат в пределы',
  RECOVERY:'Измерения снова доступны', DRIFT:'Устойчивое нарастание невязки' };

export async function balancesPage(view, tab = 'balance') {
  const panel = el('div', {});
  const titles = { balance:'Материальные балансы', assets:'Объекты', materials:'Материалы' };
  const actions = el('div', { class:'row' });
  view.append(el('div', { class:'page-head' }, el('h1', {}, titles[tab]), actions), panel);
  function create(label, run) {
    clear(actions).append(el('button', { class:'primary', type:'button', onclick:run }, label));
  }
  let dirty = false;
  let trend;
  const leave = () => !dirty || confirmDialog('Настройки изменены', 'При переходе правки будут потеряны.', 'Продолжить');
  async function activate() {
    if (!(await leave())) return;
    dirty = false;
    trend?.destroy();
    trend = null;
    clear(panel);
    if (tab === 'balance') await balances();
    else if (tab === 'assets') await assets();
    else await materials();
  }

  function formSave(children, label, action) {
    const note = el('p', { role:'status' });
    const commit = el('button', { class:'primary' }, label);
    return el('form', { class:'card', oninput:() => { dirty = true; }, onsubmit:async (e) => {
      e.preventDefault();
      commit.disabled = true;
      try { await action(); } catch (error) { note.textContent = error.message; }
      finally { commit.disabled = false; }
    } }, children, commit, note);
  }

  async function assets() {
    const { items } = await get('/v2/assets');
    const editor = el('div', { class:'catalog-editor' });
    const names = new Map(items.map((a) => [a.asset_id,a]));
    const path = (a) => a.parent_id && names.has(a.parent_id) ? path(names.get(a.parent_id))+' / '+a.name : a.name;
    panel.append(catalogueTable(['Область','Тип','Тегов','Связи'],
      items.map((a) => [button(path(a), async () => { if (await leave()) edit(a); }), a.kind, a.tags.length,
        el('a',{href:'#/links?asset='+a.asset_id},'Открыть связи')])),
      editor);
    if (items.length) create('Новый объект', async () => { if (await leave()) edit(null); });
    function edit(a) {
      dirty = false;
      const name = input(a?.name, { required:true, maxlength:100 });
      const parent = select([['','Без родителя'], ...items.filter((x) => x !== a)
        .map((x) => [x.asset_id,path(x)])], a?.parent_id);
      const kind = input(a?.kind || 'Область', { required:true, maxlength:100 });
      const description = input(a?.description, { maxlength:1000 });
      clear(editor).append(formSave(el('div', { class:'fields' }, field('Название объекта',name),
        field('Родитель',parent),field('Тип',kind),field('Описание объекта',description)),
      a ? 'Сохранить объект' : 'Создать объект', async () => {
        const body = {name:name.value,parent_id:Number(parent.value)||null,kind:kind.value,description:description.value};
        if (a) await put('/v2/assets/'+a.asset_id,body);
        else await post('/v2/assets',body);
        dirty=false;
        await activate();
      }));
      if (items.length) editor.scrollIntoView({ block:'start' });
    }
    if (!items.length) edit(null);
  }

  async function materials() {
    const { items } = await get('/v2/materials');
    const editor = el('div', { class:'catalog-editor' });
    panel.append(catalogueTable(['Материал','Код','Последние свойства'],
      items.map((m) => [button(m.name, async () => { if (await leave()) edit(m); }),
        m.code, m.versions[0].effective+' · '+m.versions[0].unit])),
      editor);
    if (items.length) create('Новый материал', async () => { if (await leave()) edit(null); });
    function edit(m) {
      dirty=false;
      const current = m?.versions[0];
      const name = input(m?.name,{required:true,maxlength:100,disabled:!!m});
      const code = input(m?.code,{required:true,maxlength:100,disabled:!!m});
      const today = new Date().toISOString().slice(0,10);
      const effective = input(m ? '' : today, { type:'date',required:true });
      const unit = select([['kg','кг'],['t','т']],current?.unit);
      const density = number(current?.density,{min:0.000000001});
      const tag = tagPicker('Тег плотности',current?.density_tag_id);
      clear(editor).append(formSave(el('div', {class:'fields'}, field('Название материала',name),
        field('Код материала',code),field('Действует с',effective),field('Единица учёта',unit),
        field('Плотность, кг/м³',density),tag.node),m ? 'Добавить версию свойств' : 'Создать материал',async () => {
        const property = { effective:effective.value,unit:unit.value,density:numeric(density),density_tag_id:tag.value() };
        if (m) await post('/v2/materials/'+m.material_id+'/properties',property);
        else await post('/v2/materials',{code:code.value,name:name.value,property});
        dirty=false;
        await activate();
      }));
      if (items.length) editor.scrollIntoView({ block:'start' });
      if (m) editor.prepend(table(['Версия с','Единица','Плотность, кг/м³','Тег'],
        m.versions.map((v) => [v.effective,v.unit,v.density ?? '—',v.density_tag_id ?? '—'])));
    }
    if (!items.length) edit(null);
  }

  async function balances() {
    const result = el('div',{});
    const params=hashParams();
    const id=params.get('balance'), job=params.get('job');
    if (/^[1-9]\d{0,9}$/.test(id) && /^[1-9]\d{0,18}$/.test(job)) {
      panel.append(el('a',{href:'#/balances'},'Все балансы'),result);
      try {
        const data=await get('/v2/balances/'+id+'/results/'+job);
        if (Date.parse(data.end)<=Date.parse(params.get('at'))) {
          drawResult(data,false);
          result.prepend(el('p',{class:'hint'},'Баланс #'+id+' · версия '+data.version));
        } else result.append(el('p',{},'Итог выходит за выбранный период.'));
      } catch (e) { result.append(el('p',{},e.message)); }
      return;
    }
    const [list,assets,materials,calendars] = await Promise.all([
      get('/v2/balances'),get('/v2/assets'),get('/v2/materials'),get('/v2/calendars')]);
    if (tab !== 'balance') return;
    const editor = el('div',{ class:'catalog-editor' });
    const history = el('div',{});
    if (list.items.length) create('Новый баланс', () => open().catch(fail));
    panel.append(
      catalogueTable(['Баланс','Область','Материал','Последний итог','Невязка'],
        list.items.map((row) => [button(row.name,() => open(row.calculation_id).catch(fail)),
          row.asset,row.material,date(row.ends_at),row.residual == null ? '—' : num(row.residual)])),
      editor,history,result);
    if (!list.items.length) await open();

    async function open(key, version) {
      if (!(await leave())) return;
      const versionInfo = key ? await get('/v2/balances/'+key+(version ? '?version='+version : '')) : null;
      const saved = versionInfo?.definition || {};
      dirty=false;
      trend?.destroy();
      trend=null;
      clear(result);
      clear(history);
      clear(editor);
      if (!assets.items.length || !materials.items.length || !calendars.items.length) {
        editor.append(el('p',{class:'note'},'Для баланса нужны объект, материал и календарь смен. ',
          el('a',{href:'#/assets'},'Объекты'), ' / ', el('a',{href:'#/materials'},'Материалы'), ' / ', el('a',{href:'#/calendar'},'Календарь смен')));
        return;
      }
      const name = input(saved.name,{required:true,maxlength:100});
      const description = input(saved.description,{maxlength:1000});
      const area = select(assets.items.map((a) => [a.asset_id,a.name]),saved.asset_id);
      const material = select(materials.items.map((m) => [m.material_id,m.name]),saved.material_id);
      const properties = select([]);
      const refreshProperties = (picked) => {
        const m = materials.items.find((x) => String(x.material_id) === material.value);
        clear(properties).append(...m.versions.map((v) => el('option',{value:v.effective},v.effective+' · '+v.unit)));
        if (picked) properties.value = picked;
      };
      material.onchange = () => refreshProperties();
      refreshProperties(saved.material_effective);
      const calendar = select(calendars.items.filter((c) => !c.archived || c.calendar_id === saved.calendar_id)
        .map((c) => [c.calendar_id,c.name]),saved.calendar_id);
      calendar.required = true;
      const historyDays = number(saved.history_days ?? 0,{min:0,max:400,step:1,required:true});
      const partial = el('input',{type:'checkbox',checked:saved.partial_scope || false});
      const threshold = number(saved.threshold,{min:0.000001});
      const rate = number(saved.rate_threshold,{min:0.000001});
      const period = periodPicker(calendar);
      const components = [];
      const correlations = [];
      const componentHost = el('div',{});
      const correlationHost = el('div',{});
      function addComponent(values) {
        const row = componentEditor(values,() => {
          components.splice(components.indexOf(row),1);
          row.node.remove();
          dirty=true;
        });
        components.push(row);
        componentHost.append(row.node);
      }
      function addCorrelation(values = {}) {
        const a = number(values.a,{required:true,min:1,step:1});
        const b = number(values.b,{required:true,min:1,step:1});
        const coefficient = number(values.coefficient,{required:true,min:-1,max:1});
        const node = el('div',{class:'toolbar'},field('ID первого тега',a),field('ID второго тега',b),
          field('Коэффициент корреляции',coefficient),button('Убрать пару',() => {
            correlations.splice(correlations.indexOf(row),1); node.remove(); dirty=true;
          }));
        const row = {read:() => ({a:numeric(a),b:numeric(b),coefficient:numeric(coefficient)})};
        correlations.push(row);
        correlationHost.append(node);
      }
      const defaults = [{role:'inlet'},{role:'outlet'}];
      (saved.components || defaults).forEach(addComponent);
      (saved.correlations || []).forEach(addCorrelation);
      function read() {
        return {name:name.value,description:description.value,asset_id:Number(area.value),
          material_id:Number(material.value),material_effective:properties.value,calendar_id:Number(calendar.value),
          partial_scope:partial.checked,history_days:historyDays.valueAsNumber,threshold:numeric(threshold),
          rate_threshold:numeric(rate),components:components.map((row) => row.read()),
          correlations:correlations.map((row) => row.read())};
      }
      const review = button('Предварительный расчёт',async () => {
        if (!form.reportValidity()) return;
        review.disabled=true;
        try { drawResult(await post('/v2/balances/preview',{definition:read(),...period.window()}),true); }
        catch (e) { fail(e); }
        finally { review.disabled=false; }
      });
      const form = formSave([
        el('h2',{},key ? 'Настройки · версия '+versionInfo.version : 'Новый баланс'),
        el('div',{class:'fields'},field('Название баланса',name),field('Описание баланса',description),
          field('Объект',area),field('Материал',material),field('Версия свойств',properties),
          field('Календарь',calendar),field('Глубина расчёта, дни',historyDays)),
        el('label',{class:'check'},partial,'Часть потоков или запасов не измеряется'),
        el('h2',{class:'balance-heading'},'Составляющие'),
        componentHost,button('Добавить составляющую',() => { addComponent({}); dirty=true; }),
        el('details',{class:'balance-heading'},el('summary',{},'Корреляции погрешностей'),correlationHost,
          button('Добавить пару',() => { addCorrelation(); dirty=true; })),
        el('h2',{class:'balance-heading'},'Расследование'),
        el('div',{class:'fields'},field('Порог абсолютной невязки',threshold),field('Порог изменения за час',rate)),
        el('h2',{class:'balance-heading'},'Проверка периода'),period.node,
        el('div',{class:'toolbar'},review,key && button('Пересчитать сохранённую смену',async () => {
          try {
            const queued = await post('/v2/calculations/'+key+'/jobs',period.window());
            toast('Смен в очереди · '+queued.windows,'ok');
            await loadHistory(key);
          } catch (e) { fail(e); }
        }))],key ? 'Сохранить новую версию' : 'Создать баланс',async () => {
        const response = key ? await put('/v2/balances/'+key,read()) : await post('/v2/balances',read());
        dirty=false;
        toast('Версия баланса сохранена','ok');
        panel.replaceChildren();
        await balances();
        const match = [...panel.querySelectorAll('td button')].find((item) => item.textContent === name.value.trim());
        if (match) match.click();
      });
      editor.append(form);
      if (list.items.length) editor.scrollIntoView({block:'start'});
      if (key) {
        const { items } = await get('/v2/balances/'+key+'/versions');
        const choices = select(items.map((v) => [v.version,'Версия '+v.version+' · '+date(v.created_at)]),versionInfo.version);
        choices.setAttribute('aria-label','Версия баланса');
        editor.prepend(el('div',{class:'toolbar'},choices,button('Открыть версию',() => open(key,choices.value).catch(fail))));
        await loadHistory(key);
      }
    }

    async function loadHistory(key) {
      const {items} = await get('/v2/balances/'+key+'/results');
      clear(history).append(el('div',{class:'toolbar'},el('h2',{},'Сменные итоги'),
        button('Обновить',() => loadHistory(key).catch(fail))),
      table(['Начало','Окончание','Версия','Состояние','Невязка','Подробности'],
        items.map((row) => [date(row.starts_at),date(row.ends_at),row.version,
          states[row.quality] || states[row.state],row.residual == null ? '—' : num(row.residual),
          row.saved ? button('Открыть',async () => {
            try { drawResult(await get('/v2/balances/'+key+'/results/'+row.job_id),false); }
            catch (e) { fail(e); }
          }) : row.detail])));
    }

    function drawResult(data, preview) {
      trend?.destroy();
      const titles = { inlet:'Поступило',outlet:'Вышло',stock_change:'Изменение запаса',residual:'Невязка',
        relative:'Относительная невязка',uncertainty:'Стандартная неопределённость' };
      const label = preview ? 'Предварительный расчёт' : data.current ? 'Сменный итог' : 'Сохранённый итог · требуется актуализация';
      const chart = el('div',{});
      clear(result).append(el('h2',{},label),
        el('p',{},date(data.start)+' — '+date(data.end)+' · '+states[data.quality]+
          ' · Покрытие '+(100*data.coverage).toFixed(1)+'% · Архив до '+date(data.available_until*1000)),
        metricCards(Object.entries(titles).map(([key,name]) => ({name,value:data[key],
          unit:key==='relative'?'%':data.unit}))),chart,
        el('h3',{},'Составляющие'),
        table(['Составляющая','Тег','Метод','До поправки','Учтено','Покрытие','Диагностика'],
          data.components.map((r) => [r.name,r.tag_name+' · #'+r.tag_id,methods[r.method],
            r.raw == null?'—':num(r.raw),r.value == null?'—':num(r.value),
            (100*r.coverage).toFixed(1)+'%', r.warnings.join(' · ') || (r.resets ? 'Сбросов · '+r.resets : '')])),
        el('h3',{},'Интервалы для проверки'),
        data.anomalies.length ? table(['С','До','Длительность, с','Причина','Невязка','Изменение','Графики'],
          data.anomalies.map((x) => [date(x.start*1000),date(x.end*1000),Math.round(x.duration),
            [alerts[x.state],...(x.components || [])].join(' · '),x.residual == null?'—':num(x.residual),
            x.change == null?'—':num(x.change),
            el('a',{href:chartLink(data,x.start,x.end)},'Открыть теги')])) :
          el('p',{class:'hint'},'Участков по заданным критериям не найдено.'),
        el('a',{href:chartLink(data,Date.parse(data.start)/1000,Date.parse(data.end)/1000)},'Открыть исходные теги за период'),
        data.warnings.length ? el('ul',{},data.warnings.map((w) => el('li',{},w))) : null);
      const x = data.trace.map((p) => p.time);
      const lanes = [['inlet','Поступление'],['outlet','Выход'],['stock','Запас'],['residual','Невязка']];
      trend = new Trend(chart,{title:'Накопленные величины',height:295,sync:'balance'});
      trend.update(lanes.map(([k,label],i) => ({ key:k,look:'balance:'+k,label,title:label,unit:data.unit,
        kind:'line',color:PENS[i],scale:data.unit,t:x,v:data.trace.map((p) => p[k]),
        count:x.length,end:x.at(-1),removable:false })),[x[0],x.at(-1)]);
      result.scrollIntoView({block:'start'});
    }
  }

  await activate();
  return {leave,destroy:() => trend?.destroy()};
}

function chartLink(data, start, end) {
  const tags = data.components.map((c) => 't'+c.tag_id);
  const panels = [];
  while (tags.length) panels.push(tags.splice(0,8).join('.'));
  return '#/charts?'+new URLSearchParams({p:panels.join('~'),range:'custom',from:start,to:end});
}
