import { el, get, grafanaBase, shared, num } from './core.js';
import { date, states } from './balance_fields.js';
import { svg } from './drawing.js';

const day = 86400000;
const hint = text => el('small',{class:'muted'},text);
const line = (...content) => el('div',{class:'detail-line'},...content);
const quality = key => states[key] || states[key?.toLowerCase()] ||
  (key==='STALE'?'Требуется пересчёт':key?'Нет достоверного итога':'Нет окон за период');
const link = (href,label) => el('a',{href},label);
const time = at => new Date(at).toLocaleTimeString('ru');
const charts = (ids,end) => '#/charts?'+new URLSearchParams({
  ids:ids.join(','),range:'custom',from:(end-day)/1000,to:end/1000
});

// Показываем только завершённые окна, пропуски разрывают линию.
function trend(rows) {
  const values=rows.map(r=>r.value).filter(Number.isFinite);
  if (!values.length || rows.length<2) return null;
  const start=Date.parse(rows[0].ends_at), end=Date.parse(rows.at(-1).ends_at);
  if (start===end) return null;
  const min=Math.min(...values), max=Math.max(...values);
  const plot=svg('svg',{viewBox:'0 0 240 64',role:'img','aria-label':'История расчёта за сутки'});
  const color='var(--pen)';
  let prev;
  for (const r of rows) {
    const x=4+232*(Date.parse(r.ends_at)-start)/(end-start);
    const valid=Number.isFinite(r.value);
    const y=!valid?60:max===min?30:53-48*(r.value-min)/(max-min);
    if (valid && prev && Date.parse(r.starts_at)<=prev.end) plot.append(svg('line',{x1:prev.x,y1:prev.y,x2:x,y2:y,stroke:color,'stroke-width':1.5}));
    plot.append(svg('circle',{cx:x,cy:y,r:2.5,fill:valid?color:'var(--warn)'},
      svg('title',{},date(r.ends_at)+' · '+(valid?num(r.value):quality(r.quality)))));
    prev=valid?{x,y,end:Date.parse(r.ends_at)}:null;
  }
  return line(hint('Последние окна за сутки · '+rows.length),plot,
    hint(time(start)+' — '+time(end)+' · '+num(min)+' … '+num(max)));
}

function render(info,inventory,section) {
  const body=el('div',{class:'diagram-details'});
  const end=Date.parse(info.at);
  const asset=info.asset;
  const group=(key,title,...content)=>section('detail-'+info.node_id+'-'+key,title,...content);
  const board=(uid,label,params={})=>{
    const item=inventory.items.find(b=>b.uid===uid);
    if (!item) return null;
    return el('a',{target:'_blank',rel:'noopener',href:grafanaBase(shared.info)+item.path+'?'+
      new URLSearchParams({from:end-day,to:end,...params})},label+' ↗');
  };
  if (asset) {
    const state=!asset.enabled?'Состояния не настроены':info.state || 'Нет состояния на этот момент';
    body.append(line(hint(asset.kind+' · #'+asset.asset_id),el('b',{},asset.name),
      asset.description?hint(asset.description):null,el('span',{class:'detail-state'},state)));
    if (info.connections?.length) {
      body.append(group('connections','Связи объекта · '+info.connections.length,
        hint('Текущая конфигурация. Движение не подтверждено.'),
        ...info.connections.map(c=>line(
          link('#/links?'+new URLSearchParams({asset:asset.asset_id,link:c.link_id}),c.name),
          hint(c.origin+(c.direction==='both'?' ↔ ':' → ')+c.destination+' · '+c.material)))));
    }
    if (asset.enabled) {
      const events=info.events.map(e=>line(el('span',{},(e.kind==='alarm'?'Событие · ':'')+e.name),
        hint(date(e.starts_at)+(e.current?' · на момент среза':' — '+time(e.ends_at)))));
      body.append(group('events','Последние события · '+events.length,...events,
        link('#/events?'+new URLSearchParams({asset:asset.asset_id,at:info.at}),'Открыть журнал'),
        board('h2g-events-'+asset.asset_id,'События в Grafana')));
    }
  }
  if (info.history) {
    const graph=trend(info.history);
    if (graph) body.append(graph);
  }
  for (const [key,label] of [['balances','Балансы'],['metrics','Расчёты']]) {
    const rows=info[key];
    if (!rows.length) continue;
    const items=rows.map(m=>{
      const value=m.value==null?quality(m.quality):num(m.value)+' '+(m.unit||'');
      const detail=m.saved && m.balance;
      const coverage=m.coverage==null?'':' · '+num(100*m.coverage)+' %';
      return line(el('b',{},m.name),el('span',{},m.balance && m.value!=null?'Невязка '+value:value),
        m.ends_at?hint('До '+date(m.ends_at)+coverage):null,
        detail?link('#/balances?'+new URLSearchParams({balance:m.calculation_id,job:m.job_id,at:info.at}),
          'Разобрать итог'):null,
        detail?board('h2g-investigate-'+m.calculation_id,'Разбор в Grafana',
          {'var-shift':m.job_id,from:Date.parse(m.starts_at),to:Date.parse(m.ends_at)}):null);
    });
    if (info['more_'+key]) items.push(hint('Показаны первые 12'));
    body.append(group(key,label+' · '+rows.length+(info['more_'+key]?'+':''),...items));
  }
  if (info.tags.length) {
    const tags=info.tags.map(t=>line(t.datatype==='string'?el('span',{},t.name):link(charts([t.tag_id],end),t.name),
      hint([t.source_id,'#'+t.tag_id,t.unit].filter(Boolean).join(' · '))));
    const ids=info.tags.filter(t=>t.datatype!=='string').map(t=>t.tag_id).slice(0,8);
    body.append(group('tags','Исходные теги · '+info.tags.length+(info.more_tags?'+':''),
      ids.length>1?link(charts(ids,end),'Графики за сутки · '+ids.length):null,...tags,
      info.more_tags?hint('Показаны первые 40'):null));
  }
  return body;
}

export async function inspectDetails(target,doc,node,at,inventory,section) {
  const query=new URLSearchParams({version:doc.version,node_id:node.id,at});
  try {
    const info=await get('/v2/diagrams/'+doc.diagram_id+'/details?'+query);
    // При смене элемента, версии или времени старая область уже снята со страницы.
    if (!target.isConnected) return;
    target.replaceChildren(render(info,inventory,section));
  } catch (e) {
    if (target.isConnected) target.replaceChildren(hint('Детализация недоступна · '+e.message));
  }
}