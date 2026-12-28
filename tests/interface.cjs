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
      if (p === '/api/info') return respond({ version:'2.0.3', grafana_port:3456 });
      if (p === '/api/health') return respond({ database:'ok' });
      if (p === '/api/settings') return respond({ server, kind:'aveva', include:'' });
      if (p === '/api/status') return respond({ sources, copy:sources[0] });
      if (p === '/api/v2/system') return fail ? route.fulfill({ status:503 }) : respond(sample);
      if (p === '/api/sources') return respond({ items:sources });
      if (p === '/api/v2/diagrams') return respond({items:[]});
      if (p === '/api/v2/dashboards') return respond({items:[],metrics:[]});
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
