import { el, clear, post } from './core.js';
import { field, input, number, select, date, button } from './balance_fields.js';
import { draw, svg, reading, linkStates } from './drawing.js';
import { visibleScene } from './diagram_layout.js';

const ops={gt:'>',ge:'≥',lt:'<',le:'≤',eq:'=',ne:'≠',is:'Текст равен',is_not:'Текст отличается'};
const numeric=op=>op!=='is'&&op!=='is_not';
const hint=text=>el('small',{class:'muted'},text);
const option=n=>[n.id,n.label+' · '+n.id];
const dataNodes=scene=>scene.nodes.filter(n=>n.source && n.key);
const label=(scene,key)=>scene.nodes.find(n=>n.id===key)?.label || '#'+key;

export function usedByRules(scene,removed) {
  for (const n of scene.nodes) {
    if (removed.has(n.id)) continue;
    if (removed.has(n.fill_from) || removed.has(n.visible_when?.signal) ||
        n.colors?.some(rule=>removed.has(rule.signal))) return n.label;
  }
  for (const e of scene.links) {
    if (removed.has(e.start)||removed.has(e.end)) continue;
    if (removed.has(e.direction_from)||removed.has(e.active_when?.signal)) return label(scene,e.start);
  }
}

export function ruleError(scene) {
  const sources=new Map(dataNodes(scene).map(n=>[n.id,n]));
  for (const item of [...scene.nodes,...scene.links]) {
    const name=item.start?'Связь от «'+label(scene,item.start)+'»':'«'+item.label+'»';
    const key=item.direction_from||item.fill_from;
    if (key && (!sources.has(key)||sources.get(key).source==='state'))
      return name+' · выберите числовой источник';
    if (item.deadband<0) return name+' · зону нуля задайте неотрицательным числом';
    for (const rule of [item.active_when,item.visible_when,...(item.colors||[])]) {
      if (!rule) continue;
      if (!sources.has(rule.signal)) return name+' · укажите элемент с данными';
      if (!rule.value.trim()) return name+' · задайте значение условия';
      if (numeric(rule.op) && (sources.get(rule.signal).source==='state'||!Number.isFinite(Number(rule.value))))
        return name+' · для сравнения чисел выберите числовой сигнал и задайте порог';
    }
  }
}

export function ruleControls(scene,n,edit) {
  const sources=dataNodes(scene);
  const numbers=sources.filter(a=>a.source!=='state');
  const first=sources.find(a=>a.id===n.id)||sources[0];
  const fresh=a=>({signal:a.id, op:a.source==='state'?'is':'gt', value:a.source==='state'?'':'0'});
  function picker(title,items,key,off,change) {
    const options=items.map(option);
    if (off) options.unshift(['',off]);
    if (key&&!items.some(a=>a.id===key)) options.push([key,'Нет источника · '+label(scene,key)]);
    const control=select(options,key||'');
    control.onchange=()=>edit(()=>change(Number(control.value)||null));
    return field(title,control);
  }
  function condition(rule,title) {
    const column=el('div',{class:'rule-condition'});
    const operator=select(Object.entries(ops),rule.op);
    operator.onchange=()=>edit(()=>{rule.op=operator.value;});
    const value=input(rule.value,{maxlength:100,placeholder:numeric(rule.op)?'Порог':'Текст'});
    value.oninput=()=>edit(()=>{
      rule.value=numeric(rule.op)?value.value.replace(',','.'):value.value;
    },false);
    const choice=field('Сравнение',operator), limit=field(numeric(rule.op)?'Порог':'Текст',value);
    operator.setAttribute('aria-label','Сравнение · '+title);
    value.setAttribute('aria-label','Значение · '+title);
    column.append(el('div',{class:'rule-pair'},choice,limit));
    return column;
  }
  function conditional(target,property,title,off) {
    const rule=target[property];
    const control=picker(title,sources,rule?.signal,off,key=>{
      target[property]=key?fresh(sources.find(a=>a.id===key)):null;
    });
    return rule?[control,condition(rule,title)]:[control];
  }
  function nodeRules() {
    const box=el('div',{class:'rule-set'});
    if (!sources.length && !n.visible_when && !n.fill_from && !n.colors?.length) {
      box.append(hint('Для правил выберите источник значения у любого элемента схемы.'));
      return box;
    }
    box.append(...conditional(n,'visible_when','Показывать по сигналу','Всегда'));
    if (['object','ellipse','diamond'].includes(n.kind)) {
      box.append(picker('Заполнение по сигналу',numbers,n.fill_from,'Без заполнения',key=>{n.fill_from=key;}));
      if (n.fill_from) {
        const limits=['low','high'].map((key,i)=>{
          const val=number(n[key],{step:'any'});
          val.onchange=()=>edit(()=>{n[key]=Number(val.value);},false);
          return field(i?'100 %':'0 %',val);
        });
        box.append(el('div',{class:'rule-pair'},limits));
      }
    }
    const colors=n.colors||[];
    if (colors.length) box.append(hint('Первое выполненное условие задаёт цвет.'));
    colors.forEach((rule,index)=>{
      const title='Цвет '+(index+1);
      const color=input(rule.color,{type:'color','aria-label':'Оттенок · '+title});
      color.oninput=()=>edit(()=>{rule.color=color.value;},false);
      const item=el('div',{class:'rule-color'},picker(title,sources,rule.signal,null,key=>{
        Object.assign(rule,fresh(sources.find(a=>a.id===key)));
      }),condition(rule,title));
      const controls=el('div',{class:'diagram-row'},color);
      if (index>0) controls.append(button('Выше',()=>edit(()=>{
        colors.splice(index,1);colors.splice(index-1,0,rule);
      })));
      controls.append(button('Убрать',()=>edit(()=>colors.splice(index,1))));
      box.append(item,controls);
    });
    if (first && colors.length<5) box.append(button('+ Правило цвета',()=>edit(()=>{
      n.colors=[...colors,{...fresh(first),color:'#c05e20'}];
    })));
    return box;
  }
  function linkRules(edge) {
    const box=el('div',{class:'rule-set'});
    box.append(...conditional(edge,'active_when','Активность','Без условия'),
      picker('Направление по знаку',numbers,edge.direction_from,'По схеме',key=>{
        edge.direction_from=key;
        if (!key) edge.deadband=0;
      }));
    if (edge.direction_from) {
      const deadband=number(edge.deadband||0,{min:0,step:'any'});
      deadband.onchange=()=>edit(()=>{edge.deadband=Math.max(0,Number(deadband.value));deadband.value=edge.deadband;},false);
      box.append(field('Зона нуля ±',deadband),hint('Внутри зоны связь неактивна. Отрицательный знак разворачивает стрелку.'));
    } else if (!edge.active_when) box.append(hint('Обычная стрелка обозначает заданное направление.'));
    return box;
  }
  return {nodeRules,linkRules};
}

export function ruleReport(scene,data,only=null) {
  const area=el('div',{class:'rule-report'});
  const selected=scene.nodes.filter(n=>!only||n.id===only.id);
  const current=id=>{
    const node=scene.nodes.find(a=>a.id===id);
    return node?node.label+' · '+reading(node,data).text:'Скрытый слой';
  };
  const expression=r=>current(r.signal)+' '+ops[r.op]+' '+r.value;
  for (const n of selected) {
    const visual=data.visual?.nodes?.[n.id];
    if (!visual) continue;
    const details=[];
    if (n.visible_when) details.push((visual.visible==null?'Видимость неизвестна':visual.visible?'Виден':'Скрыт')+
      ' · '+expression(n.visible_when));
    if (n.fill_from) details.push((visual.fill==null?'Заполнение неизвестно':Math.round(visual.fill*100)+' %')+
      ' · '+current(n.fill_from));
    if (n.colors?.length) {
      const r=n.colors[visual.rule];
      if (r) details.push('Цвет '+(visual.rule+1)+' · '+expression(r));
      else if (visual.color===null) details.push('Цвет неизвестен · '+current(n.colors[visual.unknown_rule??0].signal));
      else details.push('Основной цвет');
    }
    if (details.length) area.append(el('div',{},el('b',{},n.label),details.map(v=>el('div',{},v))));
  }
  for (const e of scene.links) {
    if (only && e.start!==only.id && e.end!==only.id) continue;
    const state=data.visual?.links?.[e.start+':'+e.end];
    if (!state) continue;
    area.append(el('div',{},el('b',{},label(scene,e.start)+' → '+label(scene,e.end)),
      el('div',{},linkStates[state]),e.active_when?el('div',{},expression(e.active_when)):null,
      e.direction_from?el('div',{},'Знак · '+current(e.direction_from)):null));
  }
  return area;
}

export function previewRules(view,scene,initial) {
  const canvas=svg('svg',{viewBox:'-6 -6 1012 572',role:'img','aria-label':'Проверка правил'});
  const time=input(initial,{type:'datetime-local',step:'0.001','aria-label':'Время проверки'});
  const status=el('div',{role:'status',class:'muted'});
  const report=el('div',{class:'preview-results'});
  const dialog=el('dialog',{class:'rule-preview','aria-label':'Предпросмотр схемы'});
  const stage=el('div',{class:'diagram-stage'},canvas);
  time.oninput=()=>{
    clear(canvas);clear(report);
    status.textContent='Нажмите «Проверить» для выбранного момента.';
  };
  const sample=visibleScene(scene);
  const update=button('Проверить',refresh);
  const now=button('Сейчас',()=>{time.value='';refresh();});
  async function refresh() {
    update.disabled=now.disabled=time.disabled=true;
    clear(canvas); clear(report);
    status.textContent='Чтение локального архива…';
    try {
      const query=time.value?'?at='+encodeURIComponent(new Date(time.value).toISOString()):'';
      const data=await post('/v2/diagrams/preview'+query,scene);
      if (!dialog.open) return;
      draw(canvas,sample,new Set(),data,false,false,'preview-');
      status.textContent='Срез · '+date(data.sampled_at)+' · без записи версии';
      report.append(ruleReport(sample,data));
    } catch (e) { status.textContent='Не удалось построить срез. '+e.message; }
    finally { update.disabled=now.disabled=time.disabled=false; }
  }
  dialog.append(el('div',{class:'diagram-row'},el('b',{},'Предпросмотр схемы'),time,update,now,
    button('Закрыть',()=>dialog.close())),status,el('div',{class:'preview-body'},stage,report));
  dialog.onclose=()=>dialog.remove();
  view.append(dialog);
  dialog.showModal();
  refresh();
}
