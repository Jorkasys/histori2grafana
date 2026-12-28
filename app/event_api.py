"""Настройка классификации и чтение журнала с необязательной группировкой по сменам."""
import json
from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime, Field

from . import events, calendar_api
from .event_worker import DAY, UTC


class Period(calendar_api.Form):
    asset_id: events.ID
    start: AwareDatetime
    end: AwareDatetime
    calendar_id: events.ID | None = None

    def bounds(self):
        a,b = self.start.astimezone(UTC), self.end.astimezone(UTC)
        if not timedelta(seconds=1)<=b-a<=7*DAY or not 1900<=a.year<=9900:
            raise HTTPException(400,"Выберите интервал от одной секунды до семи суток")
        return a,b


class Note(calendar_api.Form):
    body: str = Field(min_length=1,max_length=1500)
    confirmed: bool = False
    start: AwareDatetime
    end: AwareDatetime


async def shifts(conn, calendar_id, start, end):
    """Единственный адаптер календаря. Интервалы в журнале не меняются."""
    if calendar_id is None:
        return []
    if not await conn.fetchval("SELECT true FROM calendar WHERE calendar_id=$1",calendar_id):
        raise HTTPException(404,"Календарь не найден")
    try:
        blocks = await calendar_api.shifts(conn,calendar_id,start,end)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    if not blocks:
        return []
    # Перерывы заданы от начала местных производственных суток.
    pairs = [(i,r["work_date"],a,b) for i,r in enumerate(blocks) for a,b in r["breaks"]]
    for block in blocks:
        block["breaks"] = []
    if pairs:
        breaks = await conn.fetch("""
            SELECT i,(d+day_start+a*interval '1 minute') AT TIME ZONE zone AS x,
                (d+day_start+b*interval '1 minute') AT TIME ZONE zone AS y
            FROM calendar CROSS JOIN unnest($2::int[],$3::date[],$4::int[],$5::int[]) AS v(i,d,a,b)
            WHERE calendar_id=$1 ORDER BY i,a
        """,calendar_id,*zip(*pairs))
        for i,x,y in breaks:
            block = blocks[i]
            last = block["breaks"][-1][1] if block["breaks"] else block["starts_at"]
            if not last<=x<y<=block["ends_at"]:
                raise HTTPException(400,"Проверьте границы перерывов при переводе часов")
            block["breaks"].append((x,y))
    return blocks


async def current(conn,asset):
    rule = await conn.fetchrow("SELECT * FROM event_current WHERE asset_id=$1",asset)
    if not rule or not rule["enabled"]:
        raise HTTPException(404,"Сначала сохраните активные правила для объекта")
    return rule


def router(db):
    api = APIRouter(prefix="/api/v2")

    @api.get("/states")
    async def listing():
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT c.*,a.name FROM event_current c JOIN asset a USING(asset_id) ORDER BY a.name
            """)
        return {"items":[{**r,"definition":json.loads(r["definition"])} for r in rows]}

    @api.get("/states/{asset}/versions")
    async def versions(asset: int):
        async with db.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM event_rule WHERE asset_id=$1 ORDER BY version DESC",asset)
        return {"items":[{**r,"definition":json.loads(r["definition"])} for r in rows]}

    @api.post("/states",status_code=201)
    async def save(body: events.Definition):
        key = body.asset_id
        async with db.acquire() as conn, conn.transaction():
            if not await conn.fetchval("SELECT true FROM asset WHERE asset_id=$1 FOR UPDATE",key):
                raise HTTPException(404,"Объект не найден")
            old = await conn.fetchval("SELECT version FROM event_current WHERE asset_id=$1",key) or 0
            if old!=body.previous_version:
                raise HTTPException(409,"Правила уже изменены. Обновите страницу.")
            tags = await conn.fetch("""
                SELECT t.tag_id,p.profile->>'archive' AS archive FROM tag t
                LEFT JOIN tag_profile p USING(tag_id) WHERE t.tag_id=ANY($1::int[]) AND t.datatype<>'string'
            """,body.tags)
            if len(tags)!=len(body.tags):
                raise HTTPException(400,"Выберите существующие числовые теги")
            for tag in tags:
                if body.enabled and tag["archive"] not in ("on_change","periodic"):
                    raise HTTPException(400,f"Укажите режим архива в паспорте тега #{tag['tag_id']}")
            version = old+1
            await conn.execute("""
                INSERT INTO event_rule(asset_id,version,definition,enabled,padding)
                VALUES($1,$2,$3,$4,$5)
            """,key,version,body.model_dump_json(exclude={"previous_version"}),body.enabled,body.padding)
            await conn.execute("INSERT INTO event_input SELECT $1,$2,unnest($3::int[])",key,version,body.tags)
        return {"asset_id":key,"version":version}

    @api.post("/events/recalculate",status_code=202)
    async def recalculate(body: Period):
        a,b = body.bounds()
        last = min(b,datetime.now(UTC))
        if last<=a:
            raise HTTPException(400,"Запрошенный период ещё не начался")
        days = (last-timedelta(microseconds=1)).date()-a.date()
        async with db.acquire() as conn, conn.transaction():
            rule = await current(conn,body.asset_id)
            await conn.execute("""
                INSERT INTO event_day(asset_id,version,day)
                SELECT $1,$2,$3::date+i FROM generate_series(0,$4::int) i
                ON CONFLICT(asset_id,version,day) DO UPDATE SET dirty=true,retry_at=now(),error=NULL
            """,body.asset_id,rule["version"],a.date(),days.days)
        return {"days":days.days+1,"version":rule["version"]}

    @api.post("/events/{key}/comments",status_code=201)
    async def annotate(key: int,body: Note):
        async with db.acquire() as conn,conn.transaction():
            row = await conn.fetchrow("""
                SELECT e.* FROM h2g_events e JOIN state_interval i USING(event_id)
                WHERE event_id=$1 FOR UPDATE OF i
            """,key)
            if not row or (row["starts_at"],row["ends_at"])!=(body.start,body.end):
                raise HTTPException(409,"Границы события изменились. Обновите журнал.")
            if body.confirmed and (row["active"] or row["kind"]=="unknown"):
                raise HTTPException(400,"Подтверждать причину можно для завершённого известного состояния")
            await conn.execute("""
                INSERT INTO event_comment(event_id,starts_at,ends_at,body,confirmed) VALUES($1,$2,$3,$4,$5)
            """,key,body.start,body.end,body.body,body.confirmed)
        return {"saved":True}

    @api.get("/events/{asset}/comments")
    async def comments(asset: int):
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT n.*,e.version,e.name,e.retired,e.starts_at AS current_start,e.ends_at AS current_end
                FROM event_comment n JOIN state_interval e USING(event_id)
                WHERE e.asset_id=$1 ORDER BY n.comment_id DESC LIMIT 500
            """,asset)
        return {"items":[dict(r) for r in rows]}

    @api.get("/events")
    async def journal(start: AwareDatetime,end: AwareDatetime,
                      asset_id: int=Query(gt=0,le=2147483647),
                      calendar_id: int|None=Query(None,gt=0,le=2147483647)):
        body = Period(asset_id=asset_id,start=start,end=end,calendar_id=calendar_id)
        a,b = body.bounds()
        async with db.acquire() as conn,conn.transaction(isolation="repeatable_read",readonly=True):
            rule = await current(conn,asset_id)
            config = json.loads(rule["definition"])
            schedule = await shifts(conn,calendar_id,a,b)
            dates = await conn.fetch("""
                SELECT s.*,d.error FROM h2g_event_status s JOIN event_day d USING(asset_id,version,day)
                WHERE s.asset_id=$1 AND s.day BETWEEN $2 AND $3 ORDER BY day
            """,asset_id,a.date(),(b-timedelta(microseconds=1)).date())
            rows = await conn.fetch("""
                SELECT e.*,(SELECT count(*) FROM event_comment n WHERE n.event_id=e.event_id) AS notes
                FROM h2g_events e WHERE e.asset_id=$1 AND e.starts_at<$3 AND e.ends_at>$2
                ORDER BY e.starts_at,e.event_id LIMIT 5001
            """,asset_id,a,b)
            if len(rows)>5000:
                raise HTTPException(400,"Более 5000 событий. Сократите период.")
            deviations = await conn.fetch("""
                SELECT c.name,c.calculation_id,d.job_id,to_timestamp((e->>'start')::float8) AS starts_at,
                       to_timestamp((e->>'end')::float8) AS ends_at,e->>'state' AS reason
                FROM h2g_balance_detail d JOIN balance_version v USING(calculation_id,version)
                JOIN calculation c USING(calculation_id,version)
                CROSS JOIN LATERAL jsonb_array_elements(d.anomalies) e
                WHERE v.asset_id=$1 AND d.starts_at<$3 AND d.ends_at>$2
                  AND to_timestamp((e->>'start')::float8)<$3 AND to_timestamp((e->>'end')::float8)>$2
                ORDER BY starts_at DESC LIMIT 200
            """,asset_id,a,b)
        short = config["short_s"]
        groups = [{**events.summary(rows,max(a,r["starts_at"]),min(b,r["ends_at"]),r["breaks"],short),
                   "name":r["shift_name"],"effective":r["effective"]} for r in schedule]
        return {"version":rule["version"],"items":[dict(r) for r in rows],"days":[dict(r) for r in dates],
                "balances":[dict(r) for r in deviations],"shifts":groups,
                "summary":events.summary(rows,a,b,[pair for r in schedule for pair in r["breaks"]],short)}

    return api
