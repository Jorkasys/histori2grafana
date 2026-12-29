"""Синтетические контрольные значения и фоновый баланс за смену."""
from datetime import datetime, timedelta, timezone

import pytest
from conftest import admin_client

from app.balance_compute import score
from app.historian import Tag
from app.main import create_app
from app.material_balance import Definition, Property
from app.quality import TagProfile, assess
from app import worker

START = datetime(2026, 1, 2, 8, tzinfo=timezone.utc)
END = START + timedelta(hours=1)
COARSE = 3600


def source(name, unit, points, archive="on_change", *, end=COARSE):
    profile = TagProfile(archive=archive)
    return {**assess(profile, 0, COARSE, -100, end, points), "name": name, "unit": unit,
            "synced_until": end, "synced_from": -100}


def specification(**opts):
    return {"name": "A", "calendar_id": 1, "asset_id": 1, "material_id": 1,
            "material_effective": "2026-01-01", **opts}


def component(tag, role, method, unit="kg", **opts):
    return {"name": str(tag), "tag_id": tag, "role": role, "method": method, "unit": unit,
            "uncertainty_abs": 3, **opts}


@pytest.mark.parametrize(("inlet", "outlet", "delta", "residual"),
                         [(1000, 1000, 0, 0), (1000, 900, 100, 0), (1000, 900, 0, 100),
                          (1000, 1100, -100, 0), (0, 100, -100, 0), (1000, None, 0, None)])
def test_reference_balances(inlet, outlet, delta, residual):
    body = Definition(**specification(components=[
        component(1, "inlet", "flow", "т/ч"), component(2, "outlet", "flow", "kg/h"),
        component(3, "stock", "stock")]))
    inputs = {
        1: source("A", "t/h", [(-1, inlet/1000, None, 0)]),
        2: source("B", "kg/h", [(-1, outlet, None, 0)]),
        3: source("C", "kg", [(-1, 200, None, 0), (0, 200 + delta, None, 0),
                                (COARSE, 0, None, 0)]),
    }
    result = score(body, Property(effective="2026-01-01"), inputs, 0, COARSE)
    assert result["stock_change"] == delta
    assert result["residual"] == (pytest.approx(residual) if residual is not None else None)
    if inlet == 0:
        assert result["relative"] is None
    if residual is not None:
        assert result["trace"][-1]["residual"] == pytest.approx(residual)
        assert result["uncertainty"] == pytest.approx((3*9)**0.5)


def test_volume_gate_events_counter_and_covariance():
    body = Definition(**specification(threshold=8, rate_threshold=80,
        components=[
            component(1,"inlet","flow","L/h", gate_id=4, uncertainty_group="A"),
            component(2,"outlet","events", uncertainty_group="A"),
            component(3,"outlet","counter", counter_mode="wrap", modulus=100)],
        correlations=[{"a":1,"b":2,"coefficient":1}]))
    inputs = {
        1: source("A","L/h",[(-1, None, None, 1),(1800,40,None,0)]),
        2: source("B","kg",[(0,1,None,0),(0,1,None,0),(3600,1,None,0)],"event"),
        3: source("C","kg",[(-1,98,None,0),(0,1,None,0)]),
        4: source("D","",[(-1,0,None,0),(1800,1,None,0)]),
        5: source("E","kg/L",[(-1,1,None,0),(2700,2,None,0)]),
    }
    result = score(body, Property(effective="2026-01-01", density_tag_id=5), inputs, 0, COARSE)
    assert result["inlet"] == pytest.approx(30)
    assert result["outlet"] == pytest.approx(5)
    assert result["coverage"] == 1
    assert result["residual"] == pytest.approx(25)
    assert result["components"][1]["records"] == 2
    assert result["components"][2]["resets"] == 1
    assert result["uncertainty"] == 3
    assert result["anomalies"]


def test_periodic_stock_is_valid_from_the_left_at_exact_expiry():
    body = Definition(**specification(partial_scope=True, components=[component(1, "stock", "stock")]))
    profile = TagProfile(kind="stock", archive="periodic", max_age_s=10)
    observations = [(-10, 10, None, 0), (0, 20, None, 0), (10, 30, None, 0)]
    material = Property(effective="2026-01-01")
    for start in (0, 10):
        data = {**assess(profile, start, start+10, -20, 20, observations), "name": "A",
                "unit": "kg", "synced_until": 20, "synced_from": -20}
        result = score(body, material, {1: data}, start, start+10)
        assert result["stock_change"] == 10
        assert result["coverage"] == 1
    data = {**data, "previous": None}
    result = score(body, material, {1: data}, 10, 20)
    assert result["stock_change"] is None
    assert result["coverage"] == 1


def test_balance_version_reload_and_visibility(test_settings):
    app = create_app(test_settings)
    db = app.state.db

    async def seed():
        a = (await db.upsert_tags([Tag("A")]))["A"]
        b = (await db.upsert_tags([Tag("A")], "other"))["A"]
        for key, value in [(a, 100), (b, 80)]:
            await db.write_window([key], START-timedelta(minutes=2), END,
                                  [(START-timedelta(minutes=1), key, value, None, 0)])
        return a, b

    async def jobs():
        async with db.acquire() as conn:
            await worker.refresh_jobs(conn)
            while row := await worker.claim(conn):
                await worker.process(db, conn, row)

    async def read():
        async with db.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL ROLE h2g_test_reader")
            return await conn.fetchval("SELECT residual FROM h2g_balance_results")

    async def correct(key):
        await db.write_window([key], START-timedelta(minutes=2), END,
                              [(START-timedelta(minutes=1), key, 90, None, 0)])

    with admin_client(app) as client:
        a, b = client.portal.call(seed)
        for tag in (a, b):
            assert client.put(f"/api/v2/tag-profiles/{tag}", json={"archive":"on_change"}).status_code == 200
        root = "/api/v2"
        asset = client.post(root+"/assets",json={"name":"A"}).json()["asset_id"]
        material = client.post(root+"/materials",json={"name":"B","code":"B","property":{
            "effective":"2026-01-01"}}).json()["material_id"]
        calendar = client.post(root+"/calendars",json={"name":"C","zone":"UTC","day_start":"08:00",
            "schedule":{"effective":"2026-01-01","cycle":[[{"name":"C","start":0,"end":60}]]}}).json()["calendar_id"]
        body = specification(asset_id=asset, material_id=material, calendar_id=calendar, components=[
            component(a,"inlet","flow","kg/h"),component(b,"outlet","flow","kg/h")])
        window = {"start": START.isoformat(), "end": END.isoformat()}
        preview = client.post(root+"/balances/preview",json={"definition":body,**window})
        assert preview.status_code == 200, preview.text
        assert preview.json()["residual"] == pytest.approx(20)
        create = client.post(root+"/balances",json=body)
        assert create.status_code == 201, create.text
        key = create.json()["calculation_id"]
        assert client.get(root+"/calculations").json()["items"] == []
        assert client.get(root+f"/balances/{key}").json()["version"] == 1
        queued = client.post(root+f"/calculations/{key}/jobs",json=window)
        assert queued.status_code == 202, queued.text
        client.portal.call(jobs)
        assert client.portal.call(read) == pytest.approx(20)
        node = dict(id=1,label="A",kind="object",x=0,y=0,source="tag",key=a,asset_id=asset)
        diagram = client.post(root+"/diagrams",json={"scene":{"name":"A","nodes":[node]}}).json()
        url = root+"/diagrams/"+str(diagram["diagram_id"])+"/details"
        params = dict(version=1,node_id=1,at=END.isoformat())
        card = client.get(url,params=params).json()
        assert {t["tag_id"] for t in card["tags"]} == {a,b}
        balance, = card["balances"]
        assert balance["saved"] and balance["value"]==pytest.approx(20)
        assert client.get(root+f"/balances/{key}/results/"+balance["job_id"]).is_success
        assert client.get(url,params=dict(params,at=START.isoformat())).json()["balances"][0]["value"] is None
        client.portal.call(correct, b)
        stale, = client.get(url,params=params).json()["balances"]
        assert not stale["saved"] and stale["value"] is None
        assert client.portal.call(read) is None
        client.portal.call(jobs)
        assert client.portal.call(read) == pytest.approx(10)
        assert client.put(root+f"/balances/{key}",json={**body,"name":"A2"}).json()["version"] == 2
        old, = client.get(root+f"/balances/{key}/results").json()["items"]
        detail = client.get(root+f"/balances/{key}/results/{old['job_id']}").json()
        assert detail["residual"] == pytest.approx(10)
        assert detail["version"] == 1 and not detail["current"]

        assert client.put(root+f"/balances/{key}",json={
            **body, "name":"A2", "partial_scope":True, "components":body["components"][:1],
        }).json()["version"] == 3
        ids = [key]
        for n in ("B", "C"):
            rsp = client.post(root+"/calculations", json={
                "name":n, "mode":"shift", "calendar_id":calendar,
                "output":"Итог", "code":f'stat(calc({ids[-1]}), "Итог")',
            })
            assert rsp.status_code == 201, rsp.text
            ids.append(rsp.json()["calculation_id"])
        for idx in ids:
            assert client.post(root+f"/calculations/{idx}/jobs",json=window).status_code == 202
        client.portal.call(jobs)
        for idx in ids[1:]:
            item, = client.get(root+f"/calculations/{idx}/jobs").json()["items"]
            assert item["value"] == pytest.approx(100) and item["coverage"] == 1
            assert item["freshness"] == "current" and item["quality"] == "PARTIAL"
            assert "Использован частичный результат зависимого показателя" in item["warnings"]
