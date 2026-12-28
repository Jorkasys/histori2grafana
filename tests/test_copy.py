"""Копирование «эмулятор историка → база» и API приложения (нужен PostgreSQL)."""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
from conftest import admin_client

import emulator
from app.db import Database
from app.historian import SQLITE, Historian, HistorianError, Point, Tag
from app.main import create_app
from app.sync import Copier

T0 = datetime(2026, 10, 12, 7, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def factory(path):
    return lambda config: Historian(config, dialect=SQLITE, connect=emulator.connector(path))


async def counts(db: Database) -> dict[str, tuple[int, int]]:
    """{тег: (строк в tag_value, row_count в tag_sync)}"""
    async with db.acquire() as conn:
        rows = await conn.fetch(
            "SELECT t.name, (SELECT count(*) FROM tag_value v WHERE v.tag_id = t.tag_id) AS n, "
            "s.row_count FROM tag t LEFT JOIN tag_sync s USING (tag_id)")
    return {r["name"]: (r["n"], r["row_count"]) for r in rows}


async def test_postgres_overlap_keeps_unchanged_rows_and_applies_corrections(test_settings):
    db = Database(test_settings)
    await db.connect(wait_s=5)
    try:
        if db.timescale:
            pytest.skip("проверка физического хранения обычного PostgreSQL")
        tag = (await db.upsert_tags([Tag("Signal_A")]))["Signal_A"]
        start, end = T0, T0 + timedelta(minutes=1)
        a, b, c, d = (start + timedelta(seconds=i) for i in range(1, 5))
        rows = [(a, tag, 50.0, None, 0), (a, tag, 50.0, None, 0),
                (b, tag, 51.0, None, 0), (c, tag, 25.0, None, 0)]

        async def stored():
            async with db.acquire() as conn:
                return [tuple(r) for r in await conn.fetch(
                    "SELECT ts, value, quality, ctid::text FROM tag_value ORDER BY ts, ctid")]

        await db.write_window([tag], start, end, rows)
        original = await stored()
        for _ in range(3):
            await db.write_window([tag], start, end, rows)
        assert await stored() == original
        corrected = [*rows[:2], (b, tag, None, None, 1), (d, tag, 50.5, None, 0)]
        await db.write_window([tag], start, end, corrected)
        received = await stored()
        assert received[:2] == original[:2]
        assert [r[:3] for r in received[2:]] == [(b, None, 1), (d, 50.5, 0)]
        assert (await counts(db))["Signal_A"] == (4, 4)
    finally:
        await db.close()


async def test_correct_archive_with_duplicate_timestamps(test_settings, monkeypatch):
    """Поправка сжатого архива атомарна и сохраняет все события с одной меткой."""
    db = Database(test_settings)
    await db.connect(wait_s=5)
    try:
        tags = await db.upsert_tags([Tag("A"), Tag("B")])
        a, b = tags["A"], tags["B"]
        second = T0 + timedelta(seconds=1)
        end = T0 + timedelta(seconds=2)
        old = [(second,a,1,None,0), (second,a,1,None,0), (end,a,3,None,0)]
        other = (second,b,7,None,0)
        await db.write_window([a,b], T0, end, [*old,other])
        if db.timescale:
            async with db.acquire() as conn:
                await conn.execute("SELECT compress_chunk(ch,if_not_compressed=>true) FROM show_chunks('tag_value') ch")

        async def values():
            async with db.acquire() as conn:
                return [tuple(r) for r in await conn.fetch("""
                    SELECT ts,tag_id,value,value_text,quality FROM tag_value ORDER BY tag_id,ts,value
                """)]

        corrected = [(second,a,1,None,0), (second,a,2,None,0)]
        async def abort(*args):
            raise RuntimeError("abort")

        with monkeypatch.context() as context:
            context.setattr("app.changes.record",abort)
            with pytest.raises(RuntimeError, match="abort"):
                await db.write_window([a], T0, end, corrected)
        assert await values() == [*old,other]
        assert await counts(db) == {"A":(3,3),"B":(1,1)}
        for batch in (corrected, corrected, [*corrected,corrected[1]], [], old):
            await db.write_window([a], T0, end, batch)
            assert await values() == [*batch,other]
            assert await counts(db) == {"A":(len(batch),len(batch)),"B":(1,1)}
    finally:
        await db.close()


def test_historian_sources_copy_simultaneously_and_keep_tag_ids_separate(test_settings):
    import asyncio

    seen = set()

    class HistorianSource:
        def __init__(self, config):
            self.name = config["server"]

        async def open(self):
            if self.name == "unreachable":
                raise HistorianError("Историк недоступен")

        async def close(self):
            pass

        async def list_tags(self):
            return [Tag("Signal_A", unit="ед.")]

        async def read(self, tags, start, end):
            seen.add(self.name)
            # Первый историк не закончит чтение, пока второй не начнёт своё.
            while seen != {"source-a", "source-b"}:
                await asyncio.sleep(0.01)
            return [Point("Signal_A", end, 50 if self.name == "source-a" else 51, None, 0)]

    with admin_client(create_app(test_settings, historian_factory=HistorianSource)) as client:
        assert client.get('/api/sources').json()['items'][0]['id'] == 'main'
        for source in ('source_b', 'offline'):
            assert client.post('/api/sources', json={'id': source}).status_code == 201
        assert client.post('/api/sources', json={'id': 'source_b'}).status_code == 409
        for source, address in [('main', 'source-a'), ('source_b', 'source-b'), ('offline', 'unreachable')]:
            assert client.post(f'/api/copy/start?source={source}', json={
                'server': address, 'include': 'Signal_*', 'history_hours': 1, 'password': 'test',
            }).status_code == 200
        for _ in range(120):
            status = client.get('/api/status?source=source_b').json()
            states = {s['id']: s['state'] for s in status['sources']}
            if status['db']['rows'] == 2 and states == {'main': 'live', 'source_b': 'live', 'offline': 'error'}:
                break
            time.sleep(0.05)
        else:
            pytest.fail(str(status))
        tags = {t['name']: t for t in client.get('/api/tags').json()['items']}
        assert {name: t['value'] for name, t in tags.items()} == {'Signal_A': 50, 'source_b::Signal_A': 51}
        assert tags['Signal_A']['tag_id'] != tags['source_b::Signal_A']['tag_id']
        assert client.get('/api/tags?source=source_b').json()['total'] == 1
        assert client.get('/api/settings?source=source_b').json()['password_set'] is True
        assert 'password' not in client.get('/api/settings?source=source_b').json()
        found = client.get('/graphite/metrics/find', params={'query': 'Источники.source_b.*'}).json()
        assert found[0]['id'] == 'Источники.source_b.Signal_A'
        end = datetime.now(timezone.utc)
        result = client.post('/api/scripts/run', json={
            'from': (end - timedelta(hours=1)).isoformat(), 'to': end.isoformat(),
            'code': 'stat(last(tag("source_b::Signal_A")) - last(tag("Signal_A")))',
        }).json()
        assert result['metrics'][0]['value'] == 1
        assert client.post('/api/copy/stop?source=source_b').status_code == 200
        assert client.post('/api/copy/reset?source=source_b').status_code == 200
        source_details = client.get('/api/status').json()['db']['source_details']
        assert {source: values['rows'] for source, values in source_details.items()} == {'main': 1, 'source_b': 0}

    with admin_client(create_app(test_settings, historian_factory=HistorianSource)) as client:
        assert client.get('/api/status?source=main').json()['copy']['running'] is True
        assert client.get('/api/status?source=source_b').json()['copy']['running'] is False


async def test_backfill_then_new_values_without_duplicates(tmp_path, test_settings):
    path = tmp_path / "runtime.sqlite"
    emulator.create(path, T0 - timedelta(hours=3), T0, step_s=10)
    db = Database(test_settings)
    await db.connect(wait_s=5)
    try:
        clock = Clock(T0 + timedelta(seconds=3))
        copier = Copier(db, historian_factory=factory(path), clock=clock)
        copier.config = {"server": str(path), "user": "reader", "include": "GroupA_*",
                         "history_hours": 1,
                         "lag_s": 3, "overlap_s": 30, "poll_s": 5}
        await copier.cycle()
        assert copier.tags == 5 and copier.state == "live" and copier.progress == 1.0
        c = await counts(db)
        assert "SysTimeSec" not in c
        assert c["GroupA_A"] == (360, 360)              # час каждые 10 с: (start, end]

        # Историк дописал минуту — следующий проход забирает только её
        writer = sqlite3.connect(path)
        emulator.add_history(writer, T0 + timedelta(seconds=10), T0 + timedelta(seconds=60))
        writer.commit()
        writer.close()
        clock.now = T0 + timedelta(seconds=63)
        before = copier.rows_copied
        await copier.cycle()
        c = await counts(db)
        assert c["GroupA_A"] == (366, 366)              # без дублей, счётчик верный
        assert copier.rows_copied - before >= 6

        # Маски сузились: лишние теги перестают копироваться, их данные остаются
        copier.config["include"] = "GroupA_A"
        await copier._drop_historian()
        copier._ids = {}
        await copier.cycle()
        _, items = await db.list_tags(include_inactive=True)
        active = {t["name"] for t in items if t["active"]}
        assert active == {"GroupA_A"} and len(items) == 5

        _, items = await db.list_tags(ids=[next(t["tag_id"] for t in items
                                                if t["name"] == "GroupA_A")])
        temp = items[0]
        assert temp["unit"] == "°C" and temp["rows"] == 366 and temp["quality"] == 0
        series = await db.series(items, T0 - timedelta(minutes=30), T0 + timedelta(seconds=60),
                                 points=60)
        points = series[temp["tag_id"]]["points"]
        assert points[0][0] == (T0 - timedelta(minutes=30)).timestamp()   # значение до окна
        assert 55 <= len(points) <= 63

        await db.reset_data()
        assert all(n == 0 for n, _ in (await counts(db)).values())
    finally:
        await db.close()


async def test_reader_role_can_read_values_but_not_settings(test_settings):
    db = Database(test_settings)
    await db.connect(wait_s=5)
    await db.save_setting("historian", {"password": "secret"})
    await db.close()
    conn = await asyncpg.connect(host=test_settings.db_host, port=test_settings.db_port,
                                 database=test_settings.db_name,
                                 user=test_settings.reader_user,
                                 password=test_settings.reader_password)
    try:
        await conn.fetch("SELECT * FROM tag_latest")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.fetch("SELECT * FROM app_setting")
        with pytest.raises(asyncpg.ReadOnlySQLTransactionError):
            await conn.execute("DELETE FROM tag_value")
        async with conn.transaction():
            await conn.execute("SET TRANSACTION READ WRITE")
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("DELETE FROM tag_value")
    finally:
        await conn.close()


@pytest.mark.parametrize("start_explicitly", [False, True])
def test_increasing_history_reloads_only_the_selected_source(test_settings, start_explicitly):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    older = now - timedelta(hours=2)
    archived = now - timedelta(days=10)

    class HistorianSource:
        def __init__(self, _config):
            pass

        async def open(self):
            pass

        async def close(self):
            pass

        async def list_tags(self):
            return [Tag("Signal_A")]

        async def read(self, tags, start, end):
            return [Point("Signal_A", older, 50.5, None, 0)] if start < older <= end else []

    app = create_app(test_settings, historian_factory=HistorianSource)
    db = app.state.db

    async def seed_history():
        ids = [(await db.upsert_tags([Tag("Signal_A")], source))["Signal_A"]
               for source in ("main", "source_b")]
        await db.write_window(ids, archived - timedelta(minutes=1), archived,
                              [(archived, tag_id, 49.5, None, 0) for tag_id in ids])
        if db.timescale:
            async with db.acquire() as conn:
                await conn.fetch("SELECT compress_chunk(c, if_not_compressed => TRUE) "
                                 "FROM show_chunks('tag_value', older_than => INTERVAL '7 days') AS c")
        return ids

    async def values():
        async with db.acquire() as conn:
            return [(r['tag_id'], r['ts'], r['value']) for r in await conn.fetch(
                "SELECT tag_id, ts, value FROM tag_value ORDER BY tag_id, ts")]

    with admin_client(app) as client:
        client.post('/api/sources', json={'id': 'source_b'}).raise_for_status()
        assert client.put('/api/settings?source=source_b', json={
            'server': 'source-b', 'history_hours': 48,
        }).raise_for_status().json()['enabled'] is False
        client.put('/api/settings', json={'server': 'source-a', 'history_hours': 1}).raise_for_status()
        first_id, second_id = client.portal.call(seed_history)
        initial = [(first_id, archived, 49.5), (second_id, archived, 49.5)]

        # Та же или меньшая глубина сохраняет архив и паузу в копировании.
        for hours in (1, 0.5):
            assert client.put('/api/settings', json={'history_hours': hours}).json()['enabled'] is False
            assert client.portal.call(values) == initial
        assert client.put('/api/settings', json={'history_hours': 3, 'server': ''}).status_code == 400
        assert client.portal.call(values) == initial

        if start_explicitly:
            assert client.post('/api/copy/start').raise_for_status().json()['running'] is True
            response = client.post('/api/copy/start', json={'history_hours': 3})
        else:
            response = client.put('/api/settings', json={'history_hours': 3})
        response.raise_for_status()
        assert client.get('/api/settings').json()['enabled'] is True
        for _ in range(120):
            status = client.get('/api/status').json()
            if status['copy']['state'] == 'live' and status['copy']['cycles']:
                break
            time.sleep(0.05)
        else:
            pytest.fail(str(status))
        assert client.portal.call(values) == [(first_id, older, 50.5), (second_id, archived, 49.5)]
        assert client.portal.call(counts, db) == {'Signal_A': (1, 1), 'source_b::Signal_A': (1, 1)}


def test_api_flow(tmp_path, test_settings):
    now = datetime.now(timezone.utc)
    path = tmp_path / "runtime.sqlite"
    emulator.create(path, now - timedelta(hours=2), now, step_s=30)
    app = create_app(test_settings, historian_factory=factory(path),
                     check_options={"dialect": SQLITE, "connect": emulator.connector(path)})
    with admin_client(app) as client:
        config = client.get("/api/settings").json()
        assert config["server"] == "" and config["poll_s"] == 5 and config["password_set"] is False
        assert client.get("/healthz").json() == {"ok": True}

        bad = client.put("/api/settings", json={"poll_s": "abc"})
        assert bad.status_code == 400 and "Как часто" in bad.json()["detail"]

        body = {"server": str(path), "include": "GroupA_*", "history_hours": 1,
                "auth": "sql", "user": "reader", "password": "secret", "poll_s": 1}
        saved = client.put("/api/settings", json=body).json()
        assert saved["password_set"] is True and "password" not in saved

        report = client.post("/api/test", json={"include": "GroupA_*"}).json()
        assert report["ok"] is True and len(report["steps"]) == 3

        # Пустой пароль при сохранении — «не менять»
        client.put("/api/settings", json={**body, "password": ""})
        assert client.get("/api/settings").json()["password_set"] is True

        status = client.post("/api/copy/start", json={}).json()
        assert status["running"] is True
        for _ in range(100):
            state = client.get("/api/status").json()
            if state["copy"]["state"] == "live" and state["db"]["rows"] and state["copy"]["cycles"]:
                break
            time.sleep(0.1)
        assert state["copy"]["state"] == "live", state["copy"]
        assert state["db"]["tags_active"] == 5 and state["db"]["rows"] > 100
        first = state["copy"]["cycles"][0]                # лента опросов на странице
        assert first["rows"] > 100 and first["s"] >= 0 and "error" not in first

        tags = client.get("/api/tags", params={"q": "значение А"}).json()
        assert tags["total"] == 1 and tags["items"][0]["name"] == "GroupA_A"
        # Регистр русских букв не важен и в базе без локали (комплект без интернета)
        assert client.get("/api/tags", params={"q": "объект 1 — ЗНАЧЕНИЕ Б"}).json()["total"] == 1
        assert client.get("/api/tags", params={"q": "groupa_d"}).json()["total"] == 1
        temp_id = tags["items"][0]["tag_id"]
        category = client.get("/api/tags", params={"q": "GroupA_E"}).json()["items"][0]

        series = client.get("/api/series", params={
            "ids": f"{temp_id},{category['tag_id']}",
            "from": (now - timedelta(minutes=30)).isoformat()}).json()
        by_name = {t["name"]: t for t in series["tags"]}
        assert len(by_name["GroupA_A"]["points"]) > 30
        assert by_name["GroupA_E"]["changes"]

        assert client.post("/api/copy/stop").json()["running"] is False
        assert client.get("/api/settings").json()["enabled"] is False
        client.post("/api/copy/reset")
        assert client.get("/api/status").json()["db"]["rows"] == 0
