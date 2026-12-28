"""Определения показателей, очередь и выдача результатов."""

import json
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import scripts
from .calendar_api import shifts

UTC = timezone.utc
MAX_BATCH = 200
GRAPH_LOCK = 81002749


class Definition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    code: str = Field(min_length=1, max_length=scripts.MAX_CODE)
    output: str = Field(min_length=1, max_length=200)
    unit: str = Field(default="", max_length=32)
    mode: Literal["manual", "periodic", "on_data", "shift", "day"]
    minutes: int = Field(default=60, ge=1, le=1440)
    calendar_id: int | None = None
    history_days: int = Field(default=0, ge=0, le=400)
    min_coverage: float = Field(default=1, gt=0, le=1)

    @model_validator(mode="after")
    def check_calendar(self):
        if self.mode in ("shift", "day") and self.calendar_id is None:
            raise ValueError("Выберите календарь")
        if self.mode not in ("shift", "day"):
            self.calendar_id = None
        if self.mode not in ("periodic", "on_data"):
            self.minutes = 60
        return self


async def invalidate_dependents(conn, key, start=None, end=None):
    await conn.execute("""
        WITH RECURSIVE descendants(id) AS (
            SELECT $1::integer UNION
            SELECT d.calculation_id FROM calculation_dependency d
            JOIN calculation c USING (calculation_id, version)
            JOIN descendants x ON x.id=d.dependency_id
        )
        UPDATE calculation_job j SET state='queued', ready_at=now(),
            generation=generation+1, detail=NULL
        FROM calculation c JOIN descendants x ON x.id=c.calculation_id
        WHERE j.calculation_id=c.calculation_id AND j.version=c.version AND c.enabled
          AND j.state<>'cancelled'
          AND ($2::timestamptz IS NULL OR (j.starts_at >= $2 AND j.ends_at <= $3))
    """, key, start, end)


async def save(conn, body, key=None, *, balance=False, tag_ids=()):
    program = scripts.Program(body.code)
    await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", GRAPH_LOCK)
    if body.calendar_id and not await conn.fetchval(
            "SELECT true FROM calendar WHERE calendar_id=$1", body.calendar_id):
        raise ValueError("Календарь не найден")
    options = body.model_dump(exclude={"name", "code"})
    if balance:
        options["kind"] = "balance"
    previous = None
    if key is not None:
        previous = await conn.fetchrow("""
            SELECT c.*, v.options FROM calculation c JOIN calculation_version v USING (calculation_id, version)
            WHERE c.calculation_id=$1 FOR UPDATE OF c
        """, key)
        if previous is None:
            raise LookupError("Показатель не найден")
        if (json.loads(previous["options"]).get("kind") == "balance") != balance:
            raise ValueError("Этот показатель редактируется на другой странице")
    dependency_ids = sorted(program.calculations)
    parents = await conn.fetch("""
        SELECT c.calculation_id, v.options FROM calculation c
        JOIN calculation_version v USING (calculation_id, version)
        WHERE c.calculation_id=ANY($1::integer[])
    """, dependency_ids)
    if len(parents) != len(dependency_ids):
        raise ValueError("В формуле указан неизвестный ID расчёта")
    if key in dependency_ids or key is not None and await conn.fetchval("""
        WITH RECURSIVE ancestors(id) AS (
            SELECT unnest($1::int[]) UNION
            SELECT d.dependency_id FROM calculation_dependency d
            JOIN calculation c USING (calculation_id, version)
            JOIN ancestors a ON a.id=d.calculation_id
        ) SELECT EXISTS (SELECT FROM ancestors WHERE id=$2)
    """, dependency_ids, key):
        raise ValueError("Формула создаёт цикл зависимостей")
    schedule = ("mode", "minutes", "calendar_id")
    for parent in parents:
        opt = json.loads(parent["options"])
        if any(opt[k] != options[k] for k in schedule):
            raise ValueError("Зависимые расчёты должны использовать одинаковые окна")
    if previous and any(json.loads(previous["options"])[k] != options[k] for k in schedule):
        if await conn.fetchval("""
            SELECT EXISTS (SELECT FROM calculation_dependency d
                JOIN calculation c USING (calculation_id, version) WHERE dependency_id=$1)
        """, key):
            raise ValueError("Сначала переведите зависимые показатели на другое расписание")
    ids = set(tag_ids)
    for name in set(program.tags + program.shift_tags + program.profile_tags):
        tag = await conn.fetchval("""
            SELECT tag_id FROM tag WHERE lower(name)=lower($1)
            ORDER BY (name=$1) DESC, tag_id LIMIT 1
        """, name)
        if tag is None:
            raise ValueError(f"Тег «{name}» отсутствует в базе")
        ids.add(tag)
    start = datetime.now(UTC) - timedelta(days=body.history_days)
    if previous:
        version = previous["version"] + 1
        await conn.execute("""
            UPDATE calculation SET name=$2, version=$3, planned_until=$4 WHERE calculation_id=$1
        """, key, body.name, version, start)
        await conn.execute("""
            UPDATE calculation_job SET state='cancelled',generation=generation+1
            WHERE calculation_id=$1 AND state IN ('queued','running','waiting')
        """, key)
    else:
        version = 1
        key = await conn.fetchval("""
            INSERT INTO calculation (name,version,planned_until) VALUES ($1,1,$2)
            RETURNING calculation_id
        """, body.name, start)
    await conn.execute("INSERT INTO calculation_version VALUES($1,$2,$3,$4,DEFAULT)",
                       key, version, body.code, json.dumps(options))
    await conn.executemany("INSERT INTO calculation_tag VALUES($1,$2,$3)",
                           [(key, version, tag) for tag in sorted(ids)])
    await conn.executemany("INSERT INTO calculation_dependency VALUES($1,$2,$3)",
                           [(key, version, ref) for ref in dependency_ids])
    if previous:
        await invalidate_dependents(conn, key)
    return {"calculation_id": key, "version": version}


async def windows(conn, opt, start, end):
    """Отдаёт законченные окна с правым краем внутри (start, end]."""
    mode = opt["mode"]
    if mode in ("shift", "day"):
        if mode == "shift":
            rows = await shifts(conn, opt["calendar_id"], start, end + timedelta(microseconds=1))
        else:
            rows = await conn.fetch("""
                SELECT (d::date + c.day_start) AT TIME ZONE c.zone AS starts_at,
                       (d::date + 1 + c.day_start) AT TIME ZONE c.zone AS ends_at
                FROM calendar c CROSS JOIN LATERAL generate_series(
                    ($2::timestamptz AT TIME ZONE c.zone)::date - 1,
                    ($3::timestamptz AT TIME ZONE c.zone)::date, interval '1 day') d
                WHERE c.calendar_id=$1 AND d::date >=
                    (SELECT min(effective) FROM calendar_version WHERE calendar_id=$1)
                ORDER BY starts_at
            """, opt["calendar_id"], start, end)
        return [(r["starts_at"], r["ends_at"]) for r in rows if start < r["ends_at"] <= end]
    step = opt["minutes"] * 60
    edge = (int(start.timestamp() // step) + 1) * step
    return [(datetime.fromtimestamp(b - step, UTC), datetime.fromtimestamp(b, UTC))
            for b in range(edge, int(end.timestamp()) + 1, step)]


async def enqueue(conn, key, version, batch, priority=0, *, force=False):
    if not batch:
        return
    await conn.executemany("""
        INSERT INTO calculation_job (calculation_id, version, starts_at, ends_at, priority)
        VALUES ($1,$2,$3,$4,$5)
        ON CONFLICT (calculation_id, version, starts_at, ends_at) DO UPDATE
            SET state='queued', generation=calculation_job.generation+1, ready_at=now(),
                priority=greatest(calculation_job.priority, EXCLUDED.priority), detail=NULL
        WHERE $6::boolean
    """, [(key, version, a, b, priority, force) for a, b in batch])


async def metrics(conn, key=None):
    return [dict(row) for row in await conn.fetch("""
        SELECT c.calculation_id, c.name, c.enabled, c.version, v.options->>'unit' AS unit
        FROM calculation c JOIN calculation_version v USING (calculation_id,version)
        WHERE ($1::integer IS NULL AND c.enabled OR c.calculation_id=$1) ORDER BY c.name
    """, key)]
