// Оболочка: навигация по страницам и индикатор копирования в шапке.

import { clear, el, get, grafanaBase, guardGrafana, probeGrafana, shared } from './js/core.js';
import { connectionPage } from './js/connection.js';
import { loadingPage } from './js/loading.js';
import { chartsPage } from './js/charts.js';
import { scriptsPage } from './js/scripts.js';
import { tagsPage } from './js/tags.js';
import { systemPage } from './js/system.js';
import { calendarPage } from './js/calendar.js';
import { calculationsPage } from './js/calculations.js';
import { linksPage } from './js/asset_links.js';
import { balancesPage } from './js/balances.js';
import { boardsPage } from './js/boards.js';
import { diagramsPage } from './js/diagrams.js';
import { eventsPage } from './js/events.js';
import { navigation } from './js/navigation.js';
import { overviewPage } from './js/overview.js';

import { accountPage, allowed, lock, signIn, usersPage } from './js/access.js';

let selectPage;
const PAGES = {
  account:accountPage, users:usersPage,
  overview: overviewPage,
  links: linksPage,
  assets: view => balancesPage(view, 'assets'),
  materials: view => balancesPage(view, 'materials'),
  diagrams: view => diagramsPage(view, hash => {
    if (current?.name !== 'diagrams' || !location.hash.startsWith('#/diagrams')) return;
    history.replaceState(null, '', hash);
    current.hash = hash;
  }),
  events: eventsPage,
  boards: boardsPage,
  connection: connectionPage, loading: loadingPage, charts: chartsPage, scripts: scriptsPage,
  tags: tagsPage, system: systemPage, calendar: calendarPage, calculations: calculationsPage, balances: balancesPage,
};
const STATES = {
  stopped: ['Копирование остановлено', ''],
  starting: ['Подключение к историку…', 'warn'],
  backfill: ['Загрузка истории', 'warn'],
  live: ['Копирование идёт', 'ok'],
  error: ['Ошибка копирования', 'bad'],
};

const TITLES = {
  account:'Мой профиль', users:'Пользователи',
  overview: 'Обзор', assets: 'Объекты', materials: 'Материалы',
  links: 'Связи объектов', diagrams: 'Схемы',
  events: 'Состояния и события',
  boards: 'Панели Grafana',
  connection: 'Подключение', loading: 'Копирование', charts: 'Графики', scripts: 'Скрипты',
  tags: 'Паспорта тегов', system: 'Система', calendar: 'Календарь смен', calculations: 'Расчёты',
  balances: 'Материальные балансы',
};

let current = null;
let opened = false;             // первая страница уже открыта

// Завершаем открытие страницы перед следующим переходом, чтобы корректно
// снять её таймеры и обработчики даже при медленном ответе сервера.
let routing = false;
let pending = false;
async function route() {
  if (routing) { pending = true; return; }
  routing = true;
  try {
    do {
      pending = false;
      await openPage();
    } while (pending && location.hash !== current?.hash);
  } finally { routing = false; }
}

async function openPage() {
  const name = location.hash.slice(2).split('?')[0];
  if (!Object.hasOwn(PAGES, name) || !allowed(name)) {
    const home = shared.user.role==='admin' ? (shared.settings?.server?'overview':'connection')
      : shared.user.role==='viewer' ? 'account' : 'charts';
    history.replaceState(null, '', '#/'+home);
    return openPage();
  }
  const hash = location.hash;
  const page = PAGES[name];
  if (current?.name === name && current.reuse?.()) return;
  if (current && current.leave && !(await current.leave())) {
    // Остаёмся: на странице несохранённые изменения
    history.replaceState(null, '', current.hash);
    return;
  }
  if (location.hash !== hash) { pending = true; return; }
  current?.destroy?.();
  selectPage(name);
  const view = clear(document.getElementById('view'));
  view.dataset.page = name;
  view.setAttribute('aria-busy', 'true');
  document.title = `${TITLES[name] || TITLES.connection} — historian2grafana`;
  scrollTo(0, 0);
  try {
    current = { name, hash, ...(await page(view)) };
    // При переходе фокус встаёт на заголовок новой страницы: экранный диктор его
    // прочитает, а Tab пойдёт дальше по этой странице, а не по шапке. Если за время
    // загрузки пользователь уже ушёл фокусом в саму страницу, фокус не трогаем
    const heading = view.querySelector('h1');
    if (opened && heading && !view.contains(document.activeElement)) {
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
    }
    opened = true;
  } catch (error) {
    // Страница не загрузилась (чаще всего нет связи с приложением): не оставляем её пустой
    console.error(error);
    current = { name, hash };
    clear(view).append(el('div', { class: 'note bad' },
      el('b', {}, 'Страница не открылась. '), error.message, ' ',
      el('button', { class: 'small', type: 'button', onclick: () => {
        current = null;
        route();
      } }, 'Повторить')));
  } finally {
    view.removeAttribute('aria-busy');
  }
}

async function pill() {
  const node = document.getElementById('status-pill');
  try {
    const status = await get('/status');
    const states = status.sources.map((s) => s.state);
    const state = ['error', 'backfill', 'starting', 'live'].find((s) => states.includes(s));
    const [text, kind] = STATES[state || 'stopped'];
    node.textContent = states.length > 1 && state === 'live'
      ? 'Копирование · ' + states.filter(s => s === 'live').length + ' из ' + states.length
      : text;
    node.className = `status ${kind}`;
    const problem = status.sources.find(s => s.state === 'error');
    node.dataset.source = problem?.id || '';
  } catch {
    node.textContent = 'Нет связи с приложением';
    node.className = 'status bad';
    node.dataset.source = '';
  }
}

async function start() {
  const [info, auth] = await Promise.all([get('/info'),get('/auth/me')]);
  shared.info=info;
  if (!auth.user) return signIn(auth.setup);
  shared.user=auth.user;
  const admin = shared.user.role==='admin';
  if (admin) shared.settings=await get('/settings');
  window.addEventListener('session-ended',lock,{once:true});
  async function checkSession() {
    try {
      const current=await get('/auth/me');
      if (current.user?.csrf!==shared.user.csrf) lock();
    } catch { /* временная потеря связи */ }
  }
  window.addEventListener('pageshow',e=>{ if(e.persisted) checkSession(); });
  document.addEventListener('visibilitychange',()=>{ if(!document.hidden) checkSession(); });
  setInterval(checkSession,30000);
  document.getElementById('status-pill').hidden=!admin;
  document.getElementById('profile').textContent=shared.user.login;
  selectPage = navigation(allowed);
  document.body.classList.remove('locked');
  const grafana = document.getElementById('grafana-link');
  grafana.href = grafanaBase(shared.info);
  guardGrafana(grafana);
  if (shared.info && shared.info.version) {
    document.getElementById('footer').textContent = shared.info.version;
  }
  document.getElementById('status-pill').addEventListener('click', e => {
    const source = e.currentTarget.dataset.source;
    location.hash = source ? '#/loading?' + new URLSearchParams({ source }) : '#/loading';
  });
  window.addEventListener('hashchange', route);
  await route();
  if (admin) { pill(); setInterval(pill, 3000); }
  // Grafana проверяется при открытии и при щелчке по ссылке, без постоянного опроса:
  // каждая неудачная проверка оставляет ошибку в консоли браузера
  probeGrafana();
}

start().catch(err=>{
  document.getElementById('entry').textContent='Не удалось открыть приложение. '+err.message+' Обновите страницу для повторного входа.';
});
