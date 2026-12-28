"""Выполняем запросы из опубликованных JSON с правами Grafana."""
import json
from dataclasses import replace
from datetime import timedelta

import pytest
from conftest import admin_client

from app import dashboards, worker
from app.historian import Tag
from app.main import create_app
from test_balance import START, END, component, specification


def test_health_stats_have_no_implicit_alarm_threshold():
    cards = [p for p in dashboards.health_panels("quality") if p["type"]=="stat"]
    assert len(cards) == 3
    for card in cards:
        assert card["fieldConfig"]["defaults"]["color"] == {"mode":"fixed","fixedColor":"blue"}


def test_panel_validation():
    for args in ({"period":"fixed"}, {"kind":"gauge"}, {"period":"day"},
                 {"kind":"timeseries","period":"last"}, {"kind":"invalid"}):
        with pytest.raises(ValueError):
            dashboards.Panel(calculation_id=1, **args)


def test_publish_and_query(test_settings, tmp_path):
    folder = tmp_path / "boards"
    app = create_app(replace(test_settings, dashboards_dir=str(folder)))
    db = app.state.db
    root = "/api/v2"
    path = root+"/dashboards"
    window = {"start": START.isoformat(), "end": END.isoformat()}

    async def write(key, value, compress=False):
        if db.timescale and compress:
            async with db.acquire() as conn:
                await conn.execute("SELECT compress_chunk(ch,if_not_compressed=>true) FROM show_chunks('tag_value') ch")
        await db.write_window([key], START-timedelta(minutes=2), END,
                              [(START-timedelta(minutes=1), key, value, None, 0)])
        async with db.acquire() as conn:
            rows = await conn.fetch("SELECT value FROM tag_value WHERE tag_id=$1",key)
            assert [r["value"] for r in rows] == [value]

    async def seed():
        a = (await db.upsert_tags([Tag("A")]))["A"]
        b = (await db.upsert_tags([Tag("A")], "other"))["A"]
        await write(a, 100)
        await write(b, 80)
        return a, b

    async def refresh():
        async with db.acquire() as conn:
            await worker.refresh_jobs(conn)
            while job := await worker.claim(conn):
                await worker.process(db,conn,job)
            state = await conn.fetchrow("SELECT job_id,state,quality,residual FROM h2g_balance_windows")
            assert state["state"] == "done" and state["quality"] == "GOOD", dict(state)
            return state["job_id"]

    async def query(sql):
        sql = (sql.replace("${shift:sqlstring}", f"'{job_id}'")
               .replace("$__timeFrom()",f"'{START.isoformat()}'::timestamptz")
               .replace("$__timeTo()",f"'{END.isoformat()}'::timestamptz")
               .replace("$__timeFilter(ends_at)","true"))
        async with db.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL ROLE h2g_test_reader")
            return await conn.fetch(sql)

    def opened(item):
        return json.loads((folder/(item["uid"]+".json")).read_bytes())

    with admin_client(app) as client:
        run = client.portal.call
        a, b = run(seed)
        for tag in (a,b):
            assert client.put(root+f"/tag-profiles/{tag}",json={"archive":"on_change"}).is_success
        asset = client.post(root+"/assets",json={"name":"A"}).json()["asset_id"]
        material = client.post(root+"/materials",json={"name":"B","code":"B","property":{
            "effective":"2026-01-01"}}).json()["material_id"]
        calendar = client.post(root+"/calendars",json={"name":"C","zone":"UTC","day_start":"08:00",
            "schedule":{"effective":"2026-01-01","cycle":[[{"name":"C","start":0,"end":60}]]}}).json()["calendar_id"]
        body = specification(asset_id=asset, material_id=material, calendar_id=calendar, threshold=2, components=[
            component(a,"inlet","flow","kg/h"),component(b,"outlet","flow","kg/h")])
        key = client.post(root+"/balances",json=body).json()["calculation_id"]
        assert client.post(root+f"/calculations/{key}/jobs",json=window).status_code == 202
        job_id = run(refresh)
        assert job_id
        spec = {"template":"balance","balance_id":key}
        preview = client.post(path+"/preview",json=spec)
        assert preview.is_success, preview.text
        assert not folder.exists()
        saved = client.post(path,json=spec).json()
        assert client.post(path,json=spec).status_code == 409
        copy = client.post(path,json={**spec,"copy":True}).json()
        original = opened(copy)
        assert original["editable"] and not opened(saved)["editable"]
        rev = {**spec,"replace_revision":saved["revision"]}
        assert client.post(path,json=rev).json()["version"] == 2
        assert client.post(path,json=rev).status_code == 409
        assert opened(copy) == original
        assert len(list(folder.rglob("*.bak"))) == 1
        assert client.get("/api/dashboards").json()["items"] == []
        assert client.delete("/api/dashboards/"+copy["uid"]).status_code == 404
        for template in ("compare","overview","quality","sources"):
            assert client.post(path,json={**spec,"template":template}).is_success
        panels = [dict(calculation_id=key,kind=k,minimum=0,maximum=30) for k in dashboards.TYPES]
        for p in ("current","previous","day","fixed","offset","last"):
            opt = dashboards.Panel(calculation_id=key,calendar_id=calendar,period=p,**window)
            rows = run(query,dashboards.metric_panel(opt,"A","kg",1)["targets"][0]["rawSql"])
            if p == "fixed":
                assert rows[0][0] == pytest.approx(20)
        assert client.post(path,json={"template":"metric","title":"C","panels":panels}).is_success
        items = client.get(path).json()["items"]
        assert len(items) == 8
        values = {}
        for item in items:
            board = opened(item)
            for var in board["templating"]["list"]:
                assert str(job_id) in [r[1] for r in run(query,var["query"])]
            for panel in board["panels"]:
                for target in panel.get("targets",[]):
                    sql = target["rawSql"]
                    values[panel["title"]] = run(query,sql)
                    if panel["title"] == "Невязка":
                        residual = sql
                    if panel["title"] == "A · v1" and panel["type"] == "stat":
                        metric = sql
        assert values["Невязка"][0][0] == pytest.approx(20)
        assert len(values["Составляющие"]) == 2
        assert values["Входы · исходные значения"][0]["value"] == 100
        assert values["Выходы · исходные значения"][0]["value"] == 80
        assert values["Отклонения · выберите интервал для разбора"][0]["selected_id"] == str(job_id)
        run(write,b,90,True)
        for sql in (residual,metric):
            assert run(query,sql)[0][0] is None
        run(refresh)
        for sql in (residual,metric):
            assert run(query,sql)[0][0] == pytest.approx(10), sql[-160:]
        legacy = client.post("/api/dashboards",json={"title":"D","panels":[{"items":[f"t:{a}"]}]})
        assert legacy.is_success, legacy.text
        broken = folder / "h2g-balance-999.json"
        broken.write_text("{",encoding="utf-8")
        listing = client.get(path).json()
        assert listing["invalid"] == [broken.name] and len(listing["items"]) == 8
