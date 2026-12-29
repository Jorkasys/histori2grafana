// Запуск с Playwright на машине разработки. Все ответы локальные, сервер и БД не требуются.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '../web');
const now = Date.parse('2026-01-02T09:30:00Z') / 1000;
const sources = ['main', 'source_b', 'source_c'].map((id, i) => ({
  id, now, running: true, state: i === 2 ? 'backfill' : 'live', behind_s: [5, 9, 1800][i],
  cycles: Array.from({ length: 60 }, (_, j) => ({
    ts: now - 895 + j * 15, rows: Math.round(460 + 85 * i + 120 * Math.sin(j * .31 + i) +
      (i === 2 && j > 25 ? 350 : 0) + (j * 17 % 80)), s: .4,
  })),
  events: [
    { ts: now - 45 - i * 92, level: 'ok', text: ['Список тегов обновлён', 'Связь восстановлена', 'Загрузка истории продолжена'][i] },
    { ts: now - 410 - i * 71, level: 'ok', text: 'Подключение установлено' },
    { ts: now - 510 - i * 40, level: 'info', text: 'Начало подключения' },
  ],
}));
const sample = {
  sources, disk_free_bytes: 95 * 1024 ** 3,
  db: {
    tags_active: 1824, rows: 27459206, db_bytes: 2970000000,
    source_details: Object.fromEntries(sources.map((s, i) => [s.id, {
      tags_total: [740, 664, 420][i], synced_newest: new Date((now - s.behind_s) * 1000).toISOString(),
    }])),
  },
  calculations: { queue: { queued: 2, waiting: 1 }, last: { elapsed_ms: 43 } },
};

async function checkAppearance(page) {
  const panel=page.locator('#appearance');
  const open=()=>page.locator('#appearance-toggle').click();
  const mode=panel.locator('[name=brightness]');
  const face=panel.locator('[name=typeface]');
  const root=page.locator('html');
  const save=()=>panel.locator('[type=submit]').click();
  const capture=async name=>{
    await page.evaluate(()=>document.fonts.ready);
    if (process.env.H2G_STYLES) await page.screenshot({path:process.env.H2G_STYLES+'/'+name+'.png'});
  };
  await open();
  const looks=await panel.locator('[name=look]').evaluateAll(nodes=>nodes.map(n=>n.value));
  assert.equal(looks.length,8);
  await mode.selectOption('dark');
  await panel.locator('[value=graphite]').check();
  await face.selectOption('Onest');
  assert.equal(await root.getAttribute('data-face'),'Onest');
  await page.keyboard.press('Escape');
  await panel.waitFor({state:'hidden'});
  assert.equal(await root.getAttribute('data-look'),'indigo');
  assert.equal(await root.getAttribute('data-theme'),'light');
  for(const look of looks){
    await open();
    await panel.locator('[value='+look+']').check();
    await mode.selectOption('dark');
    await save();
    await capture(look+'-dark');
    const info=await page.evaluate(()=>{
      const family=getComputedStyle(document.body).fontFamily.split(',')[0];
      return [document.documentElement.dataset.look,document.fonts.check('14px '+family,'Архив 15:02'),
        document.querySelector('.rail').scrollWidth<=document.querySelector('.rail').clientWidth,
        document.documentElement.scrollWidth<=innerWidth];
    });
    assert.deepEqual(info,[look,true,true,true]);
    await page.setViewportSize({width:375,height:720});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'width '+look);
    await page.setViewportSize({width:1366,height:920});
    await page.locator('#theme-toggle').click();
    await capture(look+'-light');
  }
  await page.reload();
  await page.locator('.spark').first().waitFor();
  assert.equal(await root.getAttribute('data-look'),'cobalt');
  await open();
  await panel.locator('[value=indigo]').check();
  await mode.selectOption('dark');
  await capture('chooser');
  await page.setViewportSize({width:375,height:720});
  assert.ok(await panel.evaluate(n=>n.scrollWidth<=n.clientWidth));
  await capture('phone');
  await mode.selectOption('auto');
  await save();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.setViewportSize({width:1366,height:920});
  await page.reload();
  await page.locator('.spark').first().waitFor();
}

async function test(page) {
  const unexpected = [];
  let server = 'A', fail = false;
  page.on('pageerror', e => unexpected.push(e.message));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    const respond = json => route.fulfill({ json });
    if (url.hostname === '127.0.0.1' &&
        ((p === '/api/v2/diagrams/drafts' && route.request().method() === 'POST') ||
         (p === '/api/v2/diagrams/drafts/1' && route.request().method() === 'PUT'))) {
      const body = route.request().postDataJSON();
      return respond({draft_id:1, revision:(body.revision || 0)+1, updated_at:new Date().toISOString()});
    }
    if (url.hostname === '127.0.0.1' && p==='/api/v2/diagrams/images' && route.request().method()==='POST') {
      return respond(route.request().postDataJSON());
    }
    if (url.hostname === '127.0.0.1' && route.request().method() === 'GET') {
      if (p === '/api/auth/me') return respond({user:{login:'A',role:'admin',user_id:1,csrf:'test'}});
      if (p === '/api/info') return respond({ version:'2.1.0', grafana_port:3456 });
      if (p === '/api/health') return respond({ database:'ok' });
      if (p === '/api/settings') return respond({ server, kind:'aveva', include:'' });
      if (p === '/api/status') return respond({ sources, copy:sources[0] });
      if (p === '/api/v2/system') return fail ? route.fulfill({ status:503 }) : respond(sample);
      if (p === '/api/sources') return respond({ items:sources });
      if (p === '/api/v2/diagrams') return respond({items:[]});
      if (p === '/api/v2/diagrams/1') return respond({diagram_id:1,version:2,current_version:2,
        scene:{name:'A',links:[],nodes:[
          {id:1,label:'A',x:10,y:100,kind:'object',color:'#223344'},
          {id:2,label:'B',x:400,y:100,kind:'value',color:'#334455',source:'calc',key:1,age:300,asset_id:1}]}});
      if (p === '/api/v2/diagrams/1/versions') return respond({items:[{version:2}]});
      if (p === '/api/v2/diagrams/1/snapshot') return respond({
        sampled_at:url.searchParams.get('at'),n2:'0',s2:'good',t2:url.searchParams.get('at')});
      if (p === '/api/v2/diagrams/1/details') return respond({node_id:2,at:url.searchParams.get('at'),
        events:[],asset:{asset_id:1,name:'A',kind:'Объект',enabled:true},state:'C',
        tags:[{tag_id:1,name:'A',source_id:'main'}],metrics:[],
        history:[{ends_at:'2026-01-02T09:10:00Z',value:1},{ends_at:'2026-01-02T09:20:00Z',value:0}],
        balances:[{name:'B',balance:true,calculation_id:3,job_id:'4',saved:true,value:0,unit:'kg',coverage:1,
          ends_at:'2026-01-02T09:20:00Z'}]});
      if (p === '/api/v2/balances/3/results/4') return respond({
        version:1,current:true,start:'2026-01-02T09:00:00Z',end:'2026-01-02T09:20:00Z',unit:'kg',
        quality:'GOOD',coverage:1,available_until:now-600,components:[],anomalies:[],warnings:[],
        trace:[now-1800,now-600].map(time=>({time,inlet:1,outlet:1,stock:0,residual:0}))});
      if (p === '/api/v2/dashboards') return respond({items:[],metrics:[]});
      if (p === '/api/v2/materials') return respond({items:[
        {material_id:1,code:'A',name:'A',versions:[{effective:'2026-01-01',unit:'kg'}]}]});
      if (p === '/api/v2/asset-links') return respond({items:[]});
      if (p === '/api/v2/assets') return respond({ items: Array.from({length:8}, (_, i) =>
        ({asset_id:i+1, name:'A'+i, tags:[], kind:'Область'})) });
      if (p === '/api/tags') return respond({ total:1, items:[{
        name:'Signal_A', source:url.searchParams.get('source') || 'main', tag_id:1, quality:0, value:0,
      }] });
      if (p === '/api/v2/tag-profiles/1') return respond({ name:'Signal_A', tag_id:1 });
      const file = path.resolve(root, '.' + (p === '/' ? '/index.html' : p));
      if (file.startsWith(root + path.sep) && fs.existsSync(file)) return route.fulfill({ path:file });
    }
    unexpected.push(url.toString());
    return route.abort();
  });
  const click = selector => page.locator(selector).click();
  const ready = name => page.locator('#view[data-page="' + name + '"]:not([aria-busy]) h1').waitFor();
  const base = 'http://127.0.0.1:7777/';
  await page.goto(base);
  await ready('overview');
  await page.locator('.spark').first().waitFor();
  assert.equal(await page.locator('.spark i.read').count(), 180);
  assert.equal(await page.locator('.activity-log li').count(), 9);
  assert.equal(await page.locator('.source-name').nth(1).getAttribute('href'), '#/loading?source=source_b');
  if (process.env.H2G_UI_PREVIEW) await page.screenshot({path:process.env.H2G_UI_PREVIEW});
  await checkAppearance(page);
  fail = true;
  await click('.page-head button');
  await page.locator('.note.bad').waitFor();
  assert.equal(await page.locator('.spark').count(), 3);
  fail = false;
  await click('.page-head button');
  await page.locator('.note.bad').waitFor({state:'detached'});
  await click('#menu');
  await click('#theme-toggle');
  await page.reload();
  await ready('overview');
  assert.equal(await page.locator('html').getAttribute('data-theme'), 'dark');
  assert.ok(await page.locator('#rail').isHidden());
  await page.goto(base+'#/diagrams');
  await ready('diagrams');
  const layout = await page.evaluate(async () => {
    const {translate,origin,align} = await import('/js/diagram_layout.js');
    const nodes=[{x:100,y:300},{x:420,y:100},{x:800,y:210}];
    const start=origin(nodes);
    const positions=()=>nodes.map(n=>[n.x,n.y]);
    translate(start,500,500);
    const bottom=positions();
    translate(start,-500,-500);
    const top=positions();
    align(nodes,'x',true);
    align(nodes,'y');
    return {bottom,top,row:positions()};
  });
  assert.deepEqual(layout.bottom,[[120,470],[440,270],[820,380]]);
  assert.deepEqual(layout.top,[[0,200],[320,0],[700,110]]);
  assert.deepEqual(layout.row,[[0,200],[350,200],[700,200]]);
  const visuals = await page.evaluate(async () => {
    const {duplicate} = await import('/js/diagram_layout.js');
    const {draw,svg} = await import('/js/drawing.js');
    const a={id:1,label:'A',kind:'object',x:10,y:30,source:'tag',key:1};
    const b={id:2,label:'B',kind:'ellipse',x:210,y:30,fill_from:1,
      colors:[{signal:1,op:'lt',value:'0',color:'#abcdef'}]};
    const scene={nodes:[a,b],links:[{start:1,end:2,direction_from:1}]};
    const canvas=svg('svg',{});
    const render=(state,visible=true)=>{
      draw(canvas,scene,new Set(),{s1:'good',n1:'-2',visual:{
        nodes:{2:{visible,fill:0.25,color:'#abcdef'}},links:{'1:2':state}
      }},false,false);
      return canvas.querySelector('path[data-edge]');
    };
    const back=render('reverse').getAttribute('d');
    const forward=render('forward').getAttribute('d');
    const color=canvas.querySelector('[data-level]').getAttribute('fill');
    const unknown=render('unknown').hasAttribute('marker-end');
    const hidden=render('forward',false)===null&&!canvas.querySelector('g[data-id="2"]');
    const copies=duplicate(scene,[a,b]);
    copies[1].colors[0].value='5';
    return {back,forward,color,unknown,hidden,refs:[copies[1].colors[0].signal,
      copies[1].fill_from,scene.links[1].direction_from],original:b.colors[0].value};
  });
  assert.notEqual(visuals.back,visuals.forward);
  assert.ok(!visuals.back.includes('V'));
  assert.equal(visuals.color,'#abcdef');
  assert.equal(visuals.unknown,false);
  assert.equal(visuals.hidden,true);
  assert.deepEqual(visuals.refs,[3,3,3]);
  assert.equal(visuals.original,'0');
  const shapes = page.locator('.diagram-stage g[data-id]');
  assert.equal(await shapes.count(), 3);
  const position = await shapes.first().getAttribute('transform');
  await page.keyboard.press('ArrowDown');
  assert.notEqual(await shapes.first().getAttribute('transform'), position);
  await page.getByRole('button',{name:'Отменить', exact:true}).click();
  assert.equal(await shapes.first().getAttribute('transform'), position);
  await page.getByLabel('Добавить элемент',{exact:true}).selectOption('circle');
  assert.equal(await shapes.count(), 4);
  await page.getByRole('button',{name:'Отменить', exact:true}).click();
  assert.equal(await shapes.count(), 3);
  const command = name => page.getByRole('button',{name,exact:true}).click();
  await shapes.first().click();
  await shapes.nth(1).click({modifiers:['Shift']});
  await command('Сгруппировать');
  await page.getByText(/^Черновик сохранён/).waitFor({timeout:5000});
  assert.equal(await page.getByLabel('Мои черновики').locator('option').count(),2);
  await command('Дублировать');
  assert.equal(await shapes.count(),5);
  assert.equal(await page.locator('.diagram-stage path[marker-end]').count(),3);
  await command('Отменить');
  await command('+ Слой');
  await shapes.first().click();
  await page.getByLabel('Слой выделения').selectOption('2');
  await page.locator('.layer-line').first().getByLabel('Виден').uncheck();
  assert.equal(await shapes.count(),1);
  for (let i=0;i<4;i++) await command('Отменить');
  const insert = kind => page.getByLabel('Добавить элемент',{exact:true}).selectOption(kind);
  await insert('ellipse');
  await insert('diamond');
  await insert('image');
  await page.getByLabel('Локальное изображение').setInputFiles({
    name:'A.svg', mimeType:'image/svg+xml',
    buffer:Buffer.from('<svg viewBox="0 0 90 45"><circle cx="45" cy="22" r="20"/></svg>'),
  });
  const diagram=page.locator('.diagram-stage');
  await diagram.locator('image[href^="data:image/svg"]').waitFor();
  assert.equal(await diagram.locator('ellipse').count(),1);
  assert.equal(await diagram.locator('polygon').count(),1);
  for (let i=0;i<4;i++) await command('Отменить');
  assert.equal(await shapes.count(),3);
  await page.keyboard.press('Control+k');
  await page.locator('#finder input').fill('объек');
  await page.keyboard.press('Enter');
  await ready('assets');
  await page.locator('.catalogue input').fill('A5');
  assert.equal(await page.locator('tbody tr:visible').count(), 1);
  await page.getByText('Открыть связи',{exact:true}).filter({visible:true}).click();
  await ready('links');
  await page.getByRole('button',{name:'Новая связь'}).click();
  const linkField=name=>page.getByLabel(name,{exact:true});
  assert.equal(await linkField('Начальный объект').inputValue(),'6');
  await linkField('Метод').selectOption('counter');
  await linkField('Правило счётчика').selectOption('wrap');
  assert.equal(await linkField('Единица тега').inputValue(),'kg');
  assert.ok(await linkField('Модуль').isEnabled());
  await linkField('Метод').selectOption('flow');
  assert.ok(await linkField('Модуль').isDisabled());
  await page.locator('.catalog-editor').getByRole('button',{name:'Закрыть'}).click();
  await page.locator('#modal-root .danger').click();
  await page.setViewportSize({width:375,height:720});
  await click('#menu');
  await page.keyboard.press('Escape');
  assert.ok(await page.locator('#rail').isHidden());
  await click('#menu');
  await click('#nav [data-page=tags]');
  await ready('tags');
  await page.locator('.search-tags select').selectOption('source_b');
  await page.locator('.tag-list td').filter({hasText:'source_b'}).waitFor();
  assert.equal(await page.locator('.tag-list tbody td').nth(2).innerText(), '0');
  await click('.tag-list td button');
  await page.getByLabel('Название', {exact:true}).fill('A');
  await click('#menu');
  await click('#rail [data-page=system]');
  await page.getByRole('button',{name:'Отмена'}).click();
  await ready('tags');
  assert.equal(await page.getByLabel('Название', {exact:true}).inputValue(), 'A');
  await click('.tag-detail button.link');
  await page.locator('.modal .danger').click();
  assert.equal(await page.locator('.search-tags select').inputValue(), 'source_b');
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.goto(base+'#/diagrams?id=1&version=2&node=2&at=2026-01-02T09:30:00Z');
  await ready('diagrams');
  await page.locator('.diagram-details svg').waitFor();
  assert.equal(await page.locator('.detail-state').innerText(),'C');
  await page.getByText('Балансы · 1',{exact:true}).click();
  await page.getByText('Разобрать итог',{exact:true}).click();
  await ready('balances');
  await page.getByText('Сменный итог',{exact:true}).waitFor();
  assert.equal(await page.locator('.catalogue').count(),0);
  await page.goBack();
  await page.locator('.diagram-details svg').waitFor();
  assert.equal(await page.getByLabel('Элемент',{exact:true}).inputValue(),'2');
  assert.ok((await page.getByLabel('Момент просмотра',{exact:true}).inputValue()).startsWith('2026-01-02T09:30'));
  server = '';
  await page.goto(base + '#/connection');
  await ready('connection');
  await page.goto(base);
  await ready('connection');
  assert.deepEqual(unexpected, []);
}

(async () => {
  const browser = await chromium.launch({channel:process.env.H2G_BROWSER || undefined});
  try {
    const page = await browser.newPage({viewport:{width:1366,height:920}, colorScheme:'light', timezoneId:'UTC'});
    page.setDefaultTimeout(5000);
    await test(page);
    console.log('Interface OK');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
