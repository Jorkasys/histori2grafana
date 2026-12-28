"""Фоновые результаты, версии формул и повторная загрузка истории."""
from datetime import datetime, timedelta, timezone

from conftest import admin_client

from app import worker
from app.historian import Tag
from app.main import create_app

START = datetime(2026, 1, 2, tzinfo=timezone.utc)
END = START + timedelta(hours=1)
WINDOW = {"start": START.isoformat(), "end": END.isoformat()}


def test_background_calculations_dependencies_and_reload(test_settings):
    app = create_app(test_settings)
    db = app.state.db

    async def seed():
        a = (await db.upsert_tags([Tag("A")]))["A"]
        b = (await db.upsert_tags([Tag("A")], "other"))["A"]
        for key in (a, b):
            await db.write_window([key], START-timedelta(seconds=1), END,
                                  [(START, key, key * 10, None, 0)])
        return a, b

    async def cycle():
        async with db.acquire() as conn:
            await worker.refresh_jobs(conn)
            while job := await worker.claim(conn):
                await worker.process(db, conn, job)

    async def ready():
        async with db.acquire() as conn:
            return dict(await conn.fetch("SELECT calculation_id,value FROM h2g_calculated_values"))

    async def correct(key):
        await db.write_window([key], START-timedelta(seconds=1), END, [(START, key, 100, None, 0)])

    async def reread(key):
        async with db.acquire() as conn:
            runs = await conn.fetchval("SELECT count(*) FROM calculation_run")
            if db.timescale:
                await conn.execute("""
                    SELECT compress_chunk(chunk, if_not_compressed => true) FROM show_chunks('tag_value') chunk
                """)
        # Повтор того же окна с данными, затем окна без записей с обычным перекрытием.
        await db.write_window([key], START-timedelta(seconds=1), END,
                              [(START, key, key * 10, None, 0)])
        for i in range(7):
            edge = END+timedelta(seconds=i*5)
            await db.write_window([key], edge-timedelta(seconds=30), edge+timedelta(seconds=5), [])
        assert await ready() == {first: a * 10, second: a * 10 + 5, other: b * 10}
        await cycle()
        async with db.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM calculation_run") == runs

    with admin_client(app) as client:
        a, b = client.portal.call(seed)
        for tag in (a, b):
            res = client.put(f"/api/v2/tag-profiles/{tag}", json={"archive": "on_change"})
            assert res.status_code == 200
        root = "/api/v2/calculations"

        def create(name, code, **settings):
            request = {"name": name, "code": code, "output": "A", "mode": "manual", **settings}
            resp = client.post(root, json=request)
            assert resp.status_code == 201, resp.text
            return resp.json()["calculation_id"]

        first = create("A", 'stat(time_mean(profiled("A")), "A")')
        second = create("B", f'stat(calc({first}) + 5, "A")')
        other = create("C", 'stat(time_mean(profiled("other::A")), "A")')
        assert client.put(f"{root}/{first}", json={
            "name": "A", "code": f'stat(calc({second}), "A")', "mode": "manual", "output": "A",
        }).status_code == 400
        for key in (first, second, other):
            res = client.post(f"{root}/{key}/jobs", json=WINDOW)
            assert res.status_code == 202, res.text
        client.portal.call(cycle)
        client.portal.call(cycle)
        assert client.portal.call(ready) == {first: a * 10, second: a * 10 + 5, other: b * 10}
        panel = client.post("/api/v2/diagrams", json={"scene":{"name":"A","nodes":[
            dict(id=1,kind="value",label="B",x=0,y=0,source="calc",key=second)]}}).json()
        def reading():
            path = f"/api/v2/diagrams/{panel['diagram_id']}/snapshot"
            return client.get(path, params={"version":1,"at":WINDOW["end"]}).json()["n1"]

        assert float(reading()) == a * 10 + 5
        client.portal.call(reread, a)

        client.portal.call(correct, a)
        assert client.portal.call(ready) == {other: b * 10}
        old_job, = client.get(f"{root}/{first}/jobs").json()["items"]
        assert old_job["freshness"] == "stale"
        assert reading() is None
        assert all(old_job[k] is None for k in ("value", "quality", "coverage", "available_until"))
        client.portal.call(cycle)
        assert client.portal.call(ready) == {first: 100, second: 105, other: b * 10}

        assert float(reading()) == 105
        listing = client.get("/graphite/metrics/find", params={"query": "Расчёты.*"}).json()
        assert {r["id"] for r in listing} == {f"Расчёты.id_{key}" for key in (first, second, other)}
        rendered = client.get("/graphite/render", params={"target": f"Расчёты.id_{second}_B", "from": START.timestamp(),
                                                "until": END.timestamp()}).json()
        assert rendered[0]["datapoints"] == [[105, END.timestamp()]]

        client.portal.call(db.reset_data, "main")
        assert client.portal.call(ready) == {other: b * 10}
        client.portal.call(cycle)
        rows = client.get(f"{root}/{first}/jobs").json()["items"]
        assert rows[0]["state"] == "waiting"
        res = client.post(f"{root}/{first}/jobs/{rows[0]['job_id']}/cancel")
        assert res.status_code == 200, res.text
        assert client.get(f"{root}/{first}/jobs").json()["items"][0]["state"] == "cancelled"


def test_scheduling_and_revision_guard(test_settings):
    app = create_app(test_settings)
    db = app.state.db
    root = "/api/v2/calculations"
    body = {"name": "A", "code": 'stat(2, "A")', "output": "A", "mode": "periodic"}

    async def claim_latest(key):
        async with db.acquire() as conn:
            await conn.execute("UPDATE calculation SET planned_until=$2 WHERE calculation_id=$1",
                               key, START - timedelta(minutes=10))
            await worker.plan(conn, END)
            job = await worker.claim(conn)
            assert job["starts_at"] == START and job["ends_at"] == END
            return job

    async def commit_cancelled(job):
        async with db.acquire() as conn:
            await worker.finish(conn, job, "done", None, (2, "GOOD", 1, None, []), 2)
            assert not await conn.fetchval("SELECT EXISTS (SELECT FROM calculated_value)")

    with admin_client(app) as client:
        key = client.post(root, json=body).json()["calculation_id"]
        job = client.portal.call(claim_latest, key)
        assert client.post(f"{root}/{key}/jobs/{job['job_id']}/cancel").status_code == 200
        client.portal.call(commit_cancelled, job)
        assert client.put(f"{root}/{key}", json={**body, "code": 'stat(3, "A")'}).json()["version"] == 2
        assert [x["version"] for x in client.get(f"{root}/{key}/versions").json()["items"]] == [2, 1]


def test_shift_and_on_data_schedules(test_settings):
    app = create_app(test_settings)
    db = app.state.db
    latest = START + timedelta(days=1, hours=5)

    async def verify(shift, day, on_data, tag):
        async with db.acquire() as conn:
            await conn.execute("UPDATE calculation SET planned_until=$1", START)
            await worker.plan(conn, latest)
            rows = await conn.fetch("""
                SELECT calculation_id, starts_at, ends_at FROM calculation_job ORDER BY ends_at
            """)
            assert [(r["starts_at"].hour, r["ends_at"].hour) for r in rows
                    if r["calculation_id"] == shift] == [(4, 16), (16, 4)]
            assert [(r["starts_at"].hour, r["ends_at"].hour) for r in rows
                    if r["calculation_id"] == day] == [(4, 4)]
            assert not any(r["calculation_id"] == on_data for r in rows)
        await db.write_window([tag], START-timedelta(seconds=1), END, [(START, tag, 2, None, 0)])
        async with db.acquire() as conn:
            await worker.plan(conn, latest)
            assert await conn.fetchval("""
                SELECT max(ends_at) FROM calculation_job WHERE calculation_id=$1
            """, on_data) == END

    async def seed():
        return (await db.upsert_tags([Tag("A")]))["A"]

    with admin_client(app) as client:
        tag = client.portal.call(seed)
        calendar = client.post("/api/v2/calendars", json={
            "name": "B", "zone": "Europe/Moscow", "day_start": "07:00",
            "schedule": {"effective": "2026-01-02", "cycle": [[
                {"name": "A", "start": 0, "end": 720}, {"name": "B", "start": 720, "end": 1440},
            ]]}
        }).json()["calendar_id"]
        keys = []
        for mode in ("shift", "day", "on_data"):
            code = 'stat(time_mean(profiled("A")), "A")' if mode == "on_data" else 'stat(1, "A")'
            result = client.post("/api/v2/calculations", json={
                "name": mode, "mode": mode, "calendar_id": calendar, "output": "A", "code": code,
            })
            assert result.status_code == 201, result.text
            keys.append(result.json()["calculation_id"])
        client.portal.call(verify, *keys, tag)
