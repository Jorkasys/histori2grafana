from dataclasses import replace
from datetime import timedelta

import pytest
from pydantic import ValidationError

from app.diagram_rules import evaluate
from app.diagrams import Scene, canvas_boxes, snapshot_sql
from app.diagram_canvas import configure, description, projection
from app.historian import Tag
from app.main import create_app
from conftest import admin_client
from test_balance import START, END


def example(key=1):
    return dict(name="A", nodes=[
        dict(id=1, label="A", x=1, y=1, kind="value", source="tag", key=key),
        dict(id=2, label="B", x=300, y=1, kind="ellipse", low=-4, high=4, fill_from=1,
             colors=[dict(signal=1, op="ge", value="2", color="#abcd12"),
                     dict(signal=1, op="gt", value="0", color="#012345")],
             visible_when=dict(signal=1, op="ne", value="1"))],
        links=[dict(start=1, end=2, direction_from=1, deadband=0.1)])


@pytest.mark.parametrize("value,direction,fill,visible,color", [
    ("2","forward",.75,True,"#abcd12"), ("1","forward",.625,False,"#012345"),
    ("20","forward",1,True,"#abcd12"), ("-20","reverse",0,True,None),
    ("0","inactive",.5,True,None), ("-0.1","inactive",.4875,True,None),
])
def test_numeric_rules(value, direction, fill, visible, color):
    result = evaluate(Scene(**example()), {"n1":value, "s1":"good"})
    assert result["links"]["1:2"] == direction
    style = result["nodes"]["2"]
    assert style["visible"] is visible and style.get("color")==color
    assert style["fill"] == pytest.approx(fill)


@pytest.mark.parametrize("status", ["stale", "bad", "incomplete", "unknown", "missing", "unsynced"])
def test_quality_is_not_zero(status):
    result = evaluate(Scene(**example()), {"n1":"0", "s1":status})
    assert result["nodes"]["2"] == dict(visible=None, color=None, unknown_rule=0, fill=None)
    assert result["links"]["1:2"] == "unknown"


def test_state_condition_and_independent_direction():
    doc = example()
    doc["nodes"].append(dict(id=3,label="C",x=600,y=30,kind="label",source="state",key=9))
    doc["links"][0]["active_when"] = dict(signal=3, op="is", value="A")
    scene = Scene(**doc)
    data = {"n1":"-2","s1":"good","n3":"A","s3":"run"}
    assert evaluate(scene,data)["links"]["1:2"] == "reverse"
    assert evaluate(scene,dict(data,n3="B"))["links"]["1:2"] == "inactive"
    assert evaluate(scene,dict(data,s3="unknown"))["links"]["1:2"] == "unknown"
    assert canvas_boxes(scene)[0]["connections"][0]["direction"]["field"] == "d1_2"
    assert evaluate(scene,dict(data,n1="NaN"))["links"]["1:2"] == "unknown"


def test_color_priority_and_fill_limits():
    doc = example()
    doc["nodes"][1].update(low=-1e308, high=1e308)
    doc["nodes"][0].update(colors=[dict(signal=1,op="gt",value="0",color="#112233"),
                                   dict(signal=1,op="gt",value="1",color="#123456")])
    data = {"n1":"2","s1":"good"}
    visual = evaluate(Scene(**doc), data)
    assert visual["nodes"]["1"]["rule"]==0
    assert visual["nodes"]["2"]["fill"]==.5
    doc["nodes"][0]["colors"][0]["value"]="10"
    assert evaluate(Scene(**doc), data)["nodes"]["1"]["rule"]==1


def test_invalid_rules():
    for changes in (dict(fill_from=3), dict(fill_from=2), dict(kind="image"),
                    dict(visible_when=dict(signal=1,op="gt",value="nan")),
                    dict(visible_when=dict(signal=1,op="bad",value="0")),
                    dict(colors=[dict(signal=1,op="is",value="A",color="bad")])):
        scene = example()
        scene["nodes"][1].update(changes)
        with pytest.raises(ValidationError):
            Scene(**scene)
    for changes in (dict(deadband=-1),dict(direction_from=2)):
        scene = example()
        scene["links"][0].update(changes)
        with pytest.raises(ValidationError):
            Scene(**scene)


def test_archive_preview_and_published_rules(test_settings,tmp_path):
    app = create_app(replace(test_settings,dashboards_dir=str(tmp_path/"boards")))
    base = "/api/v2/diagrams"

    async def seed():
        db = app.state.db
        ids = await db.upsert_tags([Tag("A"),Tag("B",datatype="string")])
        key = ids["A"]
        await db.write_window([key], START, END, [
            (START+timedelta(seconds=10),key,-2,None,0), (END,key,2,None,1)])
        return ids

    with admin_client(app) as client:
        keys = client.portal.call(seed)
        scene = example(keys["A"])
        at = {"at":(START+timedelta(seconds=15)).isoformat()}
        preview = client.post(base+"/preview",params=at,json=scene)
        assert preview.is_success,preview.text
        assert client.get(base).json()["items"] == []
        assert client.post(base+"/preview",json=example(keys["B"])).status_code==422
        assert client.post(base,json={"scene":example(keys["B"])}).status_code==422
        key = client.post(base,json={"scene":scene}).json()["diagram_id"]
        url = f"{base}/{key}/snapshot"
        data = client.get(url, params=dict(at,version=1)).json()
        assert data==preview.json()
        assert data["visual"]["links"]["1:2"]=="reverse"
        assert data["visual"]["nodes"]["2"]["fill"]==.25
        bad = client.get(url,params={"at":END.isoformat(),"version":1}).json()
        assert bad["visual"]["links"]["1:2"]=="unknown"

        async def canvas(at):
            async with app.state.db.acquire() as conn, conn.transaction():
                await conn.execute("SET LOCAL ROLE h2g_test_reader")
                sql = snapshot_sql(Scene(**example(keys["A"])), canvas=True)
                return await conn.fetchrow(sql.replace("$__timeTo()", "$1"), at)

        first = client.portal.call(canvas, START+timedelta(seconds=15))
        assert first["n2"]=="25.0 %" and first["d1_2"]==-1
        last = client.portal.call(canvas, END)
        assert last["n1"]=="Плохое качество" and last["e1_2"]==1 and last["d1_2"]==0
        scene["layers"]=[dict(id=1,name="A"),dict(id=2,name="B",visible=False)]
        scene["nodes"][0]["layer"]=2
        hidden = client.post(base+"/preview",params=at,json=scene).json()
        assert "n1" not in hidden and hidden["visual"]["nodes"]["2"]["visible"] is None
        assert not hidden["visual"]["links"]
        spec=dict(template="diagram",diagram_id=key,diagram_version=1)
        assert "Активная связь" in client.post("/api/v2/dashboards/preview",json=spec).json()["limitations"]


def test_canvas_projection(test_settings):
    app = create_app(test_settings)
    doc = example()
    doc["nodes"].append(dict(id=3, label="C", x=600, y=40, kind="label", source="state", key=9))
    text = "А' $__timeTo() $$"
    doc["links"][0]["active_when"] = dict(signal=3, op="is", value=text)
    scene = Scene(**doc)

    async def verify():
        async with app.state.db.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL ROLE h2g_test_reader")
            query = projection(scene, '''SELECT now() sampled_at, $1::text n1, 'good' s1,
                                          $2::text n3, 'run' s3''')
            assert text not in query
            for raw, state, code, direction, color, percent in [
                ("2", text, 3, 1, 1, "75.0 %"),
                ("0.1", text, 2, 0, 2, "51.3 %"),
                ("1", text, 0, 0, -2, " "),
                ("-2", text, 4, -1, 0, "25.0 %"),
                ("-2", None, 1, 0, 0, "25.0 %"),
                ("-2", "B", 2, 0, 0, "25.0 %"),
                ("-20", text, 4, -1, 0, "0.0 %"),
                ("20", text, 3, 1, 1, "100.0 %"),
                ("invalid", text, 1, 0, -1, "— %"),
                (None, text, 1, 0, -1, "— %"),
            ]:
                row = await conn.fetchrow(query, raw, state)
                assert (row["e1_2"],row["d1_2"],row["c2"],row["n2"]) == (code,direction,color,percent)
                assert (row["l2"]=="Скрыто") == (code==0)
            sub = scene.model_copy(update={"nodes":[scene.nodes[1]],"links":[]})
            sql = snapshot_sql(sub,canvas=True).replace("$__timeTo()", "$1")
            assert "tag_value" not in sql
            row = await conn.fetchrow(sql, START)
            assert row["l2"]=="? B" and row["c2"]==-1 and row["n2"]=="— %"

    with admin_client(app) as client:
        client.portal.call(verify)


def test_canvas_fields_match_rules():
    scene = Scene(**example())
    boxes = canvas_boxes(scene)
    assert boxes[1]["type"] == "ellipse"
    assert boxes[1]["border"]["color"] == {"field": "c2"}
    edge = boxes[0]["connections"][0]
    assert edge["color"] == {"field": "e1_2"}
    assert edge["direction"] == {"mode":"field", "field":"d1_2", "fixed":"none"}
    panel = {"fieldConfig": {"overrides": []}}
    configure(panel, scene)
    overrides = panel["fieldConfig"]["overrides"]
    palettes = {o["matcher"]["options"]: next(p["value"]["steps"] for p in o["properties"]
                if p["id"]=="thresholds") for o in overrides}
    assert [step["color"] for step in palettes["c2"][-2:]] == ["#abcd12", "#012345"]
    assert palettes["e1_2"][0]["color"] == "transparent"
    assert len({step["color"] for step in palettes["e1_2"]})==4
    notes = description(scene)
    assert "Скрыто" in notes and "процентах" in notes and "Изображения" not in notes
