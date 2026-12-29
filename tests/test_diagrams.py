import json
from dataclasses import replace
from datetime import timedelta

from conftest import admin_client

from app.historian import Tag
from app.main import create_app
from test_balance import START, END


def test_schemes(test_settings, tmp_path):
    folder = tmp_path / "boards"
    app = create_app(replace(test_settings, dashboards_dir=str(folder)))
    db = app.state.db
    base = "/api/v2/diagrams"
    publish = "/api/v2/dashboards"

    async def seed():
        a = (await db.upsert_tags([Tag("A")]))["A"]
        b = (await db.upsert_tags([Tag("A")], "other"))["A"]
        await db.write_window([a], START, END, [(START+timedelta(seconds=1), a, 0, None, 0),
                                               (END, a, 2, None, 1)])
        await db.write_window([b], START, END, [(START+timedelta(seconds=1), b, 4, None, 0)])
        return a, b

    async def remote(key):
        from app.diagrams import dashboard
        async with db.acquire() as conn:
            return await dashboard(conn, key, 1)

    async def reader(query):
        async with db.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL ROLE h2g_test_reader")
            return await conn.fetchrow(query.replace("$__timeTo()", "$1"), START+timedelta(seconds=2))

    with admin_client(app) as client:
        a, b = client.portal.call(seed)
        nodes = [dict(id=i, kind="value", label="A", x=i*200, y=100, source="tag", key=k)
                 for i,k in enumerate([a,b], 1)]
        scene = dict(name="A", nodes=nodes, links=[dict(start=1,end=2)])
        for bad in (dict(name="<svg>"), dict(nodes=nodes*2), dict(links=[dict(start=1,end=3)]),
                    dict(nodes=[dict(nodes[0], key=2147483647)], links=[])):
            assert client.post(base,json={"scene":scene | bad}).status_code == 422
        doc = client.post(base,json={"scene":scene}).json()
        key = doc["diagram_id"]
        url = f"{base}/{key}"
        assert client.get(base).json()["items"][0]["diagram_id"] == key

        def snapshot(when):
            return client.get(url+"/snapshot",params={"version":1,"at":when.isoformat()}).json()

        snap = snapshot(START+timedelta(seconds=2))
        assert snap["n1"] == "0" and snap["n2"] == "4"
        assert snapshot(START)["s1"] == "missing"
        assert snapshot(END)["s1"] == "bad"
        assert snapshot(END)["s2"] == "stale"
        assert snapshot(END+timedelta(seconds=91))["s2"] == "unsynced"
        spec = dict(template="diagram", diagram_id=key, diagram_version=1)
        assert client.post(publish+"/preview",json=spec).json()["limitations"]
        board = client.post(publish,json=spec).json()
        panel = json.loads((folder/(board["uid"]+".json")).read_text("utf8"))["panels"][0]
        external = client.portal.call(remote,key)
        assert not external.get("links")
        assert not any(e.get("links") for e in external["panels"][0]["options"]["root"]["elements"])
        assert panel["type"] == "canvas"
        boxes = panel["options"]["root"]["elements"]
        assert boxes[0]["connections"][0]["targetName"] == boxes[1]["name"]
        for element in boxes:
            link, = element["links"]
            assert link["oneClick"] and link["targetBlank"]
            assert link["url"].endswith("&version=1&at=${__to:date:iso}&node="+element["name"].split()[-1])
        row = client.portal.call(reader,panel["targets"][0]["rawSql"])
        assert (row["n1"],row["n2"]) == ("0","4")
        assert client.post(publish,json=spec).status_code == 409
        asset = client.post("/api/v2/assets",json={"name":"A"}).json()["asset_id"]
        scene["nodes"][0].update(source="state",key=asset)
        change = {"scene":scene | {"name":"B"}, "previous_version":1}
        assert client.put(url,json=change).json()["version"] == 2
        assert client.get(url+"/snapshot?version=2").json()["s1"] == "missing"
        assert client.put(url,json=change).status_code == 409
        assert client.post(publish,json=spec).status_code == 409
        assert client.get(url+"?version=1").json()["scene"]["name"] == "A"
        assert len(client.get(url+"/versions").json()["items"]) == 2
        assert client.post(publish,json=dict(spec,diagram_version=2,
                           replace_revision=board["revision"])).json()["version"] == 2


def test_layers_and_private_drafts(test_settings, tmp_path):
    app = create_app(replace(test_settings, dashboards_dir=str(tmp_path / "boards")))
    base = "/api/v2/diagrams"
    drafts = base+"/drafts"
    layers = [dict(id=1, name="A"),dict(id=2,name="B",visible=False,locked=True)]
    nodes = [dict(id=i,kind="object",label=str(i),layer=1 if i<3 else 2,
                  group=1 if i<3 else None,x=i*200,y=0) for i in [1,2,3]]
    scene = dict(name="A", nodes=nodes, layers=layers, links=[dict(start=1,end=3)])
    with admin_client(app) as client:
        for bad in [dict(layers=layers[:1]),dict(layers=layers*2),
                    dict(nodes=[nodes[0],nodes[2]]),dict(nodes=[*nodes[:2],dict(nodes[2],group=1)])]:
            assert client.post(base,json={"scene":scene | bad}).status_code==422
        tag = client.portal.call(app.state.db.upsert_tags,[Tag("A")])["A"]
        nodes[-1].update(source="tag",key=tag)
        key = client.post(base,json={"scene":scene}).json()["diagram_id"]
        url = f"{base}/{key}"
        assert "n3" not in client.get(url+"/snapshot?version=1").json()
        board = client.post("/api/v2/dashboards",json=dict(template="diagram",diagram_id=key,diagram_version=1)).json()
        panel = json.loads((tmp_path/"boards"/(board["uid"]+".json")).read_text("utf8"))["panels"][0]
        elements = panel["options"]["root"]["elements"]
        assert elements[0]["connections"]==[] and len(elements)==4
        incomplete = dict(scene, name="", nodes=[*nodes[:2],dict(nodes[2],key=None)])
        created = client.post(drafts,json=dict(scene=incomplete,diagram_id=key,base_version=1,head_version=1))
        assert created.status_code==201, created.text
        did = created.json()["draft_id"]
        path = f"{drafts}/{did}"
        assert client.get(path).json()["scene"]["name"]==""
        assert client.post(base,json={"scene":incomplete}).status_code==422
        assert client.put(path,json=dict(scene=scene,revision=1)).json()["revision"]==2
        assert client.put(path,json=dict(scene=scene,revision=1)).status_code==409
        assert client.delete(path+"?revision=1").status_code==409
        assert client.put(url,json=dict(scene=scene,previous_version=1)).is_success
        ref = dict(draft_id=did,revision=2)
        assert client.put(url,json=dict(scene=scene,previous_version=1,draft=ref)).status_code==409
        assert client.get(path).json()["head_version"]==1
        person = dict(login="user_b",password="synthetic-pass-b")
        assert client.post("/api/v2/users",json=dict(person,role="engineer")).is_success
        client.cookies.clear()
        assert client.post("/api/auth/login",json=person).is_success
        client.headers["X-H2G-CSRF"]=client.get("/api/auth/me").json()["user"]["csrf"]
        assert client.get(base).json()["drafts"]==[]
        assert client.get(path).status_code==404
        assert client.delete(path+"?revision=2").status_code==409
        assert client.put(path,json=dict(scene=scene,revision=2)).status_code==409
        assert client.post(base,json=dict(scene=scene,draft=ref)).status_code==409
        new = client.post(drafts,json=dict(scene=dict(name="",nodes=[]))).json()
        ref = dict(draft_id=new["draft_id"],revision=1)
        assert client.post(base,json=dict(scene=scene,draft=ref)).is_success
        assert client.get(base).json()["drafts"]==[]
