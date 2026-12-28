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
  if (Math.abs(u-x) >= 205) {
    const d = Math.sign(u-x);
    return ['M',x+91*d,y,'H',(x+u)/2,'V',v,'H',u-95*d].join(' ');
  }
  const d = Math.sign(v-y) || 1;
  return ['M',x,y+46*d,'V',(y+v)/2,'H',u,'V',v-50*d].join(' ');
}

export function draw(canvas, scene, selected, data, editing, grid) {
  const defs = svg('defs',{},
    svg('marker',{id:'head',markerWidth:7,markerHeight:7,refX:6,refY:3.5,orient:'auto'},
      svg('path',{d:'M0 0 L7 3.5 L0 7Z',fill:'var(--hold)'})),
    svg('pattern',{id:'dots',width:10,height:10,patternUnits:'userSpaceOnUse'},
      svg('circle',{cx:1,cy:1,r:0.9,fill:'var(--rule-strong)'})));
  canvas.replaceChildren(defs);
  if (editing && grid) canvas.append(svg('rect',{width:1000,height:560,fill:'url(#dots)'}));
  const map = new Map(scene.nodes.map(n => [n.id,n]));
  for (const edge of scene.links) canvas.append(svg('path',{d:route(map.get(edge.start),map.get(edge.end)),
    fill:'none',stroke:'var(--hold)','stroke-width':2,'marker-end':'url(#head)'}));
  for (const n of scene.nodes) {
    const {value,text,color,unavailable} = reading(n,data);
    const caption = n.source ? text : '';
    const g = svg('g',{'data-id':n.id,transform:'translate('+n.x+' '+n.y+')'},
      svg('title',{},n.label+' '+caption),
      svg('rect',{width:180,height:90,fill:'transparent'}));
    const label = (x,y,t,size,limit=17) => g.append(svg('text',{x,y,fill:'var(--ink)',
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
    if (selected.has(n.id)) g.append(svg('rect',{x:-3,y:-3,width:186,height:96,fill:'none',
      stroke:'var(--pen)','stroke-width':2,'stroke-dasharray':'6 4'}));
    canvas.append(g);
  }
}
