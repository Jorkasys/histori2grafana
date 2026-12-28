"""Интерфейс настройки и контроля фоновых расчётов."""

import json
from datetime import datetime, timedelta, timezone

import asyncpg
from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime, BaseModel

from . import calculations, scripts


class Window(BaseModel):
    start: AwareDatetime
    end: AwareDatetime


def router(db):
    api = APIRouter(prefix="/api/v2/calculations")

    @api.get("")
    async def list_calculations():
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT c.calculation_id, c.name, c.enabled, c.version, v.options, v.code,
                       j.state, j.detail, j.ends_at, x.value, x.quality, x.coverage
                FROM calculation c JOIN calculation_version v USING(calculation_id,version)
                LEFT JOIN LATERAL (
                    SELECT state,detail,starts_at,ends_at FROM calculation_job q
                    WHERE q.calculation_id=c.calculation_id AND q.version=c.version
                    ORDER BY ends_at DESC LIMIT 1
                ) j ON true
                LEFT JOIN h2g_calculated_values x ON x.calculation_id=c.calculation_id
                    AND x.version=c.version AND x.starts_at=j.starts_at AND x.ends_at=j.ends_at
                WHERE v.options->>'kind' IS DISTINCT FROM 'balance' ORDER BY c.name
            """)
        return {"items": [{**r, "options": json.loads(r["options"])} for r in rows]}

    @api.get("/{key}/versions")
    async def versions(key: int):
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT version, code, options, created_at FROM calculation_version
                WHERE calculation_id=$1 ORDER BY version DESC
            """, key)
        return {"items": [{**r, "options": json.loads(r["options"])} for r in rows]}

    @api.post("", status_code=201)
    @api.put("/{key}")
    async def save(body: calculations.Definition, key: int | None = None):
        try:
            async with db.acquire() as conn, conn.transaction():
                return await calculations.save(conn, body, key)
        except (ValueError, scripts.ScriptError) as exc:
            raise HTTPException(400, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except asyncpg.UniqueViolationError as exc:
            raise HTTPException(409, "Название показателя уже используется") from exc

    @api.put("/{key}/enabled")
    async def enabled(key: int, value: bool):
        async with db.acquire() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", calculations.GRAPH_LOCK)
            found = await conn.fetchval("""
                UPDATE calculation SET enabled=$2 WHERE calculation_id=$1 RETURNING calculation_id
            """, key, value)
            if found is None:
                raise HTTPException(404, "Показатель не найден")
            await calculations.invalidate_dependents(conn, key)
            if not value:
                await conn.execute("""
                    UPDATE calculation_job SET generation=generation+1, state='queued'
                    WHERE calculation_id=$1 AND state='running'
                """, key)
        return {"enabled": value}

    @api.post("/{key}/jobs", status_code=202)
    async def enqueue(key: int, body: Window):
        if not timedelta(0) < body.end-body.start <= timedelta(days=400):
            raise HTTPException(400, "Задайте период до 400 суток")
        if body.end > datetime.now(timezone.utc):
            raise HTTPException(400, "Для ручного пересчёта укажите прошедший период")
        async with db.acquire() as conn, conn.transaction():
            item = await conn.fetchrow("""
                SELECT c.*, v.options FROM calculation c
                JOIN calculation_version v USING(calculation_id,version)
                WHERE c.calculation_id=$1 FOR UPDATE OF c
            """, key)
            if item is None or not item["enabled"]:
                raise HTTPException(404, "Активный показатель не найден")
            opt = json.loads(item["options"])
            try:
                batch = [(body.start, body.end)] if opt["mode"] == "manual" else [
                    (a, b) for a, b in await calculations.windows(conn, opt, body.start, body.end)
                    if a >= body.start
                ]
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            if len(batch) > 5000 or not batch:
                raise HTTPException(400, "Выберите диапазон от одного полного окна до 5000 окон")
            await calculations.enqueue(conn, key, item["version"], batch, priority=10, force=True)
            await calculations.invalidate_dependents(conn, key, batch[0][0], batch[-1][1])
        return {"windows": len(batch)}

    @api.get("/{key}/jobs")
    async def jobs(key: int):
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT j.job_id,j.version,j.starts_at,j.ends_at,j.state,j.detail,
                       CASE WHEN j.version<>c.version THEN 'historical'
                            WHEN x.calculation_id IS NOT NULL THEN 'current'
                            WHEN saved.calculation_id IS NOT NULL THEN 'stale' END AS freshness,
                       visible.value,visible.quality,visible.coverage,visible.available_until,
                       visible.calculated_at,visible.warnings
                FROM calculation_job j
                LEFT JOIN calculated_value saved USING(calculation_id,version,starts_at,ends_at)
                LEFT JOIN h2g_calculated_values x USING(calculation_id,version,starts_at,ends_at)
                JOIN calculation c USING(calculation_id)
                LEFT JOIN LATERAL (
                    SELECT saved.* WHERE x.calculation_id IS NOT NULL OR (j.version<>c.version AND j.state='done')
                ) visible ON true
                WHERE j.calculation_id=$1 ORDER BY j.job_id DESC LIMIT 100
            """, key)
        return {"items": [dict(row) for row in rows]}

    @api.post("/{key}/jobs/{job_id}/cancel")
    async def cancel(key: int, job_id: int):
        async with db.acquire() as conn, conn.transaction():
            row = await conn.fetchrow("""
                UPDATE calculation_job SET state='cancelled',generation=generation+1
                WHERE job_id=$1 AND calculation_id=$2 AND state IN ('queued','waiting','running')
                RETURNING starts_at,ends_at
            """, job_id, key)
            if row is None:
                raise HTTPException(409, "Задание уже завершено или отсутствует")
            await calculations.invalidate_dependents(conn, key, row["starts_at"], row["ends_at"])
        return {"state": "cancelled"}

    return api
