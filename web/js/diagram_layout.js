// Порядок слоёв в документе — от заднего к переднему.
export function normalizeScene(scene) {
  scene.layers ??= [{id:1,name:'Основной',locked:false,visible:true}];
  for (const n of scene.nodes) {
    n.layer ??= scene.layers[0].id;
    n.group ??= null;
  }
  return scene;
}

export function visibleScene(scene) {
  const nodes=scene.layers.filter(l=>l.visible).flatMap(l=>scene.nodes.filter(n=>n.layer===l.id));
  const ids=new Set(nodes.map(n=>n.id));
  return {nodes,links:scene.links.filter(e=>ids.has(e.start)&&ids.has(e.end))};
}

export function members(scene,n) {
  return n.group ? scene.nodes.filter(a=>a.group===n.group) : [n];
}

export function nextId(items,field='id') {
  const used=new Set(items.map(n=>n[field]));
  let id=1;
  while (used.has(id)) id++;
  return id;
}

export function origin(nodes) {
  return nodes.map(n=>({node:n,x:n.x,y:n.y}));
}

// Общая поправка для всего выделения сохраняет расстояния на границах поля.
export function translate(start,dx,dy) {
  const clamp=(axis,limit,d)=>{
    const coords=start.map(p=>p[axis]);
    return Math.max(-Math.min(...coords),Math.min(limit-Math.max(...coords),Math.round(d)));
  };
  dx=clamp('x',820,dx);
  dy=clamp('y',470,dy);
  for (const p of start) {
    p.node.x=p.x+dx;
    p.node.y=p.y+dy;
  }
}

export function align(nodes,axis,distribute=false) {
  const ordered=[...nodes].sort((a,b)=>a[axis]-b[axis]);
  const low=ordered[0][axis],high=ordered.at(-1)[axis];
  ordered.forEach((n,i)=>{
    n[axis]=distribute?Math.round(low+i*(high-low)/(ordered.length-1)):nodes[0][axis];
  });
}

export function duplicate(scene,nodes) {
  const ids=new Map(),groups=new Map();
  const copies=[];
  for (const node of nodes) {
    const id=nextId(scene.nodes);
    ids.set(node.id,id);
    if (node.group&&!groups.has(node.group)) groups.set(node.group,nextId(scene.nodes,'group'));
    const copy={...structuredClone(node),id,group:groups.get(node.group)??null};
    copies.push(copy);
    scene.nodes.push(copy);
  }
  const internal=scene.links.filter(e=>ids.has(e.start)&&ids.has(e.end));
  const ref = id => ids.get(id) ?? id;
  for (const copy of copies) {
    for (const rule of [copy.visible_when,...(copy.colors||[])]) if (rule) rule.signal=ref(rule.signal);
    if (copy.fill_from) copy.fill_from=ref(copy.fill_from);
  }
  for (const edge of internal) {
    const link={...structuredClone(edge),start:ref(edge.start),end:ref(edge.end)};
    if (link.active_when) link.active_when.signal=ref(link.active_when.signal);
    if (link.direction_from) link.direction_from=ref(link.direction_from);
    scene.links.push(link);
  }
  translate(origin(copies),copies.some(n=>n.x>780)?-40:40,copies.some(n=>n.y>430)?-40:40);
  return copies;
}
