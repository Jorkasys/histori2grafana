import { num } from './core.js';

export const types = {object:'Объект', value:'Значение', gauge:'Шкала', circle:'Индикатор', label:'Текст',
  ellipse:'Эллипс', diamond:'Ромб', image:'Изображение'};
const statuses = {missing:'Нет данных',stale:'Устарело',bad:'Плохое качество',unsynced:'Задержка архива',
  incomplete:'Нет итога',unknown:'Неизвестно'};
const palette = {run:'var(--ok)', stop:'var(--bad)', wait:'var(--warn)', alarm:'var(--bad)'};

export function reading(item, data) {
  const value = data['n'+item.id], status = data['s'+item.id];
  const text = value == null ? statuses[status] || '—' :
    item.source !== 'state' && String(Number(value)) === value ? num(Number(value)) : value;
  return {value, text, unavailable:value == null, color:status && value == null ? 'var(--hold)' :
    palette[status] || item.color};
}

export function svg(tag, attrs, ...children) {
  const node = document.createElementNS('http://www.w3.org/2000/svg',tag);
  for (const [k,v] of Object.entries(attrs)) node.setAttribute(k,v);
  node.append(...children);
  return node;
}

function route(a,b) {
  const x = a.x+90, y = a.y+45, u = b.x+90, v = b.y+45;
  if (Math.abs(u-x) >= 190) {
    const d = Math.sign(u-x);
    if (y===v) return ['M',x+91*d,y,'H',u-92*d].join(' ');
    return ['M',x+91*d,y,'H',(x+u)/2,'V',v,'H',u-95*d].join(' ');
  }
  if (Math.abs(v-y)<100) {
    const d=Math.min(y,v)>84?-1:1;
    const detour=d<0?Math.min(y,v)-73:Math.max(y,v)+73;
    return ['M',x,y+46*d,'V',detour,'H',u,'V',v+49*d].join(' ');
  }
  const d = Math.sign(v-y);
  return ['M',x,y+46*d,'V',(y+v)/2,'H',u,'V',v-50*d].join(' ');
}

export const linkStates={forward:'Активна · прямо',reverse:'Активна · обратно',
  inactive:'Неактивна',unknown:'Нет подтверждения',static:'По схеме'};

export function draw(canvas, scene, selected, data, editing, grid, prefix='') {
  const defs = svg('defs',{},
    svg('marker',{id:prefix+'head',markerWidth:7,markerHeight:7,refX:6,refY:3.5,orient:'auto'},
      svg('path',{d:'M0 0 L7 3.5 L0 7Z',fill:'var(--hold)'})),
    svg('marker',{id:prefix+'active',markerUnits:'userSpaceOnUse',markerWidth:13,markerHeight:13,viewBox:'0 0 7 7',refX:6,refY:3.5,orient:'auto'},
      svg('path',{d:'M0 0 L6 3.5 L0 7Z',fill:'var(--ok)'})),
    svg('pattern',{id:prefix+'dots',width:10,height:10,patternUnits:'userSpaceOnUse'},
      svg('circle',{cx:1,cy:1,r:0.9,fill:'var(--rule-strong)'})));
  canvas.replaceChildren(defs);
  if (editing && grid) canvas.append(svg('rect',{width:1000,height:560,fill:'url(#'+prefix+'dots)'}));
  const visual = editing ? null : data.visual;
  const nodes=scene.nodes.filter(n=>visual?.nodes?.[n.id]?.visible!==false);
  const map = new Map(nodes.map(n => [n.id,n]));
  for (const edge of scene.links) {
    if (!map.has(edge.start)||!map.has(edge.end)) continue;
    const key=edge.start+':'+edge.end;
    const dynamic=edge.active_when||edge.direction_from;
    const state=visual?.links?.[key] || (dynamic&&!editing?'unknown':'static');
    const [a,b]=state==='reverse'?[map.get(edge.end),map.get(edge.start)]:[map.get(edge.start),map.get(edge.end)];
    const active=state==='forward'||state==='reverse';
    const attrs={d:route(a,b),fill:'none','data-edge':key,'data-state':state,
      stroke:active?'var(--ok)':state==='unknown'?'var(--warn)':'var(--hold)','stroke-width':active?3:2};
    if (active||state==='static') attrs['marker-end']='url(#'+prefix+(active?'active':'head')+')';
    if (state==='inactive') {attrs['stroke-dasharray']='3 6';attrs.opacity=0.65;}
    if (state==='unknown') attrs['stroke-dasharray']='9 4';
    canvas.append(svg('path',attrs,svg('title',{},a.label+' → '+b.label+' · '+linkStates[state])));
    if (state==='unknown') {
      const x=(a.x+b.x)/2+90,y=(a.y+b.y)/2+45;
      canvas.append(svg('circle',{cx:x,cy:y,r:8,fill:'var(--paper)',stroke:'var(--warn)'}),
        svg('text',{x,y:y+5,'text-anchor':'middle',fill:'var(--warn)','font-weight':700},'?'));
    }
  }
  for (const n of nodes) {
    const current=reading(n,data);
    const {value,text,unavailable}=current;
    const style=visual?.nodes?.[n.id]||{};
    const uncertain=!editing && ((n.visible_when && style.visible==null) ||
      (n.fill_from && style.fill==null) || style.color===null || (n.colors?.length&&!visual));
    const color=uncertain?'var(--hold)':style.color||current.color;
    const caption = n.source ? text : '';
    const g = svg('g',{'data-id':n.id,transform:'translate('+n.x+' '+n.y+')'},
      svg('title',{},n.label+' '+caption),
      svg('rect',{width:180,height:90,fill:'transparent'}));
    const level=()=>{
      if (style.fill==null||style.fill===0) return;
      const clipId=prefix+'level'+n.id;
      const bounds=n.kind==='diamond'?svg('polygon',{points:'90,0 180,45 90,90 0,45'}):
        n.kind==='ellipse'?svg('ellipse',{cx:90,cy:45,rx:89,ry:44}):svg('rect',{width:180,height:90});
      defs.append(svg('clipPath',{id:clipId},bounds));
      const height=style.fill*90;
      g.append(svg('rect',{y:90-height,width:180,height,fill:color,'fill-opacity':0.32,
        'data-level':style.fill,'clip-path':'url(#'+clipId+')'}));
    };
    const label = (x,y,t,size,limit=17) => g.append(svg('text',{x,y,
      fill:(n.kind==='label'||n.kind==='image')&&n.colors?.length?color:'var(--ink)',
      'font-size':size,'text-anchor':'middle','font-weight':size>18?600:500},
      t.length>limit?t.slice(0,limit-1)+'…':t));
    if (n.kind==='image') {
      if (n.image && /^data:image\/(?:png|svg\+xml);base64,/.test(n.image)) {
        g.append(svg('image',{x:0,y:0,width:180,height:n.source?48:66,
          preserveAspectRatio:'xMidYMid meet',href:n.image}));
      } else {
        g.append(svg('rect',{x:2,y:2,width:176,height:44,stroke:color,fill:'none','stroke-dasharray':'5 3'}));
        label(90,30,'Выберите файл',14);
      }
      label(90,n.source?65:85,n.label,15,20);
      if (n.source) label(90,85,text,17);
    } else if (n.kind==='ellipse'||n.kind==='diamond') {
      const style={fill:color,'fill-opacity':0.09,stroke:color,'stroke-width':2};
      const diamond=n.kind==='diamond';
      g.append(diamond?svg('polygon',{points:'90,0 180,45 90,90 0,45',...style}):
        svg('ellipse',{cx:90,cy:45,rx:89,ry:44,...style}));
      level();
      label(90,n.source?40:50,n.label,16,diamond?11:16);
      if (n.source) label(90,59,text,16,diamond?10:15);
    } else if (n.kind==='circle') {
      g.append(svg('circle',{cx:90,cy:23,r:17,fill:color,'fill-opacity':0.16,stroke:color,'stroke-width':2}),
        svg('circle',{cx:90,cy:23,r:8,fill:color}));
      label(90,60,n.label,17);
      if (n.source) label(90,82,text,17);
    } else {
      if (n.kind!=='label') {
        g.append(svg('rect',{width:180,height:90,fill:'var(--paper)'}));
        if (n.kind==='object') g.append(svg('rect',{width:180,height:90,fill:color,'fill-opacity':0.08}),
          svg('rect',{width:5,height:90,fill:color}));
        else g.append(svg('path',{d:'M0 1H180',stroke:color,'stroke-width':3}));
      }
      if (n.kind==='object') level();
      const gauge = n.kind==='gauge';
      label(90,n.source?28:49,n.label,n.source?16:19,16);
      if (n.source) label(90,gauge?59:66,text,unavailable||text.length>10?16:24,16);
      if (gauge) {
        g.append(svg('rect',{x:12,y:71,width:156,height:7,fill:'var(--rule)'}));
        if (!unavailable && Number.isFinite(Number(value))) {
          const fraction = Math.min(1,Math.max(0,(Number(value)-n.low)/(n.high-n.low)));
          g.append(svg('rect',{x:12,y:71,width:156*fraction,height:7,fill:color}));
        }
      }
    }
    if (uncertain) {
      g.append(svg('circle',{cx:171,cy:8,r:10,fill:'var(--warn)'}),
        svg('text',{x:171,y:13,'text-anchor':'middle',fill:'var(--paper)','font-weight':700},'?'));
    }
    if (selected.has(n.id)) g.append(svg('rect',{x:-3,y:-3,width:186,height:96,fill:'none',
      stroke:'var(--pen)','stroke-width':2,'stroke-dasharray':'6 4'}));
    canvas.append(g);
  }
}
