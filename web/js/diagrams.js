import { el, clear, get, post, put, fail, shared, grafanaBase, toast, hashParams, confirmDialog } from './core.js';
import { field, input, number, select, tagPicker, button, date } from './balance_fields.js';
import { types, svg, draw, reading } from './drawing.js';
import { normalizeScene, visibleScene, members, nextId, origin, translate, align, duplicate } from './diagram_layout.js';
import { importImage, imageSize, checkSize } from './diagram_images.js';
import { previewRules, ruleControls, ruleError, ruleReport, usedByRules } from './diagram_rules.js';
import { inspectDetails } from './diagram_details.js';
import { draftStore } from './diagram_drafts.js';

const base = '/v2/diagrams';
const boards = '/v2/dashboards';
const hint = text => el('p',{class:'hint'},text);
const row = (...args) => el('div',{class:'diagram-row'},...args);
const option = (n) => [n.id,n.label+' · '+n.id];
const blank = () => ({name:'Новая схема',nodes:[],links:[]});
const make = (id,kind,label,x,y,color='#237eb3') => ({id,kind,label,x,y,color,
  source:null,key:null,age:300,low:0,high:100,child:null});
const example = () => ({name:'Схема A',nodes:[
  make(1,'object','Объект A',60,230),make(2,'gauge','Показатель B',410,230,'#13856c'),
  make(3,'circle','Состояние C',760,230,'#bf7522')],
  links:[{start:1,end:2},{start:2,end:3}]});

export async function diagramsPage(view, setAddress) {
  const [list,assets,inventory] = await Promise.all([get(base),get('/v2/assets'),get(boards)]);
  const params = hashParams();
  const first = Number(params.get('id')) || list.items[0]?.diagram_id;
  const version = Number(params.get('version'));
  let doc = first ? await get(base+'/'+first+(version?'?version='+version:'')) : null;
  let scene = normalizeScene(doc?.scene || example()), selected = scene.nodes[0]?.id, editing = !doc;
  let saved = JSON.stringify(scene), data = {}, zoom = 100, drag = null, grid = true;
  let undo = [], redo = [], generation = 0, pending = false, busy = false;
  let ids=new Set(selected?[selected]:[]), active=scene.nodes[0]?.layer||1;
  const picked=()=>[...ids].map(id=>scene.nodes.find(n=>n.id===id)).filter(Boolean);
  const editable=id=>scene.layers.some(l=>l.id===id && l.visible && !l.locked);
  const chosen = () => scene.nodes.find(n => n.id===selected);
  const dirty = () => JSON.stringify(scene)!==saved;
  const layers=el('div',{class:'diagram-layers'});
  const drafts=select([]);
  drafts.setAttribute('aria-label','Мои черновики');
  const draft=draftStore(()=>({scene,doc,dirty:dirty()}),()=>{
    updateDraftStatus();
    draftMenu();
  });
  const multiple=el('input',{type:'checkbox'});
  const panels=new Set();
  function section(key,title,...body) {
    const panel=el('details',{class:'diagram-rules',open:panels.has(key)},el('summary',{},title),...body);
    panel.ontoggle=()=>{
      if (!panel.isConnected) return;
      if (panel.open) panels.add(key);
      else panels.delete(key);
    };
    return panel;
  }
  const head = el('div',{class:'page-head'});
  const tools = el('div',{class:'diagram-tools'});
  const canvas = svg('svg',{viewBox:'-6 -6 1012 572',role:'img','aria-label':'Поле схемы'});
  const stage = el('div',{class:'diagram-stage'},canvas);
  const side = el('aside',{class:'diagram-side','aria-label':'Свойства схемы'});
  const status = el('small',{class:'muted',role:'status'});
  const note = el('span',{class:'muted'});
  const stamp = input('',{type:'datetime-local',step:'0.001','aria-label':'Момент просмотра'});
  const initialTime = Date.parse(params.get('at'));
  if (Number.isFinite(initialTime)) {
    stamp.value = new Date(initialTime-new Date(initialTime).getTimezoneOffset()*60000).toISOString().slice(0,23);
  }
  const instant = () => stamp.value ? new Date(stamp.value).toISOString() : '';
  const tick = button('Обновить',() => refresh(true));
  const workspace = el('div',{class:'diagram-space'},el('section',{},tools,stage,
    el('div',{class:'diagram-foot'},status,note),layers),side);
  view.append(head,workspace);

  function paint() {
    draw(canvas,visibleScene(scene),ids,data,editing,grid);
    canvas.style.width = zoom+'%';
    stage.classList.toggle('editing',editing);
    updateDraftStatus();
    if (editing) {
      back.disabled = !undo.length;
      forward.disabled = !redo.length;
    }
  }
  function record(before) {
    if (before===JSON.stringify(scene)) return;
    undo.push(before);
    if (undo.length>80) undo.shift();
    redo = [];
    draft.queue();
  }
  function edit(fn,fields=true) {
    const before = JSON.stringify(scene);
    fn();
    record(before);
    paint();
    if (fields) inspect();
  }
  function step(from,to) {
    if (!from.length) return;
    to.push(JSON.stringify(scene));
    scene = JSON.parse(from.pop());
    choose(chosen()||visibleScene(scene).nodes[0]);
    draft.queue();
    render();
  }
  const back = button('Отменить',()=>step(undo,redo));
  const forward = button('Повторить',()=>step(redo,undo));
  function selectNodes(nodes) {
    selected=nodes[0]?.id;
    ids=new Set(nodes.map(n=>n.id));
    if (nodes.length) active=nodes[0].layer;
  }
  function choose(node,toggle=false) {
    if (!node) return selectNodes([]);
    if (!editing) return selectNodes([node]);
    const unit=members(scene,node);
    if (!toggle) return selectNodes([node,...unit.filter(a=>a!==node)]);
    if (ids.has(node.id)) selectNodes(picked().filter(a=>!unit.includes(a)));
    else selectNodes([...picked(),...unit]);
  }
  function add(kind) {
    if (scene.nodes.length>=48) return toast('В схеме может быть до 48 элементов');
    if (!editable(active)) return toast('Выберите открытый слой без блокировки');
    edit(()=>{
      const id=nextId(scene.nodes);
      const n = {...make(id,kind,types[kind]+' '+id,0,0),layer:active,group:null};
      for (let i=0;i<20;i++) {
        n.x = 20+(i%5)*200;
        n.y = 30+Math.floor(i/5)*130;
        if (!scene.nodes.some(a=>Math.abs(a.x-n.x)<185 && Math.abs(a.y-n.y)<95)) break;
      }
      scene.nodes.push(n);
      selectNodes([n]);
    });
  }
  function remove() {
    const owner=usedByRules(scene,ids);
    if (owner) return toast('Сначала измените зависимые правила элемента «'+owner+'»');
    edit(()=>{
      scene.nodes = scene.nodes.filter(a=>!ids.has(a.id));
      scene.links = scene.links.filter(e=>!ids.has(e.start)&&!ids.has(e.end));
      selectNodes([]);
    });
  }
  function copySelection() {
    const internal=scene.links.filter(e=>ids.has(e.start)&&ids.has(e.end));
    if (scene.nodes.length+ids.size>48 || scene.links.length+internal.length>96)
      return toast('Для копии недостаточно места. Максимум 48 элементов и 96 связей.');
    try { checkSize([...scene.nodes,...picked()]); }
    catch (e) { return toast(e.message); }
    edit(()=>selectNodes(duplicate(scene,picked())));
  }
  function selectionPanel() {
    const nodes=picked();
    const grouped=nodes.some(n=>n.group);
    const whole=nodes[0].group && nodes.every(n=>n.group===nodes[0].group);
    const panel=el('div',{class:'selection-panel'},el('b',{},whole?'Группа · '+nodes.length:'Выбрано · '+nodes.length));
    const list=el('div',{class:'selection-list'});
    for (const n of nodes) {
      const item=button(n.label+' · '+n.id,()=>{choose(n,true);paint();inspect();});
      item.title='Снять выделение с элемента или группы';
      list.append(item);
    }
    panel.append(list);
    if (!whole && nodes.every(n=>n.layer===nodes[0].layer)) {
      panel.append(button('Сгруппировать',()=>edit(()=>{
        const group=nextId(scene.nodes,'group');
        nodes.forEach(n=>{n.group=group;});
      })));
    }
    if (grouped) panel.append(button('Разгруппировать',()=>edit(()=>nodes.forEach(n=>{n.group=null;}))));
    panel.append(hint('Выровнять по первому выбранному элементу'),
      row(button('В строку',()=>edit(()=>align(nodes,'y'))),
        button('В столбец',()=>edit(()=>align(nodes,'x')))));
    if (nodes.length>2) panel.append(hint('Распределить равномерно'),
      row(button('По ширине',()=>edit(()=>align(nodes,'x',true))),
        button('По высоте',()=>edit(()=>align(nodes,'y',true)))));
    panel.append(hint('Для изменения свойств выберите элемент в списке выше.'));
    side.append(panel);
  }
  function selectionActions() {
    if (scene.layers.length>1) {
      const options=scene.layers.filter(l=>editable(l.id)).map(l=>[l.id,l.name]);
      const move=select([['','Перенести на слой'],...options]);
      move.onchange=()=>{
        if (move.value) edit(()=>{
          active=Number(move.value);
          picked().forEach(n=>{n.layer=active;});
        });
      };
      side.append(field('Слой выделения',move));
    }
    side.append(row(button('Дублировать',copySelection),
      button('На передний план',()=>edit(()=>{
        scene.nodes=[...scene.nodes.filter(a=>!ids.has(a.id)),...scene.nodes.filter(a=>ids.has(a.id))];
      })),el('button',{class:'small danger',onclick:remove},ids.size>1?'Удалить выделение':'Удалить')));
  }

  function drawLayers() {
    clear(layers);
    layers.hidden=!editing;
    if (!editing) return;
    if (!scene.layers.some(l=>l.id===active)) active=scene.layers[0].id;
    const add=button('+ Слой',()=>edit(()=>{
      const id=nextId(scene.layers);
      scene.layers.push({id,name:'Слой '+id,locked:false,visible:true});
      active=id;
      selectNodes([]);
    }));
    add.disabled=scene.layers.length>=12;
    const bar=row(el('b',{},'Слои'),add,el('small',{class:'muted'},'Верхний слой расположен ближе к вам'));
    layers.append(bar);
    for (const l of [...scene.layers].reverse()) {
      const index=scene.layers.indexOf(l);
      const count=scene.nodes.filter(n=>n.layer===l.id).length;
      const focus=el('button',{class:'small',type:'button','aria-pressed':String(active===l.id),
        'aria-label':'Активный слой · '+l.name,onclick:()=>{
          active=l.id;selectNodes([]);paint();inspect();
        }},active===l.id?'●':'○');
      const name=input(l.name,{maxlength:64,'aria-label':'Название слоя '+l.id});
      name.onchange=()=>{
        const value=name.value.trim();
        if (!value || /[<>$\[\]]/.test(value) || scene.layers.some(a=>a!==l&&a.name===value)) {
          name.value=l.name;
          return toast('Введите уникальное название слоя без скобок и знака доллара');
        }
        edit(()=>{l.name=value;},false);
        focus.setAttribute('aria-label','Активный слой · '+value);
      };
      function toggle(prop,label) {
        const check=el('input',{type:'checkbox',checked:l[prop],onchange:()=>edit(()=>{
          l[prop]=check.checked;
          selectNodes([]);
          active=l.id;
        })});
        return el('label',{},check,label);
      }
      function shift(delta,title) {
        const b=button(title,()=>edit(()=>{
          scene.layers.splice(index,1);
          scene.layers.splice(index+delta,0,l);
        }));
        b.disabled=!scene.layers[index+delta];
        b.setAttribute('aria-label',(delta>0?'Выше':'Ниже')+' · '+l.name);
        return b;
      }
      const drop=button('Убрать',()=>edit(()=>{
        scene.layers.splice(index,1);
        if (active===l.id) active=scene.layers[0].id;
      }));
      drop.disabled=l.locked||!!count||scene.layers.length===1;
      drop.title='Можно убрать только пустой слой без защиты';
      layers.append(el('div',{class:'layer-line'},focus,name,el('small',{class:'muted'},count+' эл.'),
        toggle('visible','Виден'),toggle('locked','Защищён'),shift(1,'↑'),shift(-1,'↓'),drop));
    }
  }

  function inspect(restoreScroll=0) {
    const n = chosen();
    drawLayers();
    clear(side);
    if (!editing) rememberSelection();
    const options=visibleScene(scene).nodes.map(a=>[a.id,option(a)[1]+
      (!editing&&data.visual?.nodes?.[a.id]?.visible===false?' · скрыт':'')]);
    const picker = select([['','Выберите элемент'],...options],selected || '');
    picker.onchange = () => { choose(scene.nodes.find(a=>a.id===Number(picker.value)),multiple.checked); paint(); inspect(); };
    side.append(field('Элемент',picker));
    if (editing) side.append(el('label',{class:'check'},multiple,'Выбирать несколько'));
    if (!n) {
      side.append(hint(editing?'Выберите элемент на поле или добавьте новый в меню над схемой.':'Выберите элемент для детализации.'));
      return;
    }
    if (!editing) {
      const current = reading(n,data);
      const time = data.sampled_at;
      const hidden = data.visual?.nodes?.[n.id]?.visible===false;
      const report=ruleReport(visibleScene(scene),data,n);
      if (hidden) {
        side.append(hint('Скрыт на выбранный момент'),report);
        return;
      }
      if (n.source) {
        const source = {tag:'Тег',calc:'Расчёт',state:'Объект'}[n.source];
        side.append(el('strong',{},current.text),hint('Отметка данных · '+date(data['t'+n.id])),
          hint(source+' · #'+n.key+' · допустимый возраст '+n.age+' с'));
      }
      if (time) {
        const end=Date.parse(time)/1000;
        if (n.source==='tag') side.append(el('a',{href:'#/charts?ids='+n.key+'&range=custom&from='+(end-86400)+'&to='+end},'График тега за сутки'));
        if (n.child) side.append(el('a',{href:'#/diagrams?'+new URLSearchParams({id:n.child,at:time})},'Перейти к схеме'));
        if (n.asset_id || n.source) {
          const area=el('div',{class:'detail-slot'},hint('Загрузка подробностей…'));
          side.append(area);
          inspectDetails(area,doc,n,time,inventory,section).then(()=>{
            if (area.isConnected && restoreScroll) side.scrollTop=restoreScroll;
          });
        }
      }
      if (report.childElementCount) side.append(report);
      else if (!n.source&&!n.child&&!n.asset_id) side.append(hint('Без привязки к данным'));
      return;
    }
    if (picked().some(a=>!editable(a.layer))) {
      side.append(hint('Слой защищён. Снимите защиту в списке слоёв под схемой.'));
      return;
    }
    if (ids.size>1) {
      selectionPanel();
      selectionActions();
    }
    function bind(title,control,key,convert=String,rebuild=false) {
      control.onchange = () => edit(()=>{n[key]=convert(control.value);},rebuild);
      side.append(field(title,control));
    }
    const label = input(n.label,{maxlength:64});
    label.oninput = () => {
      edit(()=>{n.label=label.value;},false);
      picker.selectedOptions[0].textContent=option(n)[1];
    };
    const color = input(n.color,{type:'color'});
    color.oninput = () => edit(()=>{n.color=color.value;},false);
    side.append(row(field('Подпись',label),field('Цвет',color)));
    const kind=select(Object.entries(types),n.kind);
    kind.onchange=()=>edit(()=>{
      n.kind=kind.value; n.image=null;
      if (!['object','ellipse','diamond'].includes(n.kind)) n.fill_from=null;
    });
    side.append(field('Вид',kind));
    if (n.kind==='image') {
      const upload=el('input',{type:'file',accept:'.png,.jpg,.jpeg,.svg'});
      upload.onchange=()=>{
        const file=upload.files[0];
        if (!file) return;
        upload.value='';
        action(async()=>{
          const image=await importImage(file);
          checkSize(scene.nodes.map(node=>node===n?{...node,image}:node));
          edit(()=>{n.image=image;});
        });
      };
      side.append(field('Локальное изображение',upload),
        hint('PNG или JPEG до 4 МиБ, простой SVG до 64 КиБ. В схеме занято '+
          Math.ceil(imageSize(scene.nodes)/1024)+' из 256 КиБ. В Grafana попадут подпись и значение.'));
      if (n.image) side.append(button('Убрать изображение',()=>edit(()=>{n.image=null;})));
    }
    const source = select([['','Без данных'],['tag','Тег Historian'],['calc','Расчёт'],['state','Состояние объекта']],n.source);
    source.onchange = () => edit(()=>{
      n.source=source.value||null;
      n.key=null;
      if (n.source==='state') {n.key=n.asset_id||null; n.asset_id=null;}
    });
    side.append(field('Источник значения',source));
    if (n.source==='tag') {
      const tag = tagPicker('Тег',n.key,n.kind!=='gauge');
      tag.input.onchange=()=>edit(()=>{n.key=tag.value();});
      side.append(tag.node, hint('Исходное значение из архива, без преобразований паспорта.'));
    } else if (n.source) {
      const items = n.source==='calc' ? inventory.metrics.map(m=>[m.calculation_id,m.name+' · #'+m.calculation_id])
        : assets.items.map(a=>[a.asset_id,a.name+' · #'+a.asset_id]);
      bind(n.source==='calc'?'Расчёт':'Объект',select([['','Выберите из списка'],...items],n.key),'key',v=>Number(v)||null,true);
    }
    if (n.source!=='state' && assets.items.length) {
      const items=assets.items.map(a=>[a.asset_id,a.name+' · #'+a.asset_id]);
      bind('Объект для детализации',select([['','Без объекта'],...items],n.asset_id),'asset_id',v=>Number(v)||null);
    }
    if (n.source) bind('Допустимый возраст, с',number(n.age,{min:1,step:1}),'age',Number);
    if (n.kind==='gauge') {
      bind('Минимум',number(n.low),'low',Number);
      bind('Максимум',number(n.high),'high',Number);
    }
    const controls=ruleControls(scene,n,edit);
    const total=(n.colors?.length||0)+Number(!!n.visible_when)+Number(!!n.fill_from);
    side.append(section('node-'+n.id,'Правила отображения'+(total?' · '+total:''),controls.nodeRules()));
    const children = list.items.filter(a=>a.diagram_id!==doc?.diagram_id);
    if (children.length) bind('Переход к схеме', select([['','Нет'],...children.map(a=>[a.diagram_id,a.name+' · #'+a.diagram_id])],
      n.child),'child',v=>Number(v)||null);
    const links = scene.links.filter(l=>l.start===n.id);
    const choices = visibleScene(scene).nodes.filter(a=>a!==n&&!links.some(l=>l.end===a.id));
    if (choices.length) {
      const target = select([['','Выберите элемент'],...choices.map(option)]);
      target.onchange = () => {
        if (scene.links.length>=96) return toast('В схеме может быть до 96 соединений');
        if (target.value) edit(()=>scene.links.push({start:n.id,end:Number(target.value)}));
      };
      side.append(field('Соединить с',target));
    }
    for (const edge of links) {
      const end=scene.nodes.find(a=>a.id===edge.end);
      side.append(section('edge-'+n.id+'-'+edge.end,'Связь → '+end.label+' · '+end.id,
        controls.linkRules(edge),
        button('Удалить связь',()=>edit(()=>{scene.links=scene.links.filter(l=>l!==edge);}))));
    }
    if (ids.size===1) selectionActions();
  }

  function updateDraftStatus() {
    const message=editing?draft.status():'';
    note.textContent=(message?message+' · ':'')+scene.nodes.length+' элем. · '+zoom+' %';
    if (draft.current() && list.drafts?.[0]!==draft.current()) {
      const current=draft.current();
      list.drafts=[current,...(list.drafts||[]).filter(d=>d.draft_id!==current.draft_id)];
    }
  }
  function draftMenu() {
    clear(drafts).append(el('option',{value:''},'Мои черновики · '+(list.drafts||[]).length));
    for (const d of list.drafts||[]) drafts.append(el('option',{value:d.draft_id},
      (d.name||'Без названия')+' · '+date(d.updated_at)+' · #'+d.draft_id));
  }

  drafts.onchange=()=>action(async()=>{
    const id=Number(drafts.value);
    drafts.value='';
    if (!id || !await proceed()) return;
    const savedDraft=await draft.read(id);
    const original=savedDraft.diagram_id?await get(base+'/'+savedDraft.diagram_id+'?version='+savedDraft.base_version):null;
    const outdated=original && original.current_version>savedDraft.head_version;
    if (original) original.current_version=savedDraft.head_version;
    open(original,savedDraft);
    if (outdated)
      toast('Схема изменилась. Сохраните черновик отдельной копией.');
  });
  async function proceed() {
    if (!editing) return true;
    try {
      await draft.flush();
      return true;
    } catch {
      return confirmDialog('Выйти без сохранения?', 'Записать черновик не удалось. Последние правки будут потеряны.','Выйти');
    }
  }
  async function discard() {
    if (!await confirmDialog('Отменить правки?', 'Личный черновик будет удалён. Сохранённые версии останутся без изменений.','Отменить правки')) return;
    await draft.wait();
    const id=draft.current()?.draft_id;
    await draft.discard();
    list.drafts=(list.drafts||[]).filter(d=>d.draft_id!==id);
    open(doc?await get(base+'/'+doc.diagram_id):null);
  }
  async function action(fn) {
    if (busy) return;
    busy=true;
    workspace.inert=head.inert=true;
    try { await fn(); } catch (e) { fail(e); }
    finally { workspace.inert=head.inert=busy=false; }
  }
  function open(next, restored=null) {
    doc=next;
    scene=normalizeScene(next?.scene||blank());
    saved=JSON.stringify(scene);
    if (restored) scene=normalizeScene(restored.scene);
    panels.clear();
    draft.reset(restored);
    editing=!doc||!!restored;
    active=scene.layers[0].id;
    multiple.checked=false;
    choose(visibleScene(scene).nodes[0]);
    undo=[]; redo=[];
    render();
  }
  async function save(copy=false,preview=false) {
    if (!scene.name.trim() || !scene.nodes.length) return toast('Задайте название и добавьте элементы');
    if ([scene.name,...scene.nodes.map(n=>n.label)].some(t=>/[<>$\[\]]/.test(t))) {
      return toast('Уберите из подписей и названия символы < > $ [ ]');
    }
    const emptyImage=scene.nodes.find(n=>n.kind==='image'&&!n.image);
    if (emptyImage) {
      choose(emptyImage); inspect(); paint();
      return toast('Добавьте изображение для элемента «'+emptyImage.label+'»');
    }
    const invalid = scene.nodes.find(n=>!n.label.trim() || (n.source&&!n.key) || n.low>=n.high ||
      (n.kind==='gauge'&&n.source==='state') || !Number.isInteger(n.age) || n.age<1 || n.age>31536000);
    if (invalid) {
      choose(invalid); inspect(); paint();
      return toast('Проверьте подпись, источник, возраст данных и границы шкалы');
    }
    const problem=ruleError(scene);
    if (problem) return toast(problem);
    if (!visibleScene(scene).nodes.length) return toast('Покажите хотя бы один слой с элементами');
    if (preview) return previewRules(view,scene,stamp.value);
    if (!copy && doc && doc.version !== doc.current_version &&
        !await confirmDialog('Сохранить новую версию?', 'За основу взята версия '+doc.version+
          '. Текущая версия '+doc.current_version+' останется в истории.', 'Сохранить','primary')) return;
    await draft.wait();
    const ref=draft.ref();
    const payload={scene,draft:ref};
    const result = doc && !copy ? await put(base+'/'+doc.diagram_id,{...payload,previous_version:doc.current_version})
      : await post(base,copy?{scene}:payload);
    if (ref&&!copy) list.drafts=list.drafts.filter(d=>d.draft_id!==ref.draft_id);
    list.items = [{diagram_id:result.diagram_id,name:result.scene.name,version:result.version},
      ...list.items.filter(a=>a.diagram_id!==result.diagram_id)];
    open(result);
    toast('Сохранена версия '+result.version,'ok');
  }
  async function publish() {
    const spec = {template:'diagram',diagram_id:doc.diagram_id,diagram_version:doc.version};
    const preview = await post(boards+'/preview',spec);
    const old = (await get(boards)).items.find(b=>b.uid===preview.uid);
    if (!await confirmDialog(old?'Обновить панель в Grafana?':'Опубликовать схему в Grafana?',
        preview.limitations+(old?' Предыдущая версия панели сохранится в истории.':''),'Опубликовать','primary')) return;
    const board = await post(boards,{...spec,replace_revision:old?.revision});
    inventory.items = inventory.items.filter(a=>a.uid!==board.uid).concat(board);
    render();
    toast('Панель передана в Grafana','ok');
  }

  async function refresh(force=false) {
    if (!doc || editing || (pending&&!force) || (document.hidden&&!force)) return;
    const ticket=++generation;
    pending=true;
    try {
      const at=instant();
      const query = new URLSearchParams({version:doc.version});
      if (at) query.set('at',at);
      const result=await get(base+'/'+doc.diagram_id+'/snapshot?'+query);
      if (ticket!==generation) return;
      data=result;
      status.textContent=(at?'История · ':'Срез · ')+date(data.sampled_at)+(at?'':' · каждые 15 с');
    } catch (e) {
      if (ticket!==generation) return;
      data={};
      status.textContent='Данные недоступны · '+e.message;
    } finally { if (ticket===generation) pending=false; }
    paint();
    const hidden=Object.values(data.visual?.nodes||{}).filter(v=>v.visible===false).length;
    if (hidden) status.textContent+=' · скрыто по условию '+hidden;
    const picker=side.querySelector('select');
    const focused=picker && document.activeElement===picker;
    const top=side.scrollTop;
    inspect(top);
    if (focused) side.querySelector('select')?.focus({preventScroll:true});
    side.scrollTop=top;
  }

  // При возврате из журнала, графика или дочерней схемы восстанавливаем именно открытый срез.
  side.addEventListener('click',event=>{
    if (!editing && !stamp.value && data.sampled_at && event.target.closest('a[href^="#/"]') &&
        !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
      rememberSelection(data.sampled_at);
    }
  });
  function rememberSelection(frozenAt) {
    if (editing || !doc) return;
    const query=new URLSearchParams({id:doc.diagram_id,version:doc.version});
    if (frozenAt || stamp.value) query.set('at',frozenAt || instant());
    if (selected) query.set('node',selected);
    setAddress('#/diagrams?'+query);
  }

  function render() {
    generation++; pending=false; data={}; drag=null;
    clear(head).append(el('h1',{},'Схемы'));
    clear(tools);
    if (list.items.length) {
      const library = select([['','Новая схема'],...list.items.map(a=>[a.diagram_id,a.name+' · #'+a.diagram_id])],doc?.diagram_id||'');
      library.setAttribute('aria-label','Открыть схему');
      library.onchange = () => action(async()=>{
        const id=library.value;
        library.value=doc?.diagram_id||'';
        if (await proceed()) open(id?await get(base+'/'+id):null);
      });
      head.append(library);
    }
    draftMenu();
    head.append(drafts,button('Новая',()=>action(async()=>{if(await proceed())open(null);})));
    if (editing) {
      const name = input(scene.name,{maxlength:64,'aria-label':'Название схемы'});
      name.oninput=()=>edit(()=>{scene.name=name.value;},false);
      const addMenu=select([['','+ Элемент'],...Object.entries(types)]);
      addMenu.setAttribute('aria-label','Добавить элемент');
      addMenu.onchange=()=>{if(addMenu.value)add(addMenu.value); addMenu.value='';};
      const snap = el('input',{type:'checkbox',checked:grid,onchange:()=>{grid=snap.checked;paint();}});
      tools.append(name,addMenu,back,forward,el('label',{},snap,' Сетка'));
      status.textContent='Shift + щелчок для выбора нескольких элементов. Стрелки перемещают выделение.';
      tools.append(button('Предпросмотр',()=>action(()=>save(false,true))),button('Сбросить правки',()=>action(discard)));
      if (!doc && !draft.current()) head.append(button('В черновики',()=>action(async()=>{
        if (await proceed()) {
          if (list.items.length) open(await get(base+'/'+list.items[0].diagram_id));
          else open(null);
        }
      })));
      if (!doc && draft.current()) head.append(button('Сохранить копию',()=>action(()=>save(true))));
      if (doc) head.append(button('Закрыть редактор',()=>action(async()=>{
        if (await proceed()) open(await get(base+'/'+doc.diagram_id));
      })),button('Сохранить копию',()=>action(()=>save(true))));
      head.append(el('button',{class:'primary',onclick:()=>action(()=>save())},'Сохранить'));
    } else {
      const history=select([[doc.version,'Версия '+doc.version]]);
      history.setAttribute('aria-label','История версий');
      const key=doc.diagram_id;
      get(base+'/'+key+'/versions').then(result=>{
        clear(history).append(...result.items.map(a=>el('option',{value:a.version},
          'Версия '+a.version+' · '+date(a.created_at))));
        history.value=doc?.version;
      }).catch(fail);
      history.onchange = () => action(async()=>open(await get(base+'/'+key+'?version='+history.value)));
      tools.append(history,stamp,tick,button('Сейчас',()=>{stamp.value='';render();}));
      stamp.onchange=()=>render();
      status.textContent='Загрузка данных…';
      const board=inventory.items.find(b=>b.uid==='h2g-diagram-'+key);
      if (board && doc.version===doc.current_version) head.append(el('a',{href:grafanaBase(shared.info)+board.path+
        (stamp.value?'?to='+Date.parse(instant())+'&from='+(Date.parse(instant())-86400000):''),
        target:'_blank',rel:'noopener'},'Открыть Grafana ↗'));
      if (doc.version===doc.current_version) head.append(button('В Grafana',()=>action(publish)));
      head.append(el('button',{class:'primary',onclick:()=>{editing=true;choose(chosen());render();}},
        doc.version===doc.current_version?'Изменить':'Взять за основу'));
    }
    const scale=select([75,100,125,150,200].map(a=>[a,a+' %']),zoom);
    scale.setAttribute('aria-label','Масштаб');
    scale.onchange=()=>{zoom=Number(scale.value);paint();};
    tools.append(scale);
    paint(); inspect();
    if (!editing) refresh(true);
  }

  const point = e=>new DOMPoint(e.clientX,e.clientY).matrixTransform(canvas.getScreenCTM().inverse());
  canvas.onpointerdown = e=>{
    if (e.button!==0 || drag) return;
    const node=scene.nodes.find(n=>n.id===Number(e.target.closest('[data-id]')?.dataset.id));
    const multi=editing&&(e.shiftKey||e.ctrlKey||e.metaKey||multiple.checked);
    if (!editing || !node || multi || !ids.has(node.id)) choose(node,multi);
    if (editing && node && ids.has(node.id) && picked().every(a=>editable(a.layer))) {
      const p=point(e);
      drag={id:e.pointerId,x:p.x,y:p.y,positions:origin(picked()),before:JSON.stringify(scene),single:multi?null:node};
      canvas.setPointerCapture(e.pointerId);
    }
    paint(); inspect();
  };
  canvas.onpointermove = e=>{
    if (!drag || drag.id!==e.pointerId) return;
    const p=point(e);
    const snap=d=>grid?Math.round(d/10)*10:Math.round(d);
    translate(drag.positions,snap(p.x-drag.x),snap(p.y-drag.y));
    paint();
  };
  canvas.onpointercancel=()=>{
    if (drag) {translate(drag.positions,0,0);drag=null;paint();}
  };
  canvas.onlostpointercapture=()=>{
    if (drag) {
      const {before,single}=drag;
      drag=null;
      if (single && before===JSON.stringify(scene)) {
        choose(single);
        inspect();
      }
      record(before);
      paint();
    }
  };
  function keys(e) {
    if (!editing || busy || drag || e.target.closest('input,select,textarea,dialog,.modal') ||
        document.querySelector('.modal,dialog[open]')) return;
    const ctrl=e.ctrlKey||e.metaKey;
    if (ctrl && (e.code==='KeyZ'||e.code==='KeyY')) {
      e.preventDefault();
      (e.shiftKey||e.code==='KeyY'?forward:back).click();
      return;
    }
    if (e.key==='Escape') {
      multiple.checked=false;
      selectNodes([]);paint();inspect();
      return;
    }
    const nodes=picked();
    if (!nodes.length || nodes.some(a=>!editable(a.layer))) return;
    if (ctrl && e.code==='KeyD') {
      e.preventDefault();copySelection();return;
    }
    const delta={ArrowRight:[1,0],ArrowLeft:[-1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[e.key];
    if (delta) {
      e.preventDefault();
      const step=grid?10:1;
      edit(()=>translate(origin(nodes),delta[0]*step,delta[1]*step),false);
    }
  }
  function before(e) { if (dirty()&&!draft.ready()) e.preventDefault(); }
  function visible() { if (!document.hidden&&!stamp.value) refresh(); }
  const visibleNodes=visibleScene(scene).nodes;
  choose(visibleNodes.find(n=>n.id===Number(params.get('node')))||visibleNodes[0]);
  render();
  const timer = setInterval(visible,15000);
  document.addEventListener('keydown',keys);
  document.addEventListener('visibilitychange',visible);
  window.addEventListener('beforeunload',before);
  return {leave:()=>!busy && proceed(),destroy(){
    generation++;
    draft.reset();
    clearInterval(timer);
    document.removeEventListener('keydown',keys);
    document.removeEventListener('visibilitychange',visible);
    window.removeEventListener('beforeunload',before);
  }};
}
