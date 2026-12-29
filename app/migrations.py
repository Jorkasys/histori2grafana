"""Последовательные миграции PostgreSQL."""

import hashlib
import logging
from pathlib import Path

log = logging.getLogger("db")
ROOT = Path(__file__).parent
MIGRATIONS = (
    (1, "initial", ROOT / "schema.sql"),
    (2, "data_quality", ROOT / "sql" / "002_data_quality.sql"),
    (3, "shift_calendar", ROOT / "sql" / "003_shift_calendar.sql"),
    (4, "calculated_tags", ROOT / "sql" / "004_calculated_tags.sql"),
    (5, "material_balance", ROOT / "sql" / "005_material_balance.sql"),
    (6, "recheck_calculated_results", ROOT / "sql" / "006_recheck_calculated_results.sql"),
    (7, "dashboard_views", ROOT / "sql" / "007_dashboard_views.sql"),
    (8, "events", ROOT / "sql" / "008_events.sql"),
    (9, "diagrams", ROOT / "sql" / "009_diagrams.sql"),
    (10, "access", ROOT / "sql" / "010_access.sql"),
    (11, "diagram_drafts", ROOT / "sql" / "011_diagram_drafts.sql"),
    (12, "asset_links", ROOT / "sql" / "012_asset_links.sql"),
)


async def apply_migrations(conn) -> None:
    """DDL и запись о миграции фиксируются в одной транзакции."""
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(81002746)")
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_migration (
                version integer PRIMARY KEY,
                name text NOT NULL,
                checksum text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
        """)
        installed = await conn.fetch("SELECT version, name, checksum FROM schema_migration "
                                     "ORDER BY version")
        if [r["version"] for r in installed] != [m[0] for m in MIGRATIONS[:len(installed)]]:
            raise RuntimeError("Версия схемы БД несовместима с приложением или нарушен порядок миграций")
        for index, (version, name, path) in enumerate(MIGRATIONS):
            # Контрольная сумма одинакова в Windows-комплекте и в Linux.
            sql = path.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
            if index < len(installed):
                row = installed[index]
                if (row["name"], row["checksum"]) != (name, checksum):
                    raise RuntimeError(f"Миграция {version:03d} {name} изменена после применения")
                continue
            log.info("Миграция БД %03d %s", version, name)
            try:
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_migration (version, name, checksum) VALUES ($1, $2, $3)",
                    version, name, checksum,
                )
            except Exception as exc:
                raise RuntimeError(f"Ошибка миграции {version:03d} {name}: {exc}") from exc
