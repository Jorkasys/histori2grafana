"""Фоновый расчёт показателей в отдельном процессе."""

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import calculations, scripts
from . import balance_compute, balance_api, event_worker
from .config import Settings
from .db import Database

log = logging.getLogger("calculations")
LOCK = 81002750


async def refresh_jobs(conn):
    async with conn.transaction():
        # Удаление outbox и возврат заданий в очередь фиксируются вместе.
        await conn.execute("""
            WITH changed AS (
                DELETE FROM changed_interval WHERE tag_id IN
                    (SELECT tag_id FROM changed_interval ORDER BY tag_id LIMIT 100 FOR UPDATE SKIP LOCKED)
                RETURNING *
            )
            UPDATE calculation_job j
            SET state='queued', ready_at=now(), generation=generation+1, detail=NULL
            FROM calculation c
            WHERE j.calculation_id=c.calculation_id AND j.version=c.version AND c.enabled
                AND j.state<>'cancelled'
                AND EXISTS (SELECT FROM calculation_inputs i JOIN changed w USING(tag_id)
                            WHERE i.calculation_id=c.calculation_id
                              AND w.starts_at<=j.ends_at AND w.ends_at>=j.starts_at)
        """)


async def plan(conn, now):
    async with conn.transaction():
        rows = await conn.fetch("""
            SELECT c.*, v.options, CASE WHEN v.options->>'mode' = 'on_data'
                                        THEN marks.frontier ELSE $1::timestamptz END AS frontier
            FROM calculation c
            JOIN calculation_version v USING(calculation_id,version)
            LEFT JOIN LATERAL (
                SELECT CASE WHEN count(*)=0 THEN $1::timestamptz
                            WHEN count(s.synced_until)=count(*) THEN least($1,min(s.synced_until))
                       END AS frontier
                FROM calculation_inputs i LEFT JOIN tag_sync s USING(tag_id)
                WHERE i.calculation_id=c.calculation_id
            ) marks ON v.options->>'mode'='on_data'
            WHERE c.enabled AND v.options->>'mode'<>'manual'
                AND c.planned_until < CASE WHEN v.options->>'mode'='on_data'
                                           THEN marks.frontier ELSE $1 END
            ORDER BY c.planned_until LIMIT 20 FOR UPDATE OF c SKIP LOCKED
        """, now)
        for row in rows:
            key, version = row["calculation_id"], row["version"]
            opt = json.loads(row["options"])
            frontier = row["frontier"]
            start = row["planned_until"]
            if frontier is None or frontier <= start:
                continue
            step = timedelta(minutes=opt["minutes"])
            size = step * calculations.MAX_BATCH if opt["mode"] in ("periodic", "on_data") else timedelta(days=4)
            end = min(start + size, frontier)
            try:
                lookback = step if opt["mode"] in ("periodic", "on_data") else timedelta(days=1)
                recent = await calculations.windows(conn, opt, frontier-lookback, frontier)
                batch = await calculations.windows(conn, opt, start, end)
            except ValueError as exc:
                log.warning("Показатель %s • %s", key, exc)
                continue
            if recent:
                await calculations.enqueue(conn, key, version, recent[-1:], priority=5)
            await calculations.enqueue(conn, key, version, batch)
            await conn.execute("UPDATE calculation SET planned_until=$2 WHERE calculation_id=$1", key, end)


async def claim(conn):
    return await conn.fetchrow("""
        WITH picked AS (
            SELECT j.job_id FROM calculation_job j JOIN calculation c USING(calculation_id,version)
            WHERE c.enabled AND j.state IN ('queued','waiting') AND j.ready_at<=now() AND j.ends_at<=now()
            ORDER BY j.priority DESC, j.ends_at DESC, j.job_id
            LIMIT 1 FOR UPDATE OF j SKIP LOCKED
        )
        UPDATE calculation_job j SET state='running', detail=NULL FROM picked
        WHERE j.job_id=picked.job_id RETURNING j.*
    """)


async def evaluate(db, conn, job):
    key, version = job["calculation_id"], job["version"]
    start, end = job["starts_at"], job["ends_at"]
    definition = await conn.fetchrow("""
        SELECT * FROM calculation_version WHERE calculation_id=$1 AND version=$2
    """, key, version)
    opt = json.loads(definition["options"])
    if opt.get("kind") == "balance":
        available = await conn.fetchval("""
            SELECT bool_and(coalesce(s.synced_until >= $3,false)) FROM calculation_tag t
            LEFT JOIN tag_sync s USING(tag_id) WHERE t.calculation_id=$1 AND t.version=$2
        """, key, version, end)
        if not available:
            return "waiting", "Архив ещё не скопирован до конца смены", None
        body, material = await balance_api.load_definition(conn, key, version)
        data = await balance_compute.evaluate(db, body, material, start, end)
        return "done", None, (data["residual"], data["quality"], data["coverage"],
                              data["available_until"], data["warnings"], data)
    refs = await conn.fetch("""
        SELECT c.calculation_id, c.enabled, c.version, j.state, v.value, v.quality,
               v.coverage, v.available_until, stored.warnings
        FROM calculation_dependency d JOIN calculation c ON c.calculation_id=d.dependency_id
        LEFT JOIN calculation_job j ON j.calculation_id=c.calculation_id AND j.version=c.version
                                    AND j.starts_at=$3 AND j.ends_at=$4
        LEFT JOIN h2g_calculated_values v ON v.calculation_id=c.calculation_id AND v.version=c.version
                                        AND v.starts_at=$3 AND v.ends_at=$4
        LEFT JOIN calculated_value stored ON stored.calculation_id=v.calculation_id AND stored.version=v.version
                                          AND stored.starts_at=v.starts_at AND stored.ends_at=v.ends_at
        WHERE d.calculation_id=$1 AND d.version=$2 ORDER BY c.calculation_id
    """, key, version, start, end)
    inputs = {}
    for ref in refs:
        parent = ref["calculation_id"]
        if not ref["enabled"]:
            return "waiting", f"Показатель {parent} выключен", None
        if ref["state"] is None:
            await calculations.enqueue(conn, parent, ref["version"], [(start, end)], job["priority"] + 1)
        if ref["quality"] is None:
            return "waiting", f"Ожидание результата показателя {parent}", None
        inputs[parent] = ref["value"]
    tags = await conn.fetch("""
        SELECT t.name FROM calculation_inputs i JOIN tag t USING(tag_id)
        WHERE i.calculation_id=$1 ORDER BY t.tag_id LIMIT 41
    """, key)
    if len(tags) > 40:
        return "error", "Показатель зависит от более чем 40 исходных тегов", None
    result = await scripts.run(db, definition["code"], start, end, points=10,
                               checks=[t["name"] for t in tags], inputs=inputs)
    if result["waiting"]:
        return "waiting", "Архив ещё не скопирован до конца периода", None
    outputs = [m for m in result["metrics"] if m["name"] == opt["output"]]
    if len(outputs) != 1:
        return "error", f"Нужен один числовой результат «{opt['output']}»", None
    value = outputs[0]["value"]
    coverage = min([result["coverage"], *(ref["coverage"] for ref in refs)])
    parent_warnings = [line for ref in refs if ref["quality"] != "GOOD" for line in ref["warnings"]]
    warnings = list(dict.fromkeys([*parent_warnings, *result["text"]]))[:19]
    boundaries = [ref["available_until"].timestamp() for ref in refs if ref["available_until"] is not None]
    if result["available_until"] is not None:
        boundaries.append(result["available_until"])
    incomplete_input = any(ref["value"] is None or ref["quality"] not in ("GOOD", "PARTIAL") for ref in refs)
    partial_input = any(ref["quality"] == "PARTIAL" for ref in refs)
    status = "GOOD"
    if coverage < opt["min_coverage"] or result["bad_events"] or incomplete_input:
        value = None
        status = "INCOMPLETE"
        warnings.append("Недостаточное покрытие, плохое событие или пропуск в зависимости")
    elif value is None:
        status = "MISSING"
    elif coverage < 1 or partial_input:
        status = "PARTIAL"
        if partial_input:
            warnings.append("Использован частичный результат зависимого показателя")
    record = (value, status, coverage, min(boundaries, default=None), list(dict.fromkeys(warnings)))
    return "done", warnings[-1] if warnings else None, record


async def finish(conn, job, state, detail, record, elapsed):
    async with conn.transaction():
        accepted = await conn.fetchval("""
            UPDATE calculation_job SET state=$3, detail=$4,
                ready_at=now()+CASE WHEN $3='waiting' THEN interval '15 seconds' ELSE interval '0' END
            WHERE job_id=$1 AND generation=$2 AND state='running' RETURNING job_id
        """, job["job_id"], job["generation"], state, detail)
        if accepted is None:
            return
        if record:
            value, quality, coverage, available, warnings, *balance = record
            await conn.execute("""
                INSERT INTO calculated_value (calculation_id,version,starts_at,ends_at,
                    value,quality,coverage,available_until,warnings)
                VALUES($1,$2,$3,$4,$5,$6,$7,to_timestamp($8::double precision),$9)
                ON CONFLICT (calculation_id,version,starts_at,ends_at) DO UPDATE SET
                    value=EXCLUDED.value, quality=EXCLUDED.quality, coverage=EXCLUDED.coverage,
                    available_until=EXCLUDED.available_until, warnings=EXCLUDED.warnings, calculated_at=now()
            """, job["calculation_id"], job["version"], job["starts_at"], job["ends_at"],
                value, quality, coverage, available, warnings)
            if balance:
                await conn.execute("""
                    INSERT INTO balance_result VALUES($1,$2,$3,$4,$5)
                    ON CONFLICT (calculation_id,version,starts_at,ends_at) DO UPDATE SET details=EXCLUDED.details
                """, job["calculation_id"], job["version"], job["starts_at"], job["ends_at"],
                    json.dumps(balance[0], allow_nan=False))
        # Повторные проверки ожидающих окон видны в очереди и не раздувают журнал.
        if state != "waiting":
            await conn.execute("""
                INSERT INTO calculation_run(job_id,state,detail,elapsed_ms) VALUES ($1,$2,$3,$4)
            """, job["job_id"], state, detail, elapsed)


async def process(db, conn, job):
    began = time.monotonic()
    try:
        async with asyncio.timeout(45):
            state, detail, record = await evaluate(db, conn, job)
    except (scripts.ScriptError, ValueError, TimeoutError) as exc:
        state, detail, record = "error", str(exc) or "Превышено время вычисления", None
    await finish(conn, job, state, detail, record, round((time.monotonic()-began)*1000))


async def loop(db):
    while True:
        try:
            async with db.acquire() as conn:
                if await conn.fetchval("SELECT pg_try_advisory_lock($1::bigint)", LOCK):
                    events_task = asyncio.create_task(event_worker.loop(db))
                    try:
                        await conn.execute("""
                            UPDATE calculation_job SET state='queued',generation=generation+1
                            WHERE state='running'
                        """)
                        next_plan = 0.0
                        while True:
                            await refresh_jobs(conn)
                            if time.monotonic() >= next_plan:
                                await plan(conn, datetime.now(timezone.utc))
                                next_plan = time.monotonic() + 5
                            job = await claim(conn)
                            if job is None:
                                await asyncio.sleep(2)
                            else:
                                try:
                                    await process(db, conn, job)
                                except Exception:
                                    log.exception("Ошибка фонового задания %s", job["job_id"])
                                    await finish(conn, job, "error", "Сбой вычислителя. См. журнал.", None, 0)
                    finally:
                        events_task.cancel()
                        await asyncio.gather(events_task,return_exceptions=True)
                        await conn.execute("SELECT pg_advisory_unlock($1::bigint)", LOCK)
        except Exception:
            log.exception("Фоновый процесс повторит подключение к очереди")
        await asyncio.sleep(5)


async def main():
    db = Database(Settings.from_env())
    # Запускается после компонента приложения либо ждёт законченную миграцию.
    await db.connect(migrate=False)
    try:
        await loop(db)
    finally:
        await db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if folder := os.environ.get("H2G_LOG_DIR"):
        path = Path(folder)
        path.mkdir(parents=True, exist_ok=True)
        logging.getLogger().addHandler(RotatingFileHandler(path / "calculations.log",
                                            maxBytes=5 * 1024**2, backupCount=3, encoding="utf-8"))
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
