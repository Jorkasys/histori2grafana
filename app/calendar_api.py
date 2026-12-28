"""Версионные календари. Развёртка расписания едина для Grafana и скриптов."""

import json
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

Minute = Annotated[int, Field(ge=0, le=1440, strict=True)]
Name = Annotated[str, Field(min_length=1, max_length=100)]


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Shift(Form):
    name: Name
    start: Minute
    end: Minute
    breaks: list[tuple[Minute, Minute]] = Field(default_factory=list, max_length=24)

    @model_validator(mode="after")
    def check_times(self):
        if self.start >= self.end:
            raise ValueError("Окончание смены должно быть позже начала")
        last = self.start
        for a, b in self.breaks:
            if not last <= a < b <= self.end:
                raise ValueError("Упорядочите перерывы внутри смены без пересечений")
            last = b
        return self


Day = Annotated[list[Shift], Field(max_length=24)]


class Schedule(Form):
    effective: date
    cycle: list[Day] = Field(min_length=1, max_length=366)
    exceptions: dict[date, Day] = Field(default_factory=dict, max_length=400)

    @model_validator(mode="after")
    def validate_days(self):
        if not 1900 <= self.effective.year <= 9900 or any(d < self.effective for d in self.exceptions):
            raise ValueError("Проверьте начало действия и даты исключений")
        if not any(self.cycle) and not any(self.exceptions.values()):
            raise ValueError("Нужна хотя бы одна смена")
        for shifts in [*self.cycle, *self.exceptions.values()]:
            if any(a.end > b.start for a, b in zip(shifts, shifts[1:])):
                raise ValueError("Упорядочите смены без пересечений")
        return self


class Calendar(Form):
    name: Name
    zone: Name
    day_start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    schedule: Schedule


async def shifts(conn, calendar_id, start, end):
    rows = await conn.fetch("""
        SELECT p.effective, h.* FROM calendar_period p
        CROSS JOIN LATERAL h2g_expand(p, ($2::timestamptz AT TIME ZONE p.zone)::date - 1,
                                             ($3::timestamptz AT TIME ZONE p.zone)::date) h
        WHERE p.calendar_id=$1 AND h.ends_at > $2::timestamptz AND h.starts_at < $3::timestamptz
        ORDER BY h.starts_at
    """, calendar_id, start, end)
    items = []
    for row in rows:
        if row["starts_at"] >= row["ends_at"] or items and items[-1]["ends_at"] > row["starts_at"]:
            raise ValueError("Проверьте границы смен в день перевода часов")
        items.append({**row, "breaks": json.loads(row["breaks"])})
    return items


async def script_shifts(db, name, start, end):
    async with db.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        ids = await conn.fetch("SELECT calendar_id FROM calendar WHERE "
                               "($1::text IS NULL AND NOT archived) OR name=$1 LIMIT 2", name)
        if len(ids) != 1:
            raise ValueError("Укажите существующий календарь в aggregate_shift через calendar=\"имя\"")
        return await shifts(conn, ids[0][0], start, end)


async def store(conn, key, plan):
    await conn.execute("""
        INSERT INTO calendar_version(calendar_id, effective, schedule) VALUES($1,$2,$3)
    """, key, plan.effective, plan.model_dump_json(exclude={"effective"}))


Period = Literal["current", "previous", "last", "day", "previous_day", "week", "previous_week", "month"]


def calendar_router(db):
    router = APIRouter(prefix="/api/v2")

    @router.get("/calendars")
    async def calendars():
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT c.*, max(v.effective) AS latest FROM calendar c
                JOIN calendar_version v USING (calendar_id)
                GROUP BY c.calendar_id ORDER BY c.archived, c.name
            """)
        return {"items": [dict(row) for row in rows]}

    @router.get("/calendars/{key}/versions")
    async def versions(key: int):
        async with db.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM calendar_version WHERE calendar_id=$1 "
                                    "ORDER BY effective DESC", key)
        if not rows:
            raise HTTPException(404, "Календарь не найден")
        return {"items": [{**r, "schedule": json.loads(r["schedule"])} for r in rows]}

    @router.post("/calendars")
    async def create(body: Calendar):
        async with db.acquire() as conn, conn.transaction():
            if not await conn.fetchval("SELECT EXISTS(SELECT FROM pg_timezone_names WHERE name=$1)",
                                       body.zone):
                raise HTTPException(400, "Часовой пояс отсутствует в PostgreSQL")
            key = await conn.fetchval("""
                INSERT INTO calendar(name, zone, day_start) VALUES ($1,$2,$3)
                ON CONFLICT DO NOTHING RETURNING calendar_id
            """, body.name, body.zone, time.fromisoformat(body.day_start))
            if key is None:
                raise HTTPException(409, "Название календаря уже используется")
            await store(conn, key, body.schedule)
        db.history_revision += 1
        return {"calendar_id": key}

    @router.post("/calendars/{key}/versions")
    async def publish(key: int, body: Schedule):
        async with db.acquire() as conn, conn.transaction():
            first = await conn.fetchval("""
                SELECT (now() AT TIME ZONE zone - (day_start - time '00:00'))::date
                FROM calendar WHERE calendar_id=$1 AND NOT archived FOR UPDATE
            """, key)
            if first is None:
                raise HTTPException(404, "Нет активного календаря")
            latest = await conn.fetchval(
                "SELECT max(effective) FROM calendar_version WHERE calendar_id=$1", key)
            if body.effective <= max(first, latest):
                raise HTTPException(409, "Новая версия должна начинаться после текущих суток и последней версии")
            await store(conn, key, body)
        db.history_revision += 1
        return {"calendar_id": key, "effective": body.effective}

    @router.put("/calendars/{key}/archive")
    async def archive(key: int, archived: bool):
        async with db.acquire() as conn:
            if not await conn.fetchval("UPDATE calendar SET archived=$2 WHERE calendar_id=$1 "
                                       "RETURNING true", key, archived):
                raise HTTPException(404, "Календарь не найден")
        db.history_revision += 1
        return {"archived": archived}

    @router.get("/shifts")
    async def window(calendar_id: int, start: datetime = Query(alias="from"),
                     end: datetime = Query(alias="to")):
        if not start.tzinfo or not end.tzinfo or not timedelta(0) < end-start <= timedelta(days=400):
            raise HTTPException(400, "Нужен интервал до 400 суток с часовым поясом")
        async with db.acquire() as conn:
            try:
                return {"items": await shifts(conn, calendar_id, start, end)}
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc

    @router.get("/calendars/{key}/period")
    async def period(key: int, kind: Period, count: int = Query(1, ge=1, le=366)):
        async with db.acquire() as conn:
            if not await conn.fetchval("SELECT 1 FROM calendar WHERE calendar_id=$1 AND NOT archived", key):
                raise HTTPException(404, "Нет активного календаря")
            if kind in ("current", "last", "previous"):
                n = count if kind == "last" else 1
                rows = await conn.fetch("""
                    SELECT starts_at, ends_at FROM h2g_shifts WHERE calendar_id=$1
                    AND (CASE WHEN $2='current' THEN is_current ELSE ends_at<=now() END)
                    ORDER BY starts_at DESC LIMIT $3
                """, key, kind, n)
                if len(rows) < n:
                    raise HTTPException(404, "Нет нужного числа смен за последний год")
                return {"from": rows[-1]["starts_at"], "to": rows[0]["ends_at"]}
            row = await conn.fetchrow("""
                WITH day AS (
                    SELECT zone, day_start, (now() AT TIME ZONE zone -
                        (day_start - time '00:00'))::date AS d FROM calendar WHERE calendar_id=$1
                ), base AS (
                    SELECT *, CASE $2::text WHEN 'previous_day' THEN d-1
                        WHEN 'week' THEN date_trunc('week', d::timestamp)::date
                        WHEN 'previous_week' THEN date_trunc('week', d::timestamp)::date-7
                        WHEN 'month' THEN date_trunc('month', d::timestamp)::date ELSE d END AS a
                    FROM day
                )
                SELECT (a+day_start) AT TIME ZONE zone AS "from",
                    (a+day_start+CASE WHEN $2='month' THEN interval '1 month'
                        WHEN $2 IN ('week','previous_week') THEN interval '7 days'
                        ELSE interval '1 day' END) AT TIME ZONE zone AS "to" FROM base
            """, key, kind)
            return dict(row)

    return router
