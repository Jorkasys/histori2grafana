"""Контроль измерений на синтетических временных рядах."""

from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
from conftest import admin_client

from app.db import Database
from app.historian import Tag
from app.main import create_app
from app.migrations import MIGRATIONS, apply_migrations
from app.quality import TagProfile, assess, common_seconds


def test_common_coverage_never_counts_disjoint_observations():
    profile = TagProfile(kind="flow", archive="on_change")
    a = assess(profile, 0, 3600, -1, 3600, [(0, 100, None, 0), (1800, None, None, 1)])
    b = assess(profile, 0, 3600, -1, 3600, [(1800, 100, None, 0)])
    assert a["coverage"] == b["coverage"] == 0.5
    assert common_seconds([a["intervals"], b["intervals"]]) == 0


def test_periodic_zero_staleness_and_quality():
    profile = TagProfile(archive="periodic", max_age_s=20, minimum=0, maximum=50, scale=10)
    result = assess(profile, 0, 100, -8, 95, [
        (-5, 0, None, 0), (30, 7, None, 0), (50, None, None, 1), (70, 2, None, 0),
    ])
    assert result["spans"][0] == (0, 15, "GOOD", 0)
    assert result["intervals"] == [
        (0, 15, "GOOD"), (15, 30, "STALE"), (30, 50, "OUT_OF_RANGE"),
        (50, 70, "BAD"), (70, 90, "GOOD"), (90, 95, "STALE"), (95, 100, "UNSYNCED"),
    ]


@pytest.mark.parametrize("age", [0.1, 1.1, 10.1])
def test_fractional_expiry_uses_the_same_unix_boundary(age):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
    result = assess(TagProfile(archive="periodic", max_age_s=age), start, start + 60,
                    start - 1, start + 60, [(start, 60, None, 0)])
    assert result["spans"] == [(start, start + age, "GOOD", 60),
                              (start + age, start + 60, "STALE", None)]
    assert result["coverage"] == pytest.approx(age / 60, abs=1e-8)


def test_events_keep_equal_records_and_exclude_end():
    profile = TagProfile(kind="event", archive="event")
    result = assess(profile, 0, 10, -1, 10, [(0, 2, None, 0), (5, 2, None, 0),
                                              (5, 2, None, 0), (10, 2, None, 0)])
    assert result["coverage_type"] == "archive"
    assert result["coverage"] == 1
    assert result["samples"] == [(0, "GOOD", 2), (5, "GOOD", 2), (5, "GOOD", 2)]


@pytest.mark.asyncio
async def test_migrations_adopt_existing_archive_and_check_checksum(test_settings):
    s = test_settings
    conn = await asyncpg.connect(host=s.db_host, port=s.db_port, database=s.db_name,
                                 user=s.db_user, password=s.db_password)
    try:
        await conn.execute(MIGRATIONS[0][2].read_text(encoding="utf-8"))
        await conn.execute("INSERT INTO tag (name) VALUES ('Test_A')")
        await conn.execute("INSERT INTO tag_value (ts, tag_id, value) VALUES (now(), 1, 0)")
        await apply_migrations(conn)
        await apply_migrations(conn)
        assert await conn.fetchval("SELECT count(*) FROM schema_migration") == len(MIGRATIONS)
        assert await conn.fetchval("SELECT value FROM tag_value") == 0
        await conn.execute("UPDATE schema_migration SET checksum = 'changed' WHERE version = 1")
        with pytest.raises(RuntimeError, match="001"):
            await apply_migrations(conn)
    finally:
        await conn.close()
    db = Database(test_settings)
    with pytest.raises(RuntimeError, match="001"):
        await db.connect()
    assert db.pool is None


def test_profile_script_and_diagnostics_api(test_settings):
    app = create_app(test_settings)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = start + timedelta(minutes=1)

    async def seed():
        db = app.state.db
        a = (await db.upsert_tags([Tag("A")], "main"))["A"]
        b = (await db.upsert_tags([Tag("A")], "source-b"))["A"]
        start_read = start - timedelta(seconds=1)
        middle = start + timedelta(seconds=30)
        await db.write_window([a], start_read, end, [(start, a, 0, None, 0),
                                                   (middle, a, None, None, 1)])
        await db.write_window([b], start_read, end, [(middle, b, 0, None, 0)])
        return a, b

    with admin_client(app) as client:
        a, b = client.portal.call(seed)
        for tag_id in (a, b):
            response = client.put(f"/api/v2/tag-profiles/{tag_id}", json={"archive": "on_change", "unit": "kg/h"})
            assert response.status_code == 200, response.text
        interval = {"from": start.isoformat(), "to": end.isoformat()}
        response = client.get(f"/api/v2/quality/{a}", params=interval)
        assert response.json()["coverage"] == 0.5
        response = client.post("/api/scripts/run", json={**interval, "code":
            'a = profiled("A")\nb = profiled("source-b::A")\nstat(coverage(a), "A")\n'
            'stat(common_coverage(a, b), "common")\nstat(gap_duration(a, "s"), "gap")\n'
            'stat(data_age(b, "s"), "age")\nshow(quality(a), "quality")'})
        assert response.status_code == 200, response.text
        assert [m["value"] for m in response.json()["metrics"]] == [50, 0, 30, 30]
        system = client.get("/api/v2/system")
        assert system.status_code == 200, system.text
        assert system.json()["schema_version"] == MIGRATIONS[-1][0]
