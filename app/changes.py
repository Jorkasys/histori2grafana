"""Интервалы, которые меняют опубликованные результаты расчётов."""
from datetime import datetime, timedelta, timezone


async def notify_events(conn, ids, start, end, watermarks):
    # Текущий день опрашивается по расписанию. Пустое окно в обычном цикле
    # не должно инициировать ещё один полный расчёт. Предыдущим суткам
    # могут понадобиться до двух часов данных справа для фильтров правил.
    now = datetime.now(timezone.utc)
    boundary = now.replace(hour=0,minute=0,second=0,microsecond=0)+timedelta(hours=2)
    previous = {key:upper for key,_,upper in watermarks}
    advances = [(key,previous.get(key,start)) for key in ids if previous.get(key,start)<min(end,boundary)]
    if advances:
        await mark_events(conn, [k for k,_ in advances], [t for _,t in advances], [end]*len(advances))


async def mark_events(conn, ids, starts, ends, *, until_next=False):
    # Отдельная очередь. Вычислитель состояний не потребляет изменения, нужные расчётам R03.
    await conn.execute("""
        INSERT INTO event_dirty AS old(tag_id,starts_at,ends_at)
        SELECT v.tag_id,coalesce(v.first_ts,'-infinity'),
               coalesce(CASE WHEN $4::boolean THEN
                  (SELECT ts FROM tag_value WHERE tag_id=v.tag_id AND ts>v.last_ts ORDER BY ts LIMIT 1)
                  ELSE v.last_ts END,'infinity')
        FROM unnest($1::int[], $2::timestamptz[], $3::timestamptz[]) v(tag_id,first_ts,last_ts)
        WHERE EXISTS (SELECT FROM event_input i JOIN event_current c USING(asset_id,version)
                      WHERE i.tag_id=v.tag_id AND c.enabled)
        ORDER BY v.tag_id
        ON CONFLICT(tag_id) DO UPDATE SET starts_at=least(old.starts_at,excluded.starts_at),
            ends_at=greatest(old.ends_at,excluded.ends_at)
    """, list(ids), starts, ends, until_next)


async def record(conn, ids, bounds=None):
    if not ids:
        return
    bounds = bounds or {}
    starts, ends = zip(*(bounds.get(key, (None, None)) for key in ids))
    await mark_events(conn, ids, starts, ends, until_next=True)
    await conn.execute("""
        INSERT INTO changed_interval (tag_id, starts_at, ends_at)
        SELECT ids.tag_id, coalesce(ids.first_change, '-infinity'),
               coalesce((SELECT ts FROM tag_value WHERE tag_id = ids.tag_id AND ts > ids.last_change
                         ORDER BY ts LIMIT 1), 'infinity')
        FROM unnest($1::int[], $2::timestamptz[], $3::timestamptz[]) ids(tag_id, first_change, last_change)
        WHERE EXISTS (SELECT FROM calculation_tag t JOIN calculation c USING (calculation_id, version)
                      WHERE t.tag_id=ids.tag_id)
        ORDER BY ids.tag_id
        ON CONFLICT (tag_id) DO UPDATE SET
            starts_at = least(changed_interval.starts_at, EXCLUDED.starts_at),
            ends_at = greatest(changed_interval.ends_at, EXCLUDED.ends_at)
    """, list(ids), starts, ends)
