import { clear, el, icon, recall, remember, toast } from './core.js';

const groups = [
  ['', [['overview', 'Обзор']]],
  ['Данные', [['connection', 'Подключения'], ['loading', 'Копирование'], ['tags', 'Теги и качество']]],
  ['Аналитика', [['charts', 'Графики'], ['scripts', 'Скрипты'], ['calculations', 'Расчёты']]],
  ['Производство', [['assets', 'Объекты'], ['materials', 'Материалы'], ['calendar', 'Календарь смен'],
    ['balances', 'Балансы'], ['events', 'События']]],
  ['Цифровая тень', [['diagrams', 'Схемы'], ['links', 'Связи объектов']]],
  ['Визуализация', [['boards', 'Панели Grafana']]],
];

const paths = {
  users:'M8 3a4 4 0 1 0 0 8 4 4 0 1 0 0-8M1 21a7 7 0 0 1 14 0M16 4a4 4 0 0 1 0 7m1 3a7 7 0 0 1 6 7',
  account:'M12 3a4 4 0 1 0 0 8 4 4 0 1 0 0-8M4 21a8 8 0 0 1 16 0',
  overview: 'M3 3h7v8H3zM14 3h7v5h-7zM3 15h7v6H3zM14 12h7v9h-7z',
  connection: 'M6 3v5m5-5v5M4 8h9v2a4.5 4.5 0 0 1-9 0zm4.5 7v1a4 4 0 0 0 8 0v-3a4 4 0 0 1 4-4',
  loading: 'M3 3v6h6M3 9a9.5 9.5 0 0 1 18 0m0 12v-6h-6m6 0a9.5 9.5 0 0 1-18 0',
  tags: 'M3 3h9l9 9-9 9-9-9zM8 7a1 1 0 1 0 0 2 1 1 0 1 0 0-2',
  charts: 'M3 4v16h18M6 15l4-6 4 3 6-8',
  scripts: 'M7 6l-5 6 5 6m10-12 5 6-5 6M14 4l-4 16',
  calculations: 'M5 3h14v18H5zM8 7h8M9 12h.2M12 12h.2M15 12h.2M9 16h.2M12 16h.2M15 16h.2',
  assets: 'M9 3h6v5H9zM3 16h6v5H3zM15 16h6v5h-6zM12 8v4M6 16v-4h12v4',
  materials: 'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  calendar: 'M4 5h16v16H4zM8 3v4m8-4v4M4 10h16M8 14h2m4 0h2m-8 3h2',
  balances: 'M12 3v17m-5 0h10M4 6h16M6 6l-4 9a5 5 0 0 0 8 0zM18 6l-4 9a5 5 0 0 0 8 0zM2 15h8m4 0h8',
  events: 'M2 12h5l3-9 4 18 3-9h5',
  links: 'M3 9h6v6H3zM15 3h6v6h-6zM15 15h6v6h-6zM9 12h3V6h3m-3 6v6h3',
  diagrams: 'M3 3h7v6H3zM14 15h7v6h-7zM6 9v9h8M10 6h8v9',
  boards: 'M3 4h18v13H3zM12 17v4m-5 0h10M7 13v-2m5 2V8m5 5V6',
  system: 'M3 6h4m4 0h10M3 18h10m4 0h4M7 4h4v4H7zM13 16h4v4h-4z',
  menu: 'M3 4h18v16H3zM9 4v16',
  find: 'M17 10a7 7 0 1 0-14 0 7 7 0 1 0 14 0m-2 5 6 6',
  moon: 'M20.5 14A9 9 0 0 1 10 3.5 9 9 0 1 0 20.5 14Z',
  sun: 'M17 12a5 5 0 1 0-10 0 5 5 0 1 0 10 0M12 1v2m0 18v2M1 12h2m18 0h2M4 4l1.5 1.5m13 13L20 20M4 20l1.5-1.5m13-13L20 4',
};

function glyph(key) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'icon');
  const path = document.createElementNS(svg.namespaceURI, 'path');
  path.setAttribute('d', paths[key]);
  svg.append(path);
  return svg;
}

export function navigation(allowed) {
  const byId = (id) => document.getElementById(id);
  const rail = byId('rail'), desk = byId('desk'), menu = byId('menu'), shade = byId('shade');
  const narrow = matchMedia('(max-width: 1050px)');
  let collapsed = recall('collapseNav') === true;
  const link = ([key, title]) => el('a', { href: '#/' + key, dataset: { page: key } }, glyph(key), title);
  const available = groups.map(([title,items])=>[title,items.filter(([key])=>allowed(key))]);
  const extra = [['users','Пользователи'],['account','Мой профиль']].filter(([key])=>allowed(key));
  for (const [label, pages] of available) {
    if (!pages.length) continue;
    if (label) byId('nav').append(el('div', { class: 'nav-group' }, label));
    byId('nav').append(...pages.map(link));
  }
  const system = rail.querySelector('[data-page=system]');
  system.hidden=!allowed('system');
  system.prepend(glyph('system'));
  rail.querySelector('.rail-foot').prepend(...extra.map(link));
  menu.append(glyph('menu'));
  byId('close-menu').append(icon('cross'));
  byId('find').prepend(glyph('find'));
  byId('grafana-link').append(icon('external'));
  document.addEventListener('appearance-local-only',()=>toast('Браузер запретил сохранение. Оформление действует до перезагрузки.'));
  const theme = byId('theme-toggle');
  function labelTheme() {
    const dark = document.documentElement.dataset.theme === 'dark';
    theme.title = dark ? 'Включить светлую тему' : 'Включить тёмную тему';
    theme.replaceChildren(glyph(dark ? 'sun' : 'moon'));
  }
  labelTheme();
  document.addEventListener('theme-change', labelTheme);

  function layout(drawer = false) {
    const open = narrow.matches ? drawer : !collapsed;
    menu.setAttribute('aria-expanded', String(open));
    menu.title = open ? 'Свернуть меню' : 'Открыть меню';
    rail.hidden = !open;
    document.body.classList.toggle('with-rail', open);
    desk.inert = narrow.matches && open;
    document.querySelector('.skip').inert = desk.inert;
    shade.hidden = !desk.inert;
    if (desk.inert) byId('close-menu').focus();
  }
  const close = () => {
    if (!shade.hidden) { layout(); menu.focus(); }
  };
  layout();
  narrow.addEventListener('change', () => layout());
  menu.onclick = () => {
    if (!narrow.matches) { collapsed = !collapsed; remember('collapseNav', collapsed); }
    layout(true);
  };
  shade.onclick = byId('close-menu').onclick = close;
  rail.addEventListener('click', e => { if (e.target.closest('a')) close(); });
  document.querySelector('.skip').onclick = e => {
    e.preventDefault();
    close();
    byId('view').focus();
  };

  const dialog = byId('finder'), search = dialog.querySelector('input'), list = dialog.querySelector('nav');
  const pages = [...available.flatMap(([, items]) => items), ...extra];
  if(allowed('system')) pages.push(['system','Система']);
  const aliases = {
    links:'граф маршруты движения материалов', diagrams:'редактор цифровая тень схема', tags:'паспорта тегов сигналов', boards:'дашборды', events:'состояния журнал простои',
    system:'диагностика база данных', balances:'материальные балансы',
    calculations:'показатели задания', loading:'загрузка истории', connection:'historian',
  };
  const norm = s => s.toLowerCase().replaceAll('ё', 'е');
  const render = () => {
    const query = norm(search.value.trim());
    const matches = pages.filter(([key, name]) => norm(name + ' ' + (aliases[key] || '')).includes(query));
    clear(list).append(...matches.map(link));
    if (!matches.length) list.append(el('p', { class: 'muted' }, 'Раздел не найден'));
    list.scrollTop = 0;
  };
  function showFinder() {
    close();
    search.value = '';
    render();
    dialog.showModal();
    search.focus();
  }
  byId('find').onclick = showFinder;
  dialog.querySelector('button').onclick = () => dialog.close();
  dialog.querySelector('form').onsubmit = e => { e.preventDefault(); list.querySelector('a')?.click(); };
  search.oninput = render;
  list.onclick = e => { if (e.target.closest('a')) dialog.close(); };
  dialog.onkeydown = e => {
    if (!['ArrowDown', 'ArrowUp'].includes(e.key)) return;
    e.preventDefault();
    const items = [search, ...list.querySelectorAll('a')];
    const pos = items.indexOf(document.activeElement);
    items[(pos + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
  };
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') close();
    if (e.key === 'Tab' && !shade.hidden) {
      const first = rail.querySelector('.brand'), last = rail.querySelectorAll('a[data-page]:not([hidden])');
      const final = last[last.length-1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); final.focus(); }
      else if (!e.shiftKey && document.activeElement === final) { e.preventDefault(); first.focus(); }
    }
    if (e.ctrlKey && e.code === 'KeyK' && !document.querySelector('#modal-root > *')) {
      e.preventDefault();
      if (!dialog.open) showFinder();
    }
  });
  return (name) => {
    close();
    if (dialog.open) dialog.close();
    for (const item of rail.querySelectorAll('[data-page]')) {
      if (item.dataset.page === name) item.setAttribute('aria-current', 'page');
      else item.removeAttribute('aria-current');
    }
    const selected = rail.querySelector('[aria-current]');
    if (!rail.hidden && selected) selected.scrollIntoView({ block: 'nearest' });
  };
}
