from app.main import create_app
from app.historian import Tag
from conftest import admin_client


def test_asset_graph(test_settings):
    app = create_app(test_settings)
    base = "/api/v2/asset-links"

    async def seed():
        db = app.state.db
        tags = await db.upsert_tags([Tag("A"), Tag("B", datatype="string")])
        second = await db.upsert_tags([Tag("A")], "other")
        return tags["A"], tags["B"], second["A"]

    with admin_client(app) as client:
        flow, text, gate = client.portal.call(seed)
        create = lambda item: client.post(base, json={"definition":item})
        a,b,c = [client.post("/api/v2/assets",json={"name":name}).json()["asset_id"] for name in "ABC"]
        material = client.post("/api/v2/materials",json={
            "name":"A","code":"A","property":{"effective":"2026-01-01"}}).json()["material_id"]
        definition = dict(name="A",start_id=a,end_id=b,material_id=material,material_effective="2026-01-01",
                          tag_id=flow,method="flow",unit="кг/ч",direction="both",min_coverage=.95,
                          available_when=dict(tag_id=gate,op="eq",value=1),
                          active_when=dict(tag_id=flow,op="ne",value=0))
        for bad in [dict(end_id=a),dict(end_id=999),dict(material_effective="2025-01-01"),
                    dict(tag_id=text),dict(tag_id=999),dict(unit="L/h"),dict(unit="kg"),
                    dict(active_when=dict(tag_id=text,op="eq",value=1)),dict(min_coverage=0),
                    dict(max_age_s=0),dict(factor=-1),dict(method="events",unit="kg"),
                    dict(method="counter",unit="kg",direction="forward",counter_mode="wrap")]:
            assert create(definition | bad).status_code==422
        assert client.get(base).json()["items"]==[]
        response=create(definition)
        assert response.status_code==201,response.text
        key=response.json()["link_id"]
        url=f"{base}/{key}"
        assert create(dict(definition,start_id=b,end_id=a,direction="forward")).status_code==409
        assert create(dict(definition,name="B",end_id=c)).is_success
        assert create(dict(definition,name="C",start_id=b,end_id=c,tag_id=gate,
                           direction="forward",method="counter",unit="kg",counter_mode="wrap",modulus=100)).is_success
        first,other,third=client.get(base).json()["items"]
        assert first["uses"]==other["uses"]==2 and third["uses"]==1
        assert first["definition"]["available_when"]["tag_id"]==gate
        assert first["definition"]["unit"]=="kg/h"
        assert third["definition"]["modulus"]==100
        edit={"definition":dict(definition,name="A2",max_age_s=120),"previous_version":1}
        assert client.put(url,json=edit).json()["version"]==2
        assert client.put(url,json=edit).status_code==409
        assert client.put(url+"/archive",json={"previous_version":1}).status_code==409

        node=dict(id=1,label="A",kind="object",x=0,y=0,asset_id=a)
        diagram=client.post("/api/v2/diagrams",json={"scene":{"name":"A","nodes":[node]}}).json()
        def graph():
            return client.get("/api/v2/diagrams/"+str(diagram["diagram_id"])+"/details",
                              params=dict(version=1,node_id=1,at="2026-01-02T00:00:00Z")).json()["connections"]
        assert [x["name"] for x in graph()]==["A2","B"]
        assert client.put(url+"/archive",json={"previous_version":2}).json()["version"]==3
        assert [x["name"] for x in graph()]==["B"]
        assert client.put(url+"/archive",json={"previous_version":3}).status_code==409
        versions=client.get(url+"/versions").json()["items"]
        assert [v["version"] for v in versions]==[3,2,1]
        assert versions[0]["archived"] and versions[0]["definition"]==versions[1]["definition"]
        assert versions[2]["definition"]==first["definition"]
        assert client.put(url,json={"previous_version":3,"definition":versions[2]["definition"]}).is_success
        assert [x["version"] for x in graph()]==[4,1]