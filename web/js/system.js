import { clear, el, get, grafanaBase, shared } from './core.js';

const STATES = {
  stopped: 'Остановлено', starting: 'Подключение', backfill: 'Загрузка истории',
  live: 'Копирование', error: 'Ошибка',
};

function bytes(value) {
  return value == null ? '—' : `${(value / 1048576).toLocaleString('ru', {
    maximumFractionDigits: 1,
  })} МиБ`;
}

function seconds(value) {
  return value == null ? '—' : `${Math.round(value)} с`;
}

export async function systemPage(view) {
  const body = el('div', {});
  const button = el('button', { type: 'button', onclick: refresh }, 'Обновить');
  view.append(el('div', { class: 'page-head' }, el('h1', {}, 'Система'), button,
    el('a', { class: 'btn', href: `${grafanaBase(shared.info)}/d/h2g-source-health/`,
      target: '_blank', rel: 'noopener' }, 'Открыть дашборд состояния')), body);

  async function refresh() {
    button.disabled = true;
    try {
      const data = await get('/v2/system');
      const history = data.db.history || {};
      const facts = [
        ['Приложение', data.version], ['Версия схемы БД', data.schema_version],
        ['PostgreSQL', data.postgres], ['TimescaleDB', data.timescaledb || 'Не установлено'],
        ['Хранилище истории', data.db.timescale ? 'Гипертаблица' : 'Таблица PostgreSQL'],
        ['Локальная Grafana', data.grafana.version || 'Недоступна'],
        ['База данных', bytes(data.db.db_bytes)], ['Индексы истории', bytes(history.index_bytes)],
        ['Сжатые чанки', bytes(history.compressed_bytes)], ['Свободно на диске комплекта',
          bytes(data.disk_free_bytes)], ['Активные теги', data.db.tags_active],
        ['Записи в истории', data.db.rows],
        ['Хранилище результатов', bytes(data.calculations?.bytes)],
        ['В очереди расчётов', data.calculations?.queue.queued || 0],
        ['Ожидают данных или зависимостей', data.calculations?.queue.waiting || 0],
        ['Время последнего расчёта', data.calculations?.last ? data.calculations.last.elapsed_ms + ' мс' : '—'],
      ];
      const group = (title, items) => el('section', { class:'facts' }, el('h2', {}, title),
        el('dl', {}, items.map(([name, value]) => el('div', {}, el('dt', {}, name), el('dd', {}, value)))));
      clear(body).append(el('section', { class: 'card' },
        el('h2', {}, 'Источники'), table(
          ['Источник', 'Состояние', 'Отставание', 'Опрос', 'Строк/с¹', 'Последняя ошибка'],
          data.sources.map((s) => {
            const last = s.cycles.filter((cycle) => !cycle.error).at(-1);
            return [el('a', { href: '#/loading?' + new URLSearchParams({ source:s.id }) },
              s.id === 'main' ? 'Основной' : s.id), STATES[s.state] || s.state, seconds(s.behind_s), seconds(s.cycle_s),
              last && last.s > 0 ? (last.rows / last.s).toFixed(1) : '—', s.last_error || '—'];
          })), el('p', { class: 'hint' }, '¹ Скорость чтения за последний успешный опрос, включая повторное чтение.')),
        el('div', { class:'system-grid' }, group('Компоненты', facts.slice(0,6)),
          group('Хранилище', facts.slice(6,12)), group('Расчёты', facts.slice(12))));
    } catch (error) {
      clear(body).append(el('div', { class: 'note bad', role: 'alert' }, error.message));
    } finally {
      button.disabled = false;
    }
  }
  await refresh();
}

export function table(head, rows) {
  return el('div', { class: 'table-wrap' }, el('table', {},
    el('thead', {}, el('tr', {}, head.map((label) => el('th', { scope: 'col' }, label)))),
    el('tbody', {}, rows.map((row) => el('tr', {}, row.map((value, i) => el('td', { dataset:{ label:head[i] } }, value)))))));
}

// Поиск в уже загруженном справочнике. Серверный поиск по тегам остаётся отдельным.
export function catalogueTable(head, rows) {
  if (!rows.length) return el('p', { class:'hint' }, 'Список пока пуст.');
  const wrap = table(head, rows);
  if (rows.length < 6) return wrap;
  const filter = el('input', { type:'search', placeholder:'Поиск в списке', 'aria-label':'Поиск в списке' });
  const result = el('span', { class:'muted', role:'status' });
  const norm = s => s.toLowerCase().replaceAll('ё', 'е');
  const index = [...wrap.querySelectorAll('tbody tr')].map(tr =>
    [tr, norm([...tr.cells].map(td => td.textContent).join(' '))]);
  filter.oninput = () => {
    const query = norm(filter.value.trim());
    let visible = 0;
    for (const [tr, text] of index) {
      tr.hidden = !text.includes(query);
      if (!tr.hidden) visible++;
    }
    result.textContent = visible ? visible + ' из ' + index.length : 'Совпадений нет';
  };
  filter.oninput();
  return el('div', { class:'catalogue' }, el('div', { class:'row' }, filter, result), wrap);
}
