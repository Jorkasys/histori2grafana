import { ago, bytes, clear, count, dateTime, el, get, num } from './core.js';
import { sourceQuery } from './sources.js';
import { table } from './system.js';

const states = {
  stopped: ['Остановлено', ''], starting: ['Подключение', 'warn'], backfill: ['Загрузка истории', 'warn'],
  live: ['Копирование', 'ok'], error: ['Ошибка', 'bad'],
};
const name = id => id === 'main' ? 'Основной' : id;
const href = (id, page = 'loading') => '#/' + page + '?' + sourceQuery(id);
const clock = ts => new Date(ts * 1000).toLocaleTimeString('ru-RU');
const size = n => n == null ? '—' : bytes(n);
const total = n => n == null ? '—' : count(n);

function details(title, link, action, rows) {
  return el('section', { class: 'facts' },
    el('div', { class: 'row' }, el('h2', {}, title), el('a', { href: link }, action)),
    el('dl', {}, rows.map(([key, value]) => el('div', {}, el('dt', {}, key), el('dd', {}, value)))));
}

// Одна шкала времени и высоты для всех источников. Пустое окно отличается от успешного опроса с 0 строк.
function activity(sources, now) {
  const start = now - 900;
  const series = sources.map(source => {
    const bins = Array.from({ length: 60 }, () => ({ polls: 0, errors: 0, rows: 0 }));
    for (const cycle of source.cycles) {
      if (cycle.ts < start || cycle.ts > now) continue;
      const bin = bins[Math.min(59, Math.floor((cycle.ts - start) / 15))];
      if (cycle.error) bin.errors++;
      else { bin.polls++; bin.rows += cycle.rows; }
    }
    return bins;
  });
  const peak = series.reduce((max, bins) => Math.max(max, ...bins.map(b => b.rows)), 1);
  return series.map(bins => {
    const rows = bins.reduce((sum, b) => sum + b.rows, 0);
    const errors = bins.reduce((sum, b) => sum + b.errors, 0);
    if (!bins.some(b => b.polls || b.errors)) return el('span', { class: 'muted' }, 'Опросов не было');
    return el('div', { class: 'spark', role: 'img',
      'aria-label': 'За 15 минут прочитано строк ' + count(rows) + ', ошибок ' + count(errors) },
      bins.map((b, i) => el('i', {
        class: (b.polls ? 'read' : '') + (b.errors ? ' error' : ''),
        title: clock(start + i * 15) + ' – ' + clock(start + (i + 1) * 15) +
          (b.polls ? ' · строк ' + count(b.rows) : b.errors ? '' : ' · нет опросов') +
          (b.errors ? ' · ошибок ' + count(b.errors) : ''),
        style: '--level:' + (100 * b.rows / peak) + '%',
      })));
  });
}

function snapshot(data, now) {
  const { db, sources, calculations } = data;
  const bars = activity(sources, now);
  const rows = sources.map((s, i) => {
    const [label, kind] = states[s.state] || ['Неизвестно', 'warn'];
    const detail = db.source_details?.[s.id];
    const lag = !s.running || s.behind_s == null ? '—' : s.behind_s < 1 ? '< 1 с' : ago(s.behind_s);
    return [
      el('a', { class: 'source-name', href: href(s.id) }, name(s.id)),
      el('span', { class: 'signal ' + kind }, label),
      bars[i], count(detail?.tags_total), lag, dateTime(detail?.synced_newest),
      el('a', { href: href(s.id, 'connection'), 'aria-label': 'Настройки подключения ' + name(s.id) }, 'Настроить'),
    ];
  });
  const events = sources.flatMap(s => s.events.map(e => ({ ...e, source: s.id })))
    .sort((a, b) => b.ts - a.ts).slice(0, 10);
  const queue = calculations?.queue;
  return [
    ...sources.filter(s => s.last_error).map(s => el('div', { class: 'note bad' },
      el('a', { href: href(s.id) }, name(s.id)), ' — ', s.last_error)),
    el('section', { class: 'sources-summary' },
      el('div', { class: 'row' }, el('h2', {}, 'Источники Historian'),
        el('a', { href: '#/connection' }, 'Подключения')),
      table(['Источник', 'Состояние', 'Чтение за 15 минут', 'Тегов', 'Задержка', 'Последняя синхронизация', 'Подключение'], rows),
      sources.some(s => s.cycles.length) && el('p', { class: 'hint' }, 'Высота столбца показывает число прочитанных строк за 15 с с учётом повторного чтения. Красная отметка означает ошибку.')),
    el('div', { class: 'overview-split' + (events.length ? '' : ' empty-log') },
      el('section', {}, el('h2', {}, 'Последние записи журнала'),
        events.length ? el('ol', { class: 'activity-log' }, events.map(e => el('li', { class: e.level },
          el('time', { title: dateTime(e.ts) },
            new Date(e.ts*1000).toDateString() === new Date(now*1000).toDateString() ? clock(e.ts) : dateTime(e.ts)),
          el('a', { href: href(e.source) }, name(e.source)), el('span', {}, e.text)))) :
          el('p', { class: 'muted' }, 'Записи появятся после запуска копирования. ',
            el('a', { href: '#/loading' }, 'Открыть копирование'))),
      el('div', {},
        details('Хранилище', '#/system', 'Диагностика', [
          ['Активные теги', total(db.tags_active)], ['Строк в архиве', total(db.rows)],
          ['Размер базы', size(db.db_bytes)], ['Свободно на диске', size(data.disk_free_bytes)],
        ]),
        details('Расчёты', '#/calculations', 'К показателям', [
          ['В очереди', queue ? count(queue.queued) : '—'], ['Ожидают данных', queue ? count(queue.waiting) : '—'],
          ['Последний расчёт', calculations?.last?.elapsed_ms == null ? '—' : num(calculations.last.elapsed_ms) + ' мс'],
        ]))),
  ];
}

export function overviewPage(view) {
  const content = el('div', {});
  const stamp = el('span', { class: 'muted', role: 'status' });
  const message = el('div', { role: 'alert' });
  const button = el('button', { type: 'button', onclick: refresh }, 'Обновить');
  view.append(el('div', { class: 'page-head' }, el('h1', {}, 'Обзор'), stamp, button), message, content);
  async function refresh() {
    button.disabled = true;
    clear(message);
    if (!content.childElementCount) content.append(el('p', { class:'muted' }, 'Загрузка состояния источников…'));
    content.setAttribute('aria-busy', 'true');
    try {
      const data = await get('/v2/system');
      const now = data.sources.length ? Math.max(...data.sources.map(s => s.now)) : Date.now() / 1000;
      const sections = snapshot(data, now);
      content.replaceChildren(...sections);
      stamp.textContent = 'Снимок на ' + dateTime(now);
    } catch (error) {
      if (!stamp.textContent) clear(content);
      message.append(el('div', { class: 'note bad' }, 'Не удалось обновить обзор. ', error.message,
        ' ', el('a', { href: '#/loading' }, 'Перейти к копированию')));
    } finally {
      button.disabled = false;
      content.removeAttribute('aria-busy');
    }
  }
  refresh();
}
