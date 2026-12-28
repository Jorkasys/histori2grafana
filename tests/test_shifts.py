"""Синтетические данные для R01/R02."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from conftest import admin_client

from app.historian import Tag
from app.main import create_app
from app.quality import TagProfile, assess
from app.scripts import Program, ScriptError, Series


def test_replaced_observation_has_no_extra_expiry_point():
    result = assess(TagProfile(archive="periodic", max_age_s=10), 0, 20, -1, 20,
                    [(0, 1, None, 0), (5, 2, None, 0)])
    assert result["spans"] == [(0, 5, "GOOD", 1), (5, 15, "GOOD", 2), (15, 20, "STALE", None)]


def calc(code, values, times=None):
    if times is None:
        times = list(range(len(values)))
    return Program('x = tag("A")\n' + code).execute({"A": Series(times, values, 10)}, (0, 10))


def metrics(result):
    return [m["value"] for m in result["metrics"]]


def test_statistics_and_windows():
    result = calc('median(x)\nmad(x)\nvariance(x)\npercentile(x,25)\ntime_mean(x)\n'
                  'rolling_mean(x,3)\nrolling_sum(x,3)\nrolling_min(x,3)\nrolling_max(x,3)\n'
                  'rolling_std(x,3)\nmoving_integral(x,3,"1s")', [1, 2, 3], [0, 2, 3])
    assert metrics(result) == pytest.approx([2, 1, 1, 1.5, 2.5])
    assert [s.v[-1] for _, s in result["outputs"]] == pytest.approx([2.5, 5, 2, 3, 0.5**0.5, 4])
    assert calc("rolling_sum(x,8)", [1, None, 2])["outputs"][0][1].v == [1, None, 2]
    assert metrics(calc("median = 4\nstat(median)", [])) == [4]
    with pytest.raises(ScriptError):
        calc('time_mean(samples("A"))', [1])


def test_counter_decrease_requires_decision():
    assert metrics(calc("counter_delta(x)", [0, 1, 2, 7])) == [7]
    assert metrics(calc('counter_delta(x,"zero")\nreset_count(x,"zero")', [4, 6, 0, 1])) == [3, 1]
    result = calc("counter_delta(x)\nreset_count(x)", [9, 1])
    assert metrics(result) == [None, None] and "неоднозначное" in result["text"][0]
    assert metrics(calc('counter_delta(x,"wrap",10)\ncounter_delta(x,"correction")', [9, 1])) == [2, -8]
    assert metrics(calc("counter_delta(x)", [0, None, 1])) == [None]
    assert metrics(calc("counter_delta(x)", [0, 1, 9], [0, 2, 10])) == [1]


def test_counter_arithmetic_preserves_state_left_of_start():
    x = Series([0, 5], [12, 15], 10, previous=10)
    y = Series([0, 5], [1, 2], 10, previous=1)
    code = ('x=tag("A")\ny=tag("B")\nstat(counter_delta(x))\nstat(counter_delta(x+0))\n'
            'stat(counter_delta(2*x))\nstat(counter_delta(x+y))\n'
            'stat(counter_delta(-x, mode="correction"))')
    assert metrics(Program(code).execute({"A": x, "B": y}, (0, 10))) == [5, 5, 10, 6, -5]


def test_duplicate_events_are_paired_only_with_known_correspondence():
    a = Series([0, 0, 2], [4, 5, 7], 10, events=True, verified_after=-1)
    b = Series([0, 0, 2], [2, 3, 10], 10, events=True)
    data = {("shift_samples", "A"): a, ("shift_samples", "B"): b}
    code = 'x=shift_samples("A")\n'
    result = Program(code+'show(x-x)\nshow(x*2-x)').execute(data, (0, 10))
    assert [s.v for _, s in result["outputs"]] == [[0, 0, 0], [4, 5, 7]]
    with pytest.raises(ScriptError, match="несколькими событиями"):
        Program(code+'show(x-shift_samples("B"))').execute(data, (0, 10))


def test_periodic_counter_at_exact_expiry_and_missing_initial_state():
    profile = TagProfile(kind="counter", archive="periodic", max_age_s=10)
    code = Program('stat(counter_delta(profiled("A") * 2))')
    observations = [(-10, 10, None, 0), (0, 12, None, 0), (10, 15, None, 0)]
    for rows, value in [(observations, 10), (observations[1:], None)]:
        data = {**assess(profile, 0, 20, -20, 20, rows), "unit": "kg",
                "name": "A", "datatype": "float64"}
        assert data["coverage"] == 1
        assert metrics(code.execute({("profile", "A"): data}, (0, 20))) == [value]


def test_state_analysis():
    result = calc("rising_count(x)\nfalling_count(x)\nlongest_duration(x)\nshortest_duration(x)\n"
                  "average_duration(x)\ntime_since(x)\ncycle_time(x)\ndebounce(x, 1)",
                  [0, 1, 0, 1, 0, 1], [0, 2, 3, 5, 8, 10])
    assert metrics(result) == [2, 2, 3, 1, 2, 5]
    assert result["outputs"][0][1].v == [3]
    assert result["outputs"][1][1].t == [0, 1, 2, 3, 5, 6, 8, 9]
    assert metrics(calc("rising_count(x)", [0, None, 1])) == [0]


def create(client, name="A", day_start="08:00", zone="UTC", cycle=None, exceptions=None):
    payload = {"name": name, "zone": zone, "day_start": day_start,
               "schedule": {"effective": "2026-01-01", "cycle": cycle or [[
                   {"name": "A", "start": 0, "end": 720, "breaks": [[100, 120]]},
                   {"name": "B", "start": 720, "end": 1440}]], "exceptions": exceptions or {}}}
    response = client.post("/api/v2/calendars", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["calendar_id"]


def shifts(client, key, start, end):
    response = client.get("/api/v2/shifts", params={"from": start, "to": end, "calendar_id": key})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_calendar_versions_dst_and_view(test_settings):
    app = create_app(test_settings)
    with admin_client(app) as client:
        key = create(client, exceptions={"2026-01-02": []})
        before = shifts(client, key, "2026-01-01T08:00Z", "2026-01-03T08:00Z")
        assert [x["shift_name"] for x in before] == ["A", "B"]
        assert before[0]["breaks"] == [[100, 120]]
        assert before[-1]["ends_at"].startswith("2026-01-02T08:00")
        path = f"/api/v2/calendars/{key}"
        for kind in ("day", "previous_day", "month", "week", "previous_week", "current", "previous", "last"):
            res = client.get(path+"/period", params={"kind": kind, "count": 2})
            assert res.status_code == 200, res.text
            assert res.json()["from"] < res.json()["to"]
        plan = {"effective": "2090-01-01", "cycle": [[], [{"name": "C", "start": 120, "end": 600}]]}
        assert client.post(path+"/versions", json=plan).status_code == 200
        assert client.post(path+"/versions", json=plan).status_code == 409
        assert len(client.get(path+"/versions").json()["items"]) == 2
        assert shifts(client, key, "2026-01-01T08:00Z", "2026-01-03T08:00Z") == before
        assert [r["shift_name"] for r in shifts(client, key, "2090-01-01T08:00Z", "2090-01-03T08:00Z")] == ["C"]
        plan["cycle"] = [[{"name": "X", "start": 1, "end": 5}, {"name": "Y", "start": 4, "end": 20}]]
        assert client.post(path+"/versions", json=plan).status_code == 422
        assert client.put(path+"/archive?archived=true").status_code == 200
        assert client.get(path+"/period?kind=current").status_code == 404
        other = create(client, "B", "00:00", "Europe/Berlin", [[{"name": "A", "start": 0, "end": 1440}]])
        item, = shifts(client, other, "2026-03-28T23:00Z", "2026-03-29T22:00Z")
        assert item["ends_at"].startswith("2026-03-29T22:00")

        async def check_reader():
            async with app.state.db.acquire() as conn, conn.transaction():
                await conn.execute("SET LOCAL ROLE h2g_test_reader")
                assert await conn.fetchval("SELECT count(*) FROM h2g_shifts WHERE is_current") == 1
                path = Path(__file__).parents[1] / "grafana/dashboards/shifts.json"
                board = json.loads(path.read_text(encoding="utf-8"))
                queries = [item["query"] for item in board["templating"]["list"]]
                queries.extend(p["targets"][0]["rawSql"] for p in board["panels"])
                for i, query in enumerate(queries):
                    sql = query.replace("${calendar_id:sqlstring}", f"'{other}'")
                    sql = sql.replace("${shift:sqlstring}", "'now'")
                    rows = await conn.fetch(sql)
                    if i < 3:
                        assert rows
        client.portal.call(check_reader)


def test_shift_totals_and_script_history(test_settings):
    app = create_app(test_settings)
    start = datetime(2026, 1, 2, 8, tzinfo=timezone.utc)
    end = start + timedelta(days=1)

    async def seed():
        db = app.state.db
        ids = await db.upsert_tags([Tag("A"), Tag("B")], "main")
        await db.write_window(list(ids.values()), start-timedelta(hours=2), end, [
            (start+timedelta(hours=h), ids["A"], v, None, 0)
            for h, v in [(-1, 1), (-1, 2), (0, 4), (0, 5), (12, 3), (24, 7)]
        ] + [(start-timedelta(hours=1), ids["B"], 0, None, 0),
             (start, ids["B"], 2, None, 0)])
        return ids["A"]

    with admin_client(app) as client:
        create(client)
        tag = client.portal.call(seed)
        client.put(f"/api/v2/tag-profiles/{tag}", json={"archive": "on_change"})
        res = client.get(f"/api/v2/quality/{tag}", params={"from": (start-timedelta(minutes=1)).isoformat(),
                                                          "to": start.isoformat()})
        assert res.json()["coverage"] == 0
        code = ('x = shift_samples("A")\nshow(aggregate_shift(x,"sum",calendar="A"))\n'
                'show(aggregate_shift(tag("B"),"integral"))\nstat(count(x))\nstat(last(samples("A")))')
        saved = client.post("/api/scripts", json={"name": "A", "code": code}).json()
        path = "/api/scripts/" + str(saved["script_id"])
        res = client.post(path+"/run", json={"from": start.isoformat(), "to": end.isoformat()})
        assert res.status_code == 200, res.text
        assert [s["v"] for s in res.json()["outputs"]] == [[9, 3], [24, 24]]
        assert metrics(res.json()) == [3, 7]
        client.put(f"/api/v2/tag-profiles/{tag}", json={"archive": "event", "kind": "event"})
        res = client.post("/api/scripts/run", json={"from": start.isoformat(),
            "to": (end+timedelta(hours=12)).isoformat(),
            "code": 'a=profiled("A")\naggregate_shift(a,"count")\nstat(coverage(a))'})
        assert res.json()["outputs"][0]["v"] == [2, 1, None]
        assert metrics(res.json())[0] == pytest.approx(200/3)
        assert "Неполных смен — 1" in res.json()["text"][0]
        res = client.post("/api/scripts/run", json={"from": start.isoformat(), "to": end.isoformat(),
            "code": 'b=tag("B")\nstat(counter_delta(b))\nstat(rising_count(b>0))'})
        assert metrics(res.json()) == [2, 1]
        res = client.post("/api/scripts/run", json={"from": start.isoformat(),
            "to": (end-timedelta(hours=1)).isoformat(),
            "code": 'b=tag("B")\naggregate_shift(b,"integral")\naggregate_shift(b,"integral",partial=True)'})
        assert [s["v"] for s in res.json()["outputs"]] == [[24, None], [24, 22]]
        assert "Неполных смен" in res.json()["text"][0]
        assert client.put(path, json={"name": "A", "code": "stat(1)"}).status_code == 200
        versions = client.get(path+"/revisions").json()["items"]
        assert [v["code"] for v in versions] == ["stat(1)", code]
