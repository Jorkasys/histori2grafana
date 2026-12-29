from app.main import create_app
from conftest import admin_client
from test_balance import START, END


def test_node_details(test_settings):
    app = create_app(test_settings)
    base = "/api/v2/diagrams"

    async def seed():
        async with app.state.db.acquire() as db:
            await db.execute("""
                INSERT INTO asset VALUES (1,NULL,'A','B','C'),(2,NULL,'B','B','C');
                INSERT INTO event_rule VALUES (1,1,'{}',true,0);
                INSERT INTO event_day(asset_id,version,day,computed_until,dirty)
                    VALUES (1,1,'2026-01-02','2026-01-02 12:00Z',false);
                INSERT INTO state_interval(asset_id,version,day,starts_at,ends_at,name,kind,reason)
                    VALUES (1,1,'2026-01-02','2026-01-02 07:00Z','2026-01-02 08:00Z','A','wait',''),
                           (1,1,'2026-01-02','2026-01-02 08:00Z','2026-01-02 09:00Z','B','run',''),
                           (1,1,'2026-01-02','2026-01-02 08:15Z','2026-01-02 08:45Z','A','alarm',''),
                           (1,1,'2026-01-02','2026-01-02 09:00Z','2026-01-02 12:00Z','C','stop','');
                INSERT INTO calculation VALUES (1,'A',true,1,now());
                INSERT INTO calculation_version VALUES (1,1,'pass','{}');
                INSERT INTO calculation_job(calculation_id,version,starts_at,ends_at,state)
                    VALUES (1,1,'2026-01-02 07:00Z','2026-01-02 08:00Z','done'),
                           (1,1,'2026-01-02 08:00Z','2026-01-02 09:00Z','waiting');
                INSERT INTO calculated_value(calculation_id,version,starts_at,ends_at,value,quality,coverage,warnings)
                    VALUES (1,1,'2026-01-02 07:00Z','2026-01-02 08:00Z',0,'GOOD',1,'{}');
            """)

    with admin_client(app) as client:
        client.portal.call(seed)
        a = dict(id=1, label="A", x=1, y=1, kind="object", source="calc", key=1, asset_id=1)
        b = dict(id=2, label="B", x=201, y=1, kind="value", source="state", key=1)
        scene = dict(name="A", nodes=[a,b,dict(b,id=3,layer=2),
                     dict(a,id=4,visible_when=dict(signal=2,op="is",value="C"))],
                     layers=[dict(id=1,name="A"),dict(id=2,name="B",visible=False)])
        for bad in [dict(a,asset_id=50),dict(b,asset_id=1)]:
            assert client.post(base,json={"scene":dict(scene,nodes=[bad])}).status_code==422
        key = client.post(base,json={"scene":scene}).json()["diagram_id"]
        url = f"{base}/{key}/details"
        params = dict(version=1,node_id=1,at=START.isoformat())
        assert client.get(url, params=dict(params,at="2026-01-02")).status_code==422
        for node in [3,4,5]:
            assert client.get(url, params=dict(params,node_id=node)).status_code==404
        assert client.get(url, params=dict(params,version=2)).status_code==404
        data = client.get(url,params=params).json()
        assert data["asset"]["name"]=="A" and data["metrics"][0]["value"]==0
        assert [x["name"] for x in data["events"]]==["B","A"]
        assert data["events"][0]["current"] and not data["events"][1]["current"]
        assert data["events"][0]["ends_at"]==data["at"]
        assert client.get(url,params=dict(params,node_id=2)).json()["asset"]==data["asset"]
        during = dict(params, at="2026-01-02T08:30:00Z")
        card = client.get(url, params=during).json()
        assert card["state"]=="B" and card["events"][0]["kind"]=="alarm"
        assert client.get(f"{base}/{key}/snapshot",params=during).json()["n2"]=="B"
        last = client.get(url,params=dict(params,at=END.isoformat())).json()
        assert [x["value"] for x in last["history"]] == [0, None]
        assert last["metrics"][0]["value"] is None and last["metrics"][0]["quality"]=="WAITING"
        a.update(asset_id=2)
        assert client.put(f"{base}/{key}",json={"scene":scene,"previous_version":1}).is_success
        assert client.get(url,params=dict(params,version=2)).json()["events"]==[]
        assert client.get(url,params=params).json()["events"]==data["events"]