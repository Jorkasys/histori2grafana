import { el, clear, get, post, put, fail, toast, hashParams, confirmDialog } from './core.js';
import { field, input, number, numeric, select, tagPicker, date, button, methods } from './balance_fields.js';
import { catalogueTable } from './system.js';

const base='/v2/asset-links';
const hint=text=>el('p',{class:'hint'},text);
const fields=(...items)=>el('div',{class:'fields'},...items);
const group=(label,...items)=>el('fieldset',{class:'balance-component'},el('legend',{},label),...items);
const choose=(items,value)=>select([['','Выберите из списка'],...items],value);
const assetName=a=>a.name+' · #'+a.asset_id;

function condition(title,rule) {
  const enabled=el('input',{type:'checkbox',checked:!!rule});
  const tag=tagPicker(title,rule?.tag_id);
  const op=select([['eq','='],['ne','≠'],['gt','>'],['ge','≥'],['lt','<'],['le','≤']],rule?.op);
  const value=number(rule?.value??1);
  const area=fields(tag.node,field('Сравнение',op),field('Порог',value));
  const refresh=()=>{
    area.hidden=!enabled.checked;
    value.disabled=tag.input.disabled=!enabled.checked;
    value.required=tag.input.required=enabled.checked;
  };
  enabled.onchange=refresh;
  refresh();
  return {node:el('div',{},el('label',{class:'check'},enabled,title),area),
    read:()=>enabled.checked?{tag_id:tag.value(),op:op.value,value:numeric(value)}:null};
}

export async function linksPage(view) {
  const [assets,materials,initial]=await Promise.all([get('/v2/assets'),get('/v2/materials'),get(base)]);
  const names=new Map(assets.items.map(a=>[a.asset_id,assetName(a)]));
  const materialsById=new Map(materials.items.map(m=>[m.material_id,m]));
  const materialChoices=materials.items.map(m=>[m.material_id,m.name+' · '+m.code]);
  const params=hashParams();
  const head=el('div',{class:'page-head'},el('h1',{},'Связи объектов'));
  const list=el('div'), editor=el('div',{class:'catalog-editor'});
  view.append(head);
  if (assets.items.length<2 || !materials.items.length) {
    view.append(el('p',{},'Для связи нужны два ',el('a',{href:'#/assets'},'объекта'),
      ' и ',el('a',{href:'#/materials'},'материал с версией свойств'),'.'));
    return;
  }
  let items=initial.items,dirty=false,busy=false;
  const leave=()=>!busy && (!dirty || confirmDialog('Правки не сохранены','Закрыть форму без сохранения?','Закрыть'));
  const assetFilter=select([['','Все объекты'],...names],params.get('asset')||'');
  const materialFilter=select([['','Все материалы'],...materialChoices]);
  const showArchive=el('input',{type:'checkbox'});
  const controls=el('div',{class:'toolbar'},field('Фильтр по объекту',assetFilter),
    field('Фильтр по материалу',materialFilter),el('label',{class:'check'},showArchive,'Включая архив'));
  head.append(el('button',{class:'primary',onclick:()=>open()},'Новая связь'));
  view.append(controls,hint('Стрелки показывают разрешённые направления. Фактическое движение здесь не определяется.'),list,editor);
  assetFilter.onchange=materialFilter.onchange=showArchive.onchange=render;

  function render() {
    const rows=items.filter(({definition:d,archived})=>(!archived||showArchive.checked) &&
      (!assetFilter.value || [d.start_id,d.end_id].includes(Number(assetFilter.value))) &&
      (!materialFilter.value || d.material_id===Number(materialFilter.value)));
    const jump=id=>button(names.get(id),()=>{assetFilter.value=String(id);render();});
    clear(list);
    if (!rows.length) {
      list.append(hint(items.length?'По заданным фильтрам связей нет.':'Создайте первую связь между объектами.'));
      return;
    }
    list.append(catalogueTable(['Связь','Откуда','Куда','Материал','Количество','Версия'],rows.map(item=>{
      const d=item.definition;
      const signal=el('div',{},item.tag_name,el('div',{class:'muted'},item.source_id+' · #'+d.tag_id+' · '+d.unit));
      if (!item.archived && item.uses>1) signal.append(el('small',{class:'shared-flow'},'Общий тег · связей '+item.uses));
      return [button(d.name,()=>open(item)),jump(d.start_id),
        el('span',{},d.direction==='both'?'↔ ':'→ ',jump(d.end_id)),materialsById.get(d.material_id).name,
        signal,item.version+(item.archived?' · В архиве':'')];
    })));
  }

  async function open(item) {
    if (!await leave()) return;
    busy=true;
    try {
      const versions=item?(await get(base+'/'+item.link_id+'/versions')).items:[];
      dirty=false;
      edit(versions,0);
      editor.scrollIntoView({block:'start'});
    } catch (e) { fail(e); }
    finally { busy=false; }
  }

  function edit(versions,index) {
    const headVersion=versions[0], selected=versions[index];
    const d=selected?.definition||{};
    const title=input(d.name,{required:true,maxlength:100});
    const from=choose([...names],d.start_id||assetFilter.value);
    const to=choose([...names],d.end_id);
    const material=choose(materialChoices,d.material_id||materialFilter.value);
    const effective=select([]);
    const direction=select([['forward','Только вперёд'],['both','В обе стороны по знаку']],d.direction);
    const flow=tagPicker('Тег количества',d.tag_id);
    for (const control of [from,to,material,effective,flow.input]) control.required=true;
    const method=select(['flow','counter','events'].map(id=>[id,methods[id]]),d.method);
    const unit=select([]);
    const factor=number(d.factor??1,{required:true,min:0});
    const mode=select([['strict','Неоднозначное уменьшение'],['zero','Сброс до нуля'],
      ['wrap','Переполнение'],['correction','Отрицательная поправка']],d.counter_mode);
    const modulus=number(d.modulus,{min:0});
    const counter=fields(field('Правило счётчика',mode),field('Модуль',modulus));
    const gate=condition('Условие доступности',d.available_when);
    const activity=condition('Условие активности',d.active_when);
    const age=number(d.max_age_s??300,{required:true,min:1,max:31536000,step:1});
    const coverage=number(Number(((d.min_coverage??1)*100).toPrecision(12)),{required:true,min:0,max:100});
    const message=el('div',{role:'alert'});
    const warning=el('div',{class:'shared-flow',role:'status'});
    const save=el('button',{class:'primary',type:'submit'},!headVersion?'Создать связь':
      headVersion.archived?'Восстановить связь':'Сохранить новую версию');
    const actions=el('div',{class:'actions'},save,button('Закрыть',async()=>{
      if(await leave()){dirty=false;clear(editor);}
    }));
    const history=el('div',{class:'toolbar'});
    if (headVersion) {
      const version=select(versions.map((v,i)=>[i,'Версия '+v.version+' · '+date(v.created_at)+(v.archived?' · В архиве':'')]),index);
      version.onchange=async()=>{
        const next=Number(version.value);
        if(await leave()){dirty=false;edit(versions,next);}
        else version.value=String(index);
      };
      history.append(field('История связи',version));
      if(index) history.append(hint('Выбрана прежняя версия. При сохранении будет создана новая.'));
      if (!headVersion.archived && !index) actions.append(el('button',{class:'danger',type:'button',
        onclick:async()=>{
          if(await confirmDialog('Архивировать связь?','Сохранённые версии останутся в истории. Текущие правки будут потеряны.','Архивировать'))
            submit(true);
        }},'В архив'));
    }
    function properties() {
      const props=materialsById.get(Number(material.value))?.versions||[];
      clear(effective).append(...props.map(p=>el('option',{value:p.effective},p.effective+' · '+p.unit)));
      if (Number(material.value)===d.material_id) effective.value=d.material_effective;
    }
    function units() {
      const previous=unit.value||d.unit;
      const baseUnits=['kg','t','g','L','m3'];
      const options=method.value==='flow'?baseUnits.flatMap(u=>['h','min','s'].map(t=>u+'/'+t)):baseUnits;
      clear(unit).append(...options.map(u=>el('option',{value:u},u)));
      if(options.includes(previous)) unit.value=previous;
      counter.hidden=method.value!=='counter';
      modulus.disabled=counter.hidden || mode.value!=='wrap';
      modulus.required=!modulus.disabled;
      direction.options[1].disabled=method.value!=='flow';
      if(method.value!=='flow') direction.value='forward';
    }
    function sharedTag() {
      const others=items.filter(x=>x.link_id!==headVersion?.link_id && !x.archived && x.definition.tag_id===flow.value());
      warning.textContent=others.length?'Этот тег уже используется в связях «'+others.map(x=>x.definition.name).join('», «')+'». Учитывайте общее измерение один раз.':'';
    }
    material.onchange=properties; method.onchange=mode.onchange=units; flow.input.onchange=sharedTag;
    properties(); units(); sharedTag();
    const form=el('form',{class:'card',oninput:()=>{dirty=true;},onchange:()=>{dirty=true;},
      onsubmit:e=>{e.preventDefault();submit(false);}},
      el('h2',{},headVersion?'Связь № '+headVersion.link_id:'Новая связь'),history,
      fields(field('Название связи',title),field('Начальный объект',from),field('Конечный объект',to)),
      fields(field('Направление',direction),field('Материал',material),field('Версия свойств',effective)),
      group('Количество',fields(flow.node,field('Метод',method),field('Единица тега',unit),field('Коэффициент',factor)),counter,warning),
      group('Условия и качество',gate.node,activity.node,
        fields(field('Допустимый возраст, с',age),field('Минимальное покрытие, %',coverage))),
      message,actions);
    history.onchange=e=>e.stopPropagation();
    history.oninput=e=>e.stopPropagation();
    clear(editor).append(form);

    async function submit(archive) {
      if(busy) return;
      const isCounter=method.value==='counter';
      const definition={name:title.value,start_id:+from.value,end_id:+to.value,direction:direction.value,
        material_id:+material.value,material_effective:effective.value,tag_id:flow.value(),
        method:method.value,unit:unit.value,factor:numeric(factor),available_when:gate.read(),active_when:activity.read(),
        counter_mode:isCounter?mode.value:'strict',modulus:modulus.disabled?null:numeric(modulus),
        max_age_s:numeric(age),min_coverage:numeric(coverage)/100};
      if (!archive && definition.start_id===definition.end_id) {
        message.textContent='Выберите два разных объекта';return;
      }
      if (!archive && !(definition.factor>0 && definition.min_coverage>0 && (modulus.disabled || definition.modulus>0))) {
        message.textContent='Коэффициент, покрытие и модуль должны быть положительными';return;
      }
      busy=true;form.inert=true;
      try {
        const revision={previous_version:headVersion?.version};
        const saved=headVersion?await put(base+'/'+headVersion.link_id+(archive?'/archive':''),
          archive?revision:{...revision,definition}):await post(base,{definition});
        dirty=false;
        clear(editor);
        toast((archive?'Связь в архиве':'Сохранена связь')+' · версия '+saved.version,'ok');
        items=(await get(base)).items;
        if(!archive){assetFilter.value='';materialFilter.value='';}
        render();
        list.scrollIntoView({block:'start'});
      } catch(e) {
        if(form.isConnected) message.textContent=e.message;
        else fail(e);
      } finally {busy=false;form.inert=false;}
    }
  }

  render();
  const initialLink=items.find(i=>i.link_id===Number(params.get('link')));
  if(initialLink) await open(initialLink);
  return {leave};
}