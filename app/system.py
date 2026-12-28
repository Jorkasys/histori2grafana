"""Локальная диагностика приложения и хранилища."""

import asyncio
import json
import logging
import shutil
import urllib.request
from pathlib import Path

from . import __version__


async def monitor(db, workers):
    """Локальный снимок для Grafana. Исключаем конфигурации и текст ошибок подключений."""
    while True:
        try:
            disk = await asyncio.to_thread(shutil.disk_usage, Path.cwd())
            sources = {key: worker.state for key, worker in workers.items()}
            async with db.acquire() as conn:
                await conn.execute("""
                    INSERT INTO dashboard_status(sampled_at,free_bytes,sources) VALUES(now(),$1,$2)
                    ON CONFLICT(singleton) DO UPDATE SET sampled_at=now(),
                        free_bytes=EXCLUDED.free_bytes, sources=EXCLUDED.sources
                """, disk.free, json.dumps(sources))
        except Exception:
            logging.getLogger("app").exception("Не удалось обновить состояние для Grafana")
        await asyncio.sleep(30)


def _grafana(host, port):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://{host}:{port}/api/health", timeout=1.5) as response:
            data = json.loads(response.read(4096))
        return {"available": True, "version": data.get("version"), "db": data.get("database")}
    except (OSError, ValueError):
        return {"available": False}


async def diagnostics(db, sources):
    stats = await db.stats()
    async with db.acquire() as conn:
        postgres = await conn.fetchval("SHOW server_version")
        timescale = await conn.fetchval(
            "SELECT extversion FROM pg_extension WHERE extname = 'timescaledb'")
        migration = await conn.fetchval("SELECT max(version) FROM schema_migration")
        calc_hypertable = bool(timescale and await conn.fetchval("""
            SELECT EXISTS (SELECT FROM timescaledb_information.hypertables
                           WHERE hypertable_schema='public' AND hypertable_name='calculated_value')
        """))
        calc_bytes = await conn.fetchval(
            "SELECT hypertable_size('public.calculated_value')" if calc_hypertable else
            "SELECT pg_total_relation_size('public.calculated_value')")
        queue = await conn.fetch("""
            SELECT state, count(*) AS jobs FROM calculation_job j
            JOIN calculation c USING(calculation_id,version) WHERE c.enabled GROUP BY state
        """)
        recent = await conn.fetchrow("""
            SELECT elapsed_ms, finished_at, state FROM calculation_run ORDER BY run_id DESC LIMIT 1
        """)
        if db.timescale:
            sizes = await conn.fetchrow("""
                SELECT table_bytes, index_bytes, total_bytes
                FROM hypertable_detailed_size('public.tag_value')
            """)
            compressed = await conn.fetchval(
                "SELECT coalesce(sum(after_compression_total_bytes), 0)::bigint "
                "FROM chunk_compression_stats('public.tag_value')")
            stats["history"] = {**dict(sizes), "compressed_bytes": compressed}
    disk = await asyncio.to_thread(shutil.disk_usage, Path.cwd())
    return {
        "version": __version__, "postgres": postgres, "timescaledb": timescale,
        "schema_version": migration, "grafana": await asyncio.to_thread(
            _grafana, db.settings.grafana_host, db.settings.grafana_port),
        "disk_free_bytes": disk.free, "db": stats, "sources": sources,
        "calculations": {"bytes": calc_bytes, "hypertable": calc_hypertable,
                         "queue": {row["state"]: row["jobs"] for row in queue},
                         "last": dict(recent) if recent else None},
    }
