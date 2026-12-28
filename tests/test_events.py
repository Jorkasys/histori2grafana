"""Временные границы не зависят от структуры расписания."""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from conftest import admin_client

from app import events, event_worker, quality
from app.historian import Tag
from app.main import create_app

START = datetime(2026,1,2,8,tzinfo=timezone.utc)
END = START+timedelta(hours=2)


def rules(tag):
    return [{"name":"A","kind":"run","tag_id":tag,"op":"gt","threshold":0,"priority":10},
            {"name":"B","kind":"stop","tag_id":tag,"op":"le","threshold":0,"priority":20}]


def test_state_quality_debounce_conflicts():
    run,stop = rules(1)
    definition = events.Definition(asset_id=1,rules=[
        {**run,"priority":20,"op":"ge"},
        {**stop,"priority":1,"confirm_s":2,"minimum_s":4,"release_s":2},
        {**stop,"kind":"alarm","tag_id":2,"name":"C","minimum_s":5}])
    data = {1:{"spans":[(0,2,"GOOD",0),(2,5,"GOOD",1),(5,9,"GOOD",0),
                         (9,10,"GOOD",1),(10,12,"GOOD",0),(12,13,"BAD",None),
                         (13,18,"GOOD",0),(18,20,"UNSYNCED",None)]},
            2:{"spans":[(0,4,"GOOD",0),(4,6,"GOOD",1),(6,20,"GOOD",0)]}}
    rows, conflict = events.timeline(definition,data,0,20)
    assert [(a.timestamp(),b.timestamp(),k) for a,b,n,k,r in rows] == [
        (0,7,"run"),(7,12,"stop"),(12,13,"unknown"),(13,15,"run"),
        (15,18,"stop"),(18,20,"unknown"),(6,20,"alarm")]
    assert conflict==8
    assert "BAD" in rows[2][-1] and "UNSYNCED" in rows[5][-1]
    with pytest.raises(ValueError):
        events.Definition(asset_id=1,rules=[run,{**stop,"priority":10}])


def test_utc_boundary_keeps_stop_whole_and_counts_alarm_separately():
    midnight = START.replace(hour=0)
    step = timedelta(seconds=30)
    rows = [{"kind":kind,"starts_at":a,"ends_at":b,"name":"A","confirmed":False}
            for kind,a,b in [("stop",midnight-step,midnight),("alarm",midnight-step,midnight+step),
                             ("stop",midnight,midnight+step)]]
    totals = events.summary(rows,midnight-step,midnight+step,[(midnight,midnight+step)],60)
    assert totals["stop_count"]==totals["short_count"]==1
    assert totals["planned_stop_s"]==30 and totals["longest_s"]==60
    assert totals["coverage"]==1 and totals["shares"]["A"]==1


async def test_frontier_lag_and_empty_window(test_settings):
    db = create_app(test_settings).state.db
    await db.connect()
    try:
        key = (await db.upsert_tags([Tag("A")]))["A"]
        second = (await db.upsert_tags([Tag("A")],"other"))["A"]
        for tag, lag in [(key,5),(second,15)]:
            await db.write_window([tag],START-timedelta(seconds=5),END-timedelta(seconds=lag),
                                  [(START,tag,1,None,0)])
            await quality.save_profile(db,tag,quality.TagProfile(archive="on_change"))
        definition = events.Definition(asset_id=1,rules=[rules(key)[0],rules(second)[1]])
        async with db.acquire() as conn:
            rows,_,end = await event_worker.analyse(db,conn,definition,START,END,END)
            assert end==END-timedelta(seconds=15) and rows[-1][3]=="run"
            rows,_,end = await event_worker.analyse(db,conn,definition,START,END,END+timedelta(minutes=5))
            assert end==END and rows[-1][3]=="unknown" and "UNSYNCED" in rows[-1][4]
            for tag in [key,second]:
                await db.write_window([tag],END-timedelta(seconds=5 if tag==key else 15),END,[])
            rows,_,end = await event_worker.analyse(db,conn,definition,START,END,END)
            assert end==END and rows[-1][3]=="run"
    finally:
        await db.close()


def test_calendar_independent_journal_and_late_correction(test_settings,tmp_path):
    folder = tmp_path / "dashboards"
    app = create_app(replace(test_settings,dashboards_dir=str(folder)))
    db = app.state.db
    root = "/api/v2"
    period = {"start":START.isoformat(),"end":END.isoformat()}

    async def write(offset):
        key = (await db.upsert_tags([Tag("A")]))["A"]
        await db.write_window([key],START-timedelta(minutes=2),END,
            [(START+timedelta(minutes=m),key,value,None,q)
             for m,value,q in [(-1,1,0),(offset,0,0),(90,1,0),(105,1,1)]])
        return key

    async def compute():
        async with db.acquire() as conn:
            now = END+timedelta(days=1)
            await event_worker.plan(conn,now)
            while await event_worker.run_once(db,conn,now):
                pass
            async with conn.transaction():
                await conn.execute("SET LOCAL ROLE h2g_test_reader")
                assert not await conn.fetchval("SELECT has_table_privilege('event_comment','SELECT')")
                return await conn.fetchval("SELECT count(*) FROM h2g_events")

    with admin_client(app) as client:
        call = client.portal.call
        key = call(write,30)
        asset = client.post(root+"/assets",json={"name":"A"}).json()["asset_id"]
        period["asset_id"] = asset
        body = {"asset_id":asset,"rules":rules(key)}
        assert client.post(root+"/states",json=body).status_code==400
        assert client.put(root+f"/tag-profiles/{key}",json={"archive":"on_change"}).is_success
        assert client.post(root+"/states",json=body).status_code==201
        assert client.post(root+"/states",json=body).status_code==409

        def read(**options):
            result = client.get(root+"/events",params={**period,**options})
            assert result.is_success,result.text
            return result.json()

        assert read()["summary"]["pending_s"]==7200
        assert client.post(root+"/events/recalculate",json=period).status_code==202
        count = call(compute)
        data = read()
        assert data["summary"]["durations"]["stop"]==3600, data["days"]
        assert data["summary"]["durations"]["unknown"]==900
        assert data["summary"]["coverage"]==.875
        assert data["shifts"]==[]
        mid = next(r for r in data["items"] if r["kind"]=="stop")
        panel = client.post(root+"/diagrams", json={"scene":{"name":"A","nodes":[
            dict(id=1,kind="circle",label="A",x=0,y=0,source="state",key=asset)]}}).json()
        url = root+f"/diagrams/{panel['diagram_id']}/snapshot"
        at_start = client.get(url, params={"version":1,"at":mid["starts_at"]}).json()
        assert at_start["s1"]=="stop" and at_start["n1"]==mid["name"]
        assert client.get(url, params={"version":1,"at":mid["ends_at"]}).json()["s1"]!="stop"
        note = {"body":"B","confirmed":True,"start":mid["starts_at"],"end":mid["ends_at"]}
        endpoint = root+f"/events/{mid['event_id']}/comments"
        assert client.post(endpoint,json=note).status_code==201
        assert read()["summary"]["unconfirmed_s"]==0
        # Создаём календарь только после публикации результатов.
        cal = client.post(root+"/calendars",json={"name":"C","zone":"UTC","day_start":"08:00",
            "schedule":{"effective":"2026-01-01","cycle":[[
                {"name":"A","start":0,"end":60,"breaks":[[45,55]]},
                {"name":"B","start":60,"end":120}]]}}).json()["calendar_id"]
        grouped = read(calendar_id=cal)
        assert [x["durations"]["stop"] for x in grouped["shifts"]]==[1800,1800]
        assert grouped["summary"]["planned_stop_s"]==600
        assert grouped["items"]==read()["items"]
        # Те же наблюдения, другой пояс и границы, не кратные часу.
        other = client.post(root+"/calendars",json={"name":"D","zone":"Asia/Tokyo","day_start":"16:45",
            "schedule":{"effective":"2026-01-01","cycle":[[
                {"name":"C","start":0,"end":65},
                {"name":"D","start":65,"end":150,"breaks":[[70,75]]}]]}}).json()["calendar_id"]
        alternative = read(calendar_id=other)
        assert [x["durations"]["stop"] for x in alternative["shifts"]]==[1200,2400]
        assert alternative["summary"]["planned_stop_s"]==300
        assert alternative["items"]==grouped["items"]

        async def verify(board):
            async with db.acquire() as conn,conn.transaction():
                await conn.execute("SET LOCAL ROLE h2g_test_reader")
                assert await conn.fetch(board["templating"]["list"][0]["query"])
                targets = [p["targets"][0] for p in board["panels"]]+[board["annotations"]["list"][0]["target"]]
                for target in targets:
                    query = target["rawSql"].replace("${calendar:sqlstring}",f"'{cal}'").replace(
                        "$__timeFrom()",f"'{START.isoformat()}'").replace("$__timeTo()",f"'{END.isoformat()}'")
                    result = await conn.fetch(query)
                    if "AS \"Смена\"" in query:
                        assert [row["Остановка"] for row in result]==[1800,1800]
                        hourly = await conn.fetch(query.replace(f"'{cal}'","'0'"))
                        assert [row["Остановка"] for row in hourly]==[1800,1800]

        response = client.post(root+"/dashboards",json={"template":"events","asset_id":asset})
        assert response.is_success,response.text
        board = json.loads((folder/(response.json()["uid"]+".json")).read_bytes())
        call(verify,board)
        call(write,40)
        assert read()["items"]==[]
        assert call(compute)==count
        changed = read()
        assert changed["summary"]["unconfirmed_s"]==3000
        assert client.post(endpoint,json=note).status_code==409
        saved = next(r for r in changed["items"] if r["kind"]=="stop")
        assert saved["event_id"]==mid["event_id"] and saved["notes"]==1
        assert client.post(root+"/events/recalculate",json=period).is_success
        assert call(compute)==count
        assert read()["items"]==changed["items"]
        call(db.reset_data)
        assert read()["items"]==[]
        call(compute)
        assert read()["summary"]["durations"]["unknown"]==7200
        comments = client.get(root+f"/events/{asset}/comments").json()["items"]
        assert comments[0]["body"]=="B" and comments[0]["retired"]
        assert client.post(root+"/states",json={**body,"previous_version":1,"enabled":False}).is_success
        assert len(client.get(root+f"/states/{asset}/versions").json()["items"])==2
