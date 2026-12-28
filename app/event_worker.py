"""Пересчёт по суткам UTC, независимо от графика смен и опроса Historian."""
import asyncio
import logging
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone

import asyncpg

from . import events, quality

log = logging.getLogger("calculations")
DAY = timedelta(days=1)
UTC = timezone.utc


async def plan(conn, now):
    today = now.date()
    async with conn.transaction():
        await conn.execute("""
            INSERT INTO event_day(asset_id,version,day)
            SELECT c.asset_id,c.version,$1::date FROM event_current c WHERE c.enabled
            ON CONFLICT DO NOTHING
        """,today)
        # Потребляем только зафиксированные изменения. Конкурентный сбор оставит
        # запись для следующего прохода, даже если пришёл во время пересчёта.
        await conn.execute("""
            WITH changes AS (DELETE FROM event_dirty WHERE tag_id IN
                (SELECT tag_id FROM event_dirty ORDER BY tag_id LIMIT 200 FOR UPDATE SKIP LOCKED)
                RETURNING *)
            UPDATE event_day d SET dirty=true, retry_at=now(), error=NULL
            FROM event_current c
            WHERE (d.asset_id,d.version)=(c.asset_id,c.version) AND c.enabled AND NOT d.dirty
            AND EXISTS (SELECT FROM event_input i JOIN changes w USING(tag_id)
                WHERE (i.asset_id,i.version)=(d.asset_id,d.version)
                AND w.starts_at<d.computed_until+CASE WHEN d.day=(d.computed_until AT TIME ZONE 'UTC')::date
                    THEN interval '0 seconds' ELSE c.padding*interval '1 second' END
                AND w.ends_at>=(d.day::timestamp AT TIME ZONE 'UTC')-c.padding*interval '1 second')
        """)


async def analyse(db,conn,definition,start,end,now):
    pad = timedelta(seconds=definition.padding)
    first, last = start-pad, min(now,end+pad)
    inputs = {}
    count = 0
    for tag in definition.tags:
        row = await quality.inspect_tag(db,tag,first,last,connection=conn)
        if row["coverage_type"]=="archive":
            raise ValueError(f"Тег #{tag} архивируется как событие. Для состояния нужен числовой ряд.")
        count += len(row["spans"])
        if count>300000:
            raise ValueError("Слишком много точек за сутки. Уменьшите число входов.")
        inputs[tag] = row
    # При обычной задержке чтения хвост (последняя граница, сейчас)
    # ещё не известен. Не закрываем активное состояние при каждом опросе.
    # Длительное отставание, напротив, должно явно дать UNSYNCED.
    frontier = min((inputs[r.tag_id]["synced_until"] or 0) for r in definition.rules if r.kind!="alarm")
    if start.timestamp()<frontier<end.timestamp() and now.timestamp()-frontier<=60:
        end = events.moment(frontier)
    rows, conflict = await asyncio.to_thread(events.timeline,definition,inputs,start.timestamp(),end.timestamp())
    return rows, conflict, end


def link_intervals(old, rows):
    """Точное начало имеет приоритет. При смещении обеих границ сохраняем
    идентификатор только для однозначного пересечения одного и того же правила.
    """
    before, after = defaultdict(list), defaultdict(list)
    for r in old:
        before[r["name"]].append((r["starts_at"],r["ends_at"],r["event_id"]))
    for index,(a,b,name,_,_) in enumerate(rows):
        after[name].append((a,b,index))
    links = {}
    for name, intervals in after.items():
        previous = before[name]
        i = 0
        by_old, by_new = defaultdict(list),defaultdict(list)
        for a,b,index in intervals:
            while i<len(previous) and previous[i][1]<=a:
                i+=1
            j = i
            while j<len(previous) and previous[j][0]<b:
                x,_,key = previous[j]
                if x==a:
                    links[index] = key
                by_old[key].append(index)
                by_new[index].append(key)
                j+=1
        for index,keys in by_new.items():
            if len(keys)==1 and len(by_old[keys[0]])==1:
                links[index] = keys[0]
    return links


async def store(conn, key, rows):
    old = await conn.fetch("""
        SELECT event_id,starts_at,ends_at,name,kind,reason FROM state_interval
        WHERE (asset_id,version,day)=($1,$2,$3) AND NOT retired ORDER BY starts_at
    """, *key)
    links = link_intervals(old, rows)
    previous = {r["event_id"]:tuple(r)[1:] for r in old}
    gone = list(previous.keys()-set(links.values()))
    if gone:
        await conn.execute("""
            DELETE FROM state_interval e WHERE event_id=ANY($1::bigint[])
              AND NOT EXISTS (SELECT FROM event_comment n WHERE n.event_id=e.event_id)
        """,gone)
        await conn.execute("UPDATE state_interval SET retired=true WHERE event_id=ANY($1::bigint[])",gone)
    updates, inserts = [], []
    for index,row in enumerate(rows):
        match = links.get(index)
        if not match:
            inserts.append((*key,*row))
        elif previous[match]!=row:
            updates.append((match,row[0],row[1],row[-1]))
    if updates:
        await conn.executemany("""
            UPDATE state_interval SET starts_at=$2,ends_at=$3,reason=$4 WHERE event_id=$1
        """,updates)
    if inserts:
        await conn.copy_records_to_table("state_interval",records=inserts,
            columns=("asset_id","version","day","starts_at","ends_at","name","kind","reason"))


async def run_once(db, conn, now):
    now = now.astimezone(UTC)
    row = await conn.fetchrow("""
        SELECT d.asset_id,d.version,d.day,c.definition FROM event_day d
        JOIN event_current c USING(asset_id,version)
        WHERE c.enabled AND d.day<=$1 AND d.retry_at<=now() AND (
            d.dirty OR d.computed_until<(d.day+1)::timestamp AT TIME ZONE 'UTC'
            OR d.refreshed_at<((d.day+1)::timestamp AT TIME ZONE 'UTC')+c.padding*interval '1 second')
        ORDER BY (d.day=$1) DESC,d.retry_at,d.day DESC LIMIT 1
    """,now.date())
    if not row:
        return False
    key = tuple(row)[:3]
    begin = datetime.combine(row["day"],time.min,tzinfo=UTC)
    end = min(begin+DAY,now)
    if begin>=end:
        return False
    try:
        async with asyncio.timeout(45), conn.transaction(isolation="repeatable_read"):
            definition = events.Definition.model_validate_json(row["definition"])
            rows, conflict, end = await analyse(db,conn,definition,begin,end,now)
            await store(conn,key,rows)
            await conn.execute("""
                UPDATE event_day SET computed_until=$4, refreshed_at=$5, dirty=false, conflict_s=$6,
                    error=NULL,retry_at=now()+interval '30 seconds'
                WHERE (asset_id,version,day)=($1,$2,$3)
            """,*key,end,now,conflict)
    except asyncpg.SerializationError:
        # В это время пользователь запросил пересчёт. Повторим с новым снимком.
        return True
    except Exception as exc:
        log.exception("Ошибка расчёта состояний %s",key)
        message = str(exc) if isinstance(exc,ValueError) else "Ошибка вычисления. Проверьте журнал расчётов."
        await conn.execute("""
            UPDATE event_day SET dirty=true,error=$4,retry_at=now()+interval '5 minutes'
            WHERE (asset_id,version,day)=($1,$2,$3)
        """,*key,message)
    return True


async def loop(db):
    while True:
        try:
            async with db.acquire() as conn:
                now = datetime.now(UTC)
                await plan(conn,now)
                worked = await run_once(db,conn,now)
            await asyncio.sleep(.2 if worked else 3)
        except Exception:
            log.exception("Не удалось обновить журнал событий")
            await asyncio.sleep(5)
