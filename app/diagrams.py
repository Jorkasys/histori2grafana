"""Локальные схемы и согласованный с Canvas срез данных на заданный момент."""
import json
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from . import dashboards, diagram_canvas as canvas_view
from .diagram_details import details
from .diagram_images import MAX_TOTAL, normalize_image
from .diagram_rules import Color, ColorRule, Condition, Key, evaluate, numeric_signals

Title = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^<>$\[\]\p{Cc}]+$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Layer(Strict):
    id: Key
    name: Title
    locked: bool = False
    visible: bool = True


class DraftNode(Strict):
    id: Key
    kind: Literal["object", "label", "value", "gauge", "circle", "diamond", "ellipse", "image"]
    image: str | None = Field(default=None, max_length=90000)
    label: str = Field(max_length=64)
    layer: Key = 1
    group: Key | None = None
    x: int = Field(ge=0, le=820)
    y: int = Field(ge=0, le=470)
    color: Color = "#237eb3"
    colors: list[ColorRule] = Field(default_factory=list, max_length=5)
    visible_when: Condition | None = None
    fill_from: Key | None = None
    source: Literal["tag", "calc", "state"] | None = None
    key: Key | None = None
    age: int = Field(default=300, ge=1, le=31536000)
    low: float = 0
    high: float = 100
    child: Key | None = None
    asset_id: Key | None = None

    @model_validator(mode="after")
    def check_image(self):
        if self.image is not None:
            if self.kind != "image":
                raise ValueError("Изображение можно прикрепить только к элементу изображения")
            self.image = normalize_image(self.image)
        return self


class Node(DraftNode):
    label: Title

    @model_validator(mode="after")
    def check(self):
        if self.kind == "image" and not self.image:
            raise ValueError("Выберите изображение")
        if self.source == "state" and self.asset_id is not None:
            raise ValueError("Для состояния объект уже задан источником")
        if bool(self.source) != bool(self.key):
            raise ValueError("Укажите источник значения")
        if self.high <= self.low or (self.kind == "gauge" and self.source == "state"):
            raise ValueError("Шкале нужны число и возрастающий диапазон")
        return self


class Link(Strict):
    start: Key
    end: Key
    active_when: Condition | None = None
    direction_from: Key | None = None
    deadband: float = Field(default=0, ge=0)


class Drawing(Strict):
    name: str = Field(max_length=64)
    layers: list[Layer] = Field(default_factory=lambda: [Layer(id=1, name="Основной")],
                                min_length=1, max_length=12)
    nodes: list[DraftNode] = Field(max_length=48)
    links: list[Link] = Field(default_factory=list, max_length=96)

    @model_validator(mode="after")
    def check(self):
        if sum(len(n.image or "") for n in self.nodes) > MAX_TOTAL:
            raise ValueError("Превышен общий объём изображений схемы")
        ids = {n.id for n in self.nodes}
        if len(ids) != len(self.nodes):
            raise ValueError("Повторяется номер элемента")
        layers = {layer.id for layer in self.layers}
        if len(layers) != len(self.layers) or any(n.layer not in layers for n in self.nodes):
            raise ValueError("Проверьте номера слоёв")
        groups = {}
        for node in self.nodes:
            if node.group:
                groups.setdefault(node.group, []).append(node.layer)
        if any(len(group) < 2 or len(set(group)) != 1 for group in groups.values()):
            raise ValueError("Группа должна содержать минимум два элемента одного слоя")
        pairs = set()
        for edge in self.links:
            pair = edge.start, edge.end
            if (pair in pairs or edge.start == edge.end or
                    edge.start not in ids or edge.end not in ids):
                raise ValueError("Проверьте соединения")
            pairs.add(pair)
        return self


class Scene(Drawing):
    name: Title
    nodes: list[Node] = Field(min_length=1, max_length=48)

    @model_validator(mode="after")
    def check_rules(self):
        numeric_signals(self)
        return self

    def visible(self):
        nodes = [n for layer in self.layers if layer.visible for n in self.nodes if n.layer == layer.id]
        ids = {n.id for n in nodes}
        links = [edge for edge in self.links if edge.start in ids and edge.end in ids]
        return self.model_copy(update={"nodes": nodes, "links": links})


class ImageImport(Strict):
    image: str = Field(max_length=90000)


class DraftRef(Strict):
    draft_id: Key
    revision: Key


class Draft(Strict):
    scene: Drawing
    diagram_id: Key | None = None
    base_version: Key | None = None
    head_version: Key | None = None
    revision: Key | None = None


class Save(Strict):
    scene: Scene
    previous_version: Key | None = None
    draft: DraftRef | None = None


async def discard(conn, owner, ref, diagram_id=None, version=None):
    removed = await conn.fetchval("""
        DELETE FROM diagram_draft WHERE user_id=$1 AND draft_id=$2 AND revision=$3
            AND ($4::int IS NULL OR (diagram_id=$4 AND head_version=$5))
        RETURNING draft_id
    """, owner, ref.draft_id, ref.revision, diagram_id, version)
    if not removed:
        raise HTTPException(409, "Черновик изменён или удалён. Обновите список.")


async def check_refs(conn, scene, key):
    numeric = numeric_signals(scene)
    scales = [n.key for n in scene.nodes if (n.kind == "gauge" or n.id in numeric) and n.source == "tag"]
    if scales and await conn.fetchval(
            "SELECT EXISTS(SELECT FROM tag WHERE tag_id=ANY($1::int[]) AND datatype='string')", scales):
        raise HTTPException(422, "Для шкалы или числового правила нужен числовой тег")
    for source, table, column in (("tag", "tag", "tag_id"), ("calc", "calculation", "calculation_id"),
                                  ("state", "asset", "asset_id"), ("child", "diagram", "diagram_id")):
        ids = {n.child for n in scene.nodes if n.child} if source == "child" else {
            n.key for n in scene.nodes if n.source == source}
        if source == "state":
            ids.update(n.asset_id for n in scene.nodes if n.asset_id)
        if source == "child" and key in ids:
            raise HTTPException(422, "Схема ссылается на себя")
        if ids and len(ids) != await conn.fetchval(
                f"SELECT count(*) FROM {table} WHERE {column}=ANY($1::int[])", list(ids)):
            raise HTTPException(422, "Источник, объект или дочерняя схема не найдены")


async def load(conn, key, version=None):
    row = await conn.fetchrow("""
        SELECT v.version, v.definition, d.version AS current_version
        FROM diagram d JOIN diagram_version v USING(diagram_id)
        WHERE d.diagram_id=$1 AND v.version=coalesce($2::integer,d.version)
    """, key, version)
    if not row:
        raise HTTPException(404, "Версия схемы не найдена")
    return {"diagram_id": key, "version": row["version"], "current_version": row["current_version"],
            "scene": json.loads(row["definition"])}


def sample(node):
    # Все переменные SQL — целые идентификаторы и интервалы из проверенной модели.
    if node.source == "tag":
        return f"""
            SELECT v.ts, coalesce(v.value::text, v.value_text) AS val,
                   CASE WHEN v.quality IS DISTINCT FROM 0 THEN 'bad'
                        WHEN s.synced_from IS NULL OR v.ts < s.synced_from
                          OR s.synced_until IS NULL OR s.synced_until < t.at - interval '90 seconds'
                          OR v.ts > s.synced_until THEN 'unsynced'
                        ELSE 'good' END AS status
            FROM tag_value v LEFT JOIN tag_sync s USING(tag_id)
            WHERE v.tag_id={node.key} AND v.ts<=t.at ORDER BY v.ts DESC LIMIT 1"""
    if node.source == "calc":
        return f"""
            SELECT ends_at AS ts, value::text AS val,
                   CASE WHEN quality='GOOD' THEN 'good' ELSE 'incomplete' END AS status
            FROM h2g_metric_windows WHERE calculation_id={node.key} AND ends_at<=t.at
            ORDER BY ends_at DESC LIMIT 1"""
    return f"""
        SELECT least(t.at,ends_at) AS ts, name AS val, kind AS status
        FROM h2g_events WHERE asset_id={node.key} AND kind<>'alarm' AND starts_at<=t.at
          AND (ends_at>t.at OR (active AND t.at-ends_at<interval '90 seconds'))
        ORDER BY starts_at DESC LIMIT 1"""


def snapshot_sql(scene, *, canvas=False):
    at = "$__timeTo()::timestamptz" if canvas else "coalesce($1::timestamptz,now())"
    fields = ["t.at AS sampled_at"]
    joins = []
    for node in scene.nodes:
        if not node.source:
            continue
        i = node.id
        joins.append(f"""LEFT JOIN LATERAL (
            SELECT ts, val, CASE
                WHEN status IN ('bad','unknown','unsynced','incomplete') THEN status
                WHEN val IS NULL OR val IN ('NaN','Infinity','-Infinity') THEN 'missing'
                WHEN ts<t.at-interval '{node.age} seconds' THEN 'stale'
                ELSE status END AS status
            FROM ({sample(node)}) sample
        ) r{i} ON true""")
        status = f"coalesce(r{i}.status,'missing')"
        value = f"CASE WHEN {status} IN ('good','run','wait','stop','alarm','other') THEN r{i}.val"
        fields.extend([f"{status} AS s{i}", f"r{i}.ts AS t{i}", f"{value} END AS n{i}"])
    query = "SELECT " + ", ".join(fields) + f" FROM (SELECT {at} AS at) t " + "\n".join(joins)
    return canvas_view.projection(scene, query) if canvas else query


def canvas_boxes(scene):
    """Именованные области позволяют Canvas перестраивать стрелки при масштабировании."""
    boxes = {}
    nodes = {n.id: n for n in scene.nodes}
    for n in scene.nodes:
        boxes[n.id] = {
            "name": f"Блок {n.id}", "type": "ellipse" if n.kind in ("circle", "ellipse") else "rectangle",
            "placement": {"top": n.y, "left": n.x, "width": 180, "height": 90},
            "config": {"text": {"mode": "fixed", "fixed": ""}},
            "background": {"color": {"fixed": "transparent"}},
            "border": {"color": canvas_view.node_color(n), "width": 2 if n.kind != "label" else 0},
            "connections": [],
        }
    for edge in scene.links:
        a, b = nodes[edge.start], nodes[edge.end]
        bound = canvas_view.dynamic(edge, nodes)
        name = f"{a.id}_{b.id}"
        dx, dy = b.x - a.x, b.y - a.y
        if abs(dx) >= 205 or dy == 0:
            x, y = (1 if dx >= 0 else -1), 0
        else:
            x, y = 0, (-1 if dy > 0 else 1)
        boxes[a.id]["connections"].append({
            "source": {"x": x, "y": y}, "target": {"x": -x, "y": -y},
            "targetName": boxes[b.id]["name"], "path": "straight",
            "color": {"field": f"e{name}"} if bound else {"fixed": canvas_view.LINE},
            "size": {"fixed": 2, "min": 1, "max": 10},
            "direction": ({"mode": "field", "field": f"d{name}", "fixed": "none"} if bound
                          else {"mode": "fixed", "fixed": "forward"}),
        })
    return list(boxes.values())


async def dashboard(conn, key, version, local_port=None):
    latest = await load(conn, key)
    if latest["version"] != version:
        raise HTTPException(409, "Схема изменилась. Сначала откройте последнюю версию.")
    scene = Scene.model_validate(latest["scene"]).visible()
    if not scene.nodes:
        raise HTTPException(422, "Для публикации нужен хотя бы один видимый элемент")
    title = f"{scene.name} · схема #{key}"
    panel = dashboards.panel(f"{scene.name} · версия {version}", snapshot_sql(scene, canvas=True),
                             "canvas", height=19)
    panel["options"]["zoomToContent"] = True
    url = f"http://127.0.0.1:{local_port}/#/diagrams?id={key}&version={version}&at=" + "${__to:date:iso}"
    boxes = canvas_boxes(scene)
    elements = boxes.copy()
    for n, box in zip(scene.nodes, boxes):
        if local_port:
            box["links"] = [{"title": "Открыть в приложении", "url": f"{url}&node={n.id}",
                             "targetBlank": True, "oneClick": True}]
        has_value = n.source or n.fill_from
        for reading in ([False, True] if has_value else [False]):
            name = ("Значение " if reading else "Подпись ") + str(n.id)
            field = f"n{n.id}" if reading else f"l{n.id}" if n.visible_when else None
            text = ({"mode": "field", "field": field} if field
                    else {"mode": "fixed", "fixed": n.label})
            top = n.y + (38 if reading else 0)
            elements.append({
                "name": name, "type": "metric-value",
                "placement": {"top": top, "left": n.x, "width": 180, "height": 42 if has_value else 90},
                "config": {"text": text, "size": 20 if reading else 16,
                           "color": {"fixed": "text"} if reading else canvas_view.node_color(n)}})
            if local_port:
                elements[-1]["links"] = box["links"]
    panel["options"]["root"]["elements"] = elements
    canvas_view.configure(panel, scene)
    board = dashboards.build(f"h2g-diagram-{key}", title, "diagram", [panel])
    board["description"] = canvas_view.description(scene)
    if local_port:
        board["links"] = [{"type": "link", "title": "Схема на этой машине",
                           "url": url, "targetBlank": True}]
        board["description"] += " Нажмите на элемент, чтобы открыть его в приложении на этой машине."
    else:
        board["description"] += " Полная схема доступна в локальном приложении."
    panel["description"] = board["description"]
    return board


async def read_snapshot(conn, scene, at):
    visible = scene.visible()
    await conn.execute("SET LOCAL statement_timeout='5s'")
    data = dict(await conn.fetchrow(snapshot_sql(visible), at))
    data["visual"] = evaluate(visible, data)
    return data


def router(db):
    api = APIRouter(prefix="/api/v2/diagrams")

    @api.get("")
    async def listing(request: Request):
        async with db.acquire() as conn:
            drafts = await conn.fetch("""
                SELECT draft_id,revision,diagram_id,base_version,head_version,updated_at,
                       definition->>'name' AS name
                FROM diagram_draft WHERE user_id=$1 ORDER BY updated_at DESC
            """, request.state.user["user_id"])
            return {"drafts": [dict(row) for row in drafts], "items": [dict(row) for row in await conn.fetch("""
                SELECT diagram_id, version, name, created_at FROM diagram
                JOIN diagram_version USING(diagram_id,version) ORDER BY created_at DESC, diagram_id
            """)]}

    @api.post("/preview")
    async def preview(scene: Scene, at: AwareDatetime | None = Query(None)):
        async with db.acquire() as conn, conn.transaction():
            await check_refs(conn, scene, None)
            return await read_snapshot(conn, scene, at)

    @api.post("/images")
    def prepare_image(body: ImageImport):
        try:
            return {"image": normalize_image(body.image)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.get("/drafts/{key}")
    async def read_draft(key: Key, request: Request):
        async with db.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT draft_id,revision,diagram_id,base_version,head_version,updated_at,definition
                FROM diagram_draft WHERE user_id=$1 AND draft_id=$2
            """, request.state.user["user_id"], key)
        if not row:
            raise HTTPException(404, "Черновик не найден")
        item = dict(row)
        item["scene"] = json.loads(item.pop("definition"))
        return item

    @api.post("/drafts", status_code=201)
    async def new_draft(body: Draft, request: Request):
        async with db.acquire() as conn:
            if body.diagram_id is None:
                if body.base_version or body.head_version:
                    raise HTTPException(422, "У новой схемы нет версии")
            elif not (body.base_version and body.head_version and body.base_version <= body.head_version
                      and await conn.fetchval("""
                          SELECT true FROM diagram_version b JOIN diagram_version h USING(diagram_id)
                          WHERE diagram_id=$1 AND b.version=$2 AND h.version=$3
                      """, body.diagram_id, body.base_version, body.head_version)):
                raise HTTPException(422, "Проверьте версию исходной схемы")
            return dict(await conn.fetchrow("""
                INSERT INTO diagram_draft(user_id,diagram_id,base_version,head_version,definition)
                VALUES($1,$2,$3,$4,$5) RETURNING draft_id,revision,updated_at
            """, request.state.user["user_id"], body.diagram_id, body.base_version,
                body.head_version, body.scene.model_dump_json()))

    @api.put("/drafts/{key}")
    async def update_draft(key: Key, body: Draft, request: Request):
        async with db.acquire() as conn:
            row = await conn.fetchrow("""
                UPDATE diagram_draft SET definition=$4,updated_at=now(),revision=revision+1
                WHERE user_id=$1 AND draft_id=$2 AND revision=$3 RETURNING draft_id,revision,updated_at
            """, request.state.user["user_id"], key, body.revision, body.scene.model_dump_json())
        if not row:
            raise HTTPException(409, "Черновик изменён в другой вкладке. Сохраните отдельную копию.")
        return dict(row)

    @api.delete("/drafts/{key}")
    async def delete_draft(key: Key, revision: Key, request: Request):
        async with db.acquire() as conn:
            await discard(conn, request.state.user["user_id"], DraftRef(draft_id=key, revision=revision))
        return {"ok": True}

    @api.get("/{key}")
    async def get_diagram(key: Key, version: Key | None = None):
        async with db.acquire() as conn:
            return await load(conn, key, version)

    @api.get("/{key}/versions")
    async def history(key: Key):
        async with db.acquire() as conn:
            return {"items": [dict(row) for row in await conn.fetch("""
                SELECT version,name,created_at FROM diagram_version
                WHERE diagram_id=$1 ORDER BY version DESC
            """, key)]}

    @api.get("/{key}/snapshot")
    async def snapshot(key: Key, version: Key, at: AwareDatetime | None = Query(None)):
        async with db.acquire() as conn, conn.transaction():
            scene = Scene.model_validate((await load(conn, key, version))["scene"])
            return await read_snapshot(conn, scene, at)

    @api.get("/{key}/details")
    async def inspect_node(key: Key, version: Key, node_id: Key, at: AwareDatetime):
        async with db.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
            await conn.execute("SET LOCAL statement_timeout='5s'")
            scene = Scene.model_validate((await load(conn, key, version))["scene"]).visible()
            node = next((n for n in scene.nodes if n.id == node_id), None)
            if not node:
                raise HTTPException(404, "Элемент схемы недоступен")
            if node.visible_when:
                data = await read_snapshot(conn, scene, at)
                if data["visual"]["nodes"][str(node_id)]["visible"] is False:
                    raise HTTPException(404, "Элемент скрыт на выбранный момент")
            return await details(conn, node, at)

    async def save(key, body, request):
        async with db.acquire() as conn, conn.transaction():
            if body.draft:
                await discard(conn, request.state.user["user_id"], body.draft, key, body.previous_version)
            await check_refs(conn, body.scene, key)
            if key is None:
                key = await conn.fetchval("INSERT INTO diagram(version) VALUES(1) RETURNING diagram_id")
                version = 1
            else:
                version = await conn.fetchval("""
                    UPDATE diagram SET version=version+1 WHERE diagram_id=$1 AND version=$2
                    RETURNING version
                """, key, body.previous_version)
                if not version:
                    raise HTTPException(409, "Схема уже изменена. Сохраните свою копию под другим именем.")
            await conn.execute("""
                INSERT INTO diagram_version(diagram_id,version,name,definition)
                VALUES($1,$2,$3,$4)
            """, key, version, body.scene.name, body.scene.model_dump_json())
            return await load(conn, key)

    @api.post("")
    async def create(body: Save, request: Request):
        if body.previous_version is not None:
            raise HTTPException(422, "Для новой схемы не указывайте предыдущую версию")
        return await save(None, body, request)

    @api.put("/{key}")
    async def update(key: Key, body: Save, request: Request):
        return await save(key, body, request)

    return api
