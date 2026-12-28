"""Публикация через локальную папку provisioning, без учётных данных Grafana."""
import asyncio
import hashlib
import json
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import dashboards as boards, grafana, event_dashboard, diagrams

UID = re.compile(r"h2g-(?:balance|overview|investigate|compare|metric|copy|sources|quality|events|diagram)-[a-z0-9]{1,16}")


class Publish(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    template: str
    diagram_id: diagrams.Key | None = None
    diagram_version: diagrams.Key | None = None
    balance_id: int | None = Field(default=None, gt=0, le=2147483647)
    asset_id: int | None = Field(default=None, gt=0, le=2147483647)
    title: str = Field(default="", max_length=100)
    panels: list[boards.Panel] = Field(default_factory=list, max_length=12)
    replace_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    user_copy: bool = Field(default=False, alias="copy")


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


def read_board(path):
    payload = path.read_bytes()
    item = json.loads(payload)
    if (not isinstance(item,dict) or item.get("uid") != path.stem
            or not isinstance(item.get("tags"),list) or "historian2grafana" not in item["tags"]
            or not isinstance(item.get("title"),str) or not isinstance(item.get("version"),int)
            or ("copy" if path.stem.startswith("h2g-copy-") else "managed") not in item["tags"]):
        raise ValueError("Файл с этим UID не принадлежит генератору")
    return {"uid":path.stem, "title":item["title"], "copy":"copy" in item["tags"],
            "revision":digest(payload), "path":f"/d/{path.stem}/", "version":item.get("version",1)}


def inventory(folder):
    items, invalid = [], []
    for path in folder.glob("h2g-*.json"):
        if UID.fullmatch(path.stem):
            try:
                items.append(read_board(path))
            except (ValueError, OSError):
                invalid.append(path.name)
    return sorted(items,key=lambda b: b["title"].casefold()), sorted(invalid)


def store_board(folder, board, expected):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (board["uid"]+".json")
    if path.exists():
        previous = read_board(path)
        if previous["copy"] or previous["revision"] != expected:
            raise HTTPException(409, "Дашборд уже существует или изменился. Обновите список и подтвердите замену.")
        board["version"] = previous["version"]+1
        history = folder / ".history" / path.stem
        history.mkdir(parents=True, exist_ok=True)
        backup = history / f"{previous['version']}-{expected}.bak"
        if not backup.exists():
            backup.write_bytes(path.read_bytes())
        if digest(backup.read_bytes()) != expected:
            raise ValueError("Изменился исходный файл дашборда")
    else:
        if expected:
            raise HTTPException(409, "Дашборд удалён. Обновите список.")
        if len(list(folder.glob("h2g-*.json"))) >= grafana.MAX_DASHBOARDS:
            raise ValueError("Исчерпан лимит сохранённых дашбордов")
        board["version"] = 1
    temp = folder / (uuid.uuid4().hex+".tmp")
    try:
        temp.write_text(json.dumps(board, ensure_ascii=False, indent=1), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return read_board(path)


async def prepare(conn, body):
    if body.template == "diagram":
        if not body.diagram_id or not body.diagram_version or body.panels or body.user_copy:
            raise ValueError("Выберите сохранённую схему")
        return await diagrams.dashboard(conn, body.diagram_id, body.diagram_version), None
    name = boards.TEMPLATES.get(body.template)
    if not name:
        raise ValueError("Выберите шаблон")
    key = body.balance_id
    detail = None
    if body.template in boards.BALANCE_BOARDS:
        row = await conn.fetchrow("SELECT * FROM h2g_balance_catalog WHERE calculation_id=$1", key)
        if row is None:
            raise ValueError("Выберите активный баланс")
        uid = f"h2g-{body.template}-{key}"
        title = f"{name} · {row['name']}"
        items = list(boards.balance_panels(body.template, key, row["unit"]))
        if body.template != "investigate":
            detail = boards.build(f"h2g-investigate-{key}", f"{boards.TEMPLATES['investigate']} · {row['name']}",
                                  "investigate", list(boards.balance_panels("investigate",key,row["unit"])),key)
    elif body.template=="events":
        key = None
        row = await conn.fetchrow("""
            SELECT a.name,c.definition FROM event_current c JOIN asset a USING(asset_id)
            WHERE c.enabled AND c.asset_id=$1
        """,body.asset_id)
        if not row:
            raise ValueError("Выберите объект с активными правилами")
        uid = f"h2g-events-{body.asset_id}"
        title = f"{name} · {row['name']} · #{body.asset_id}"
        items = list(event_dashboard.panels(body.asset_id,json.loads(row["definition"])))
    else:
        key = None
        uid = f"h2g-{body.template}-1"
        title = name
        items = []
        if body.template == "metric":
            if not body.title or not body.panels:
                raise ValueError("Укажите название и добавьте показатель")
            uid = "h2g-metric-"+digest(body.title.casefold().encode())[:16]
        else:
            items.extend(boards.health_panels(body.template))
    for panel in body.panels:
        row = await conn.fetchrow("""
            SELECT c.name,c.version,v.options->>'unit' AS unit FROM calculation c
            JOIN calculation_version v USING(calculation_id,version) WHERE c.enabled AND c.calculation_id=$1
        """, panel.calculation_id)
        if row is None:
            raise ValueError("Расчёт недоступен")
        if panel.calendar_id and not await conn.fetchval(
                "SELECT true FROM calendar WHERE calendar_id=$1 AND NOT archived", panel.calendar_id):
            raise ValueError("Выберите действующий календарь")
        items.append(boards.metric_panel(panel,row["name"],row["unit"],row["version"]))
    title = body.title or title
    if body.user_copy:
        uid = "h2g-copy-"+uuid.uuid4().hex[:16]
        title += " · копия "+uid[-6:]
    board = boards.build(uid,title,body.template,items,key,body.user_copy)
    if body.template=="events":
        event_dashboard.configure(board,body.asset_id)
    return board, detail


def router(db, folder: Path):
    api = APIRouter(prefix="/api/v2/dashboards")

    @api.get("")
    async def listing():
        async with db.acquire() as conn:
            metrics = await conn.fetch("""
                SELECT c.calculation_id,c.name,v.options->>'unit' AS unit
                FROM calculation c JOIN calculation_version v USING(calculation_id,version)
                WHERE c.enabled ORDER BY c.name
            """)
        items, invalid = await asyncio.to_thread(inventory,folder)
        return {"items":items, "invalid":invalid, "templates":boards.TEMPLATES,
                "metrics":[dict(r) for r in metrics]}

    @api.post("/preview")
    @api.post("")
    async def publish(body: Publish, request: Request):
        try:
            async with db.acquire() as conn, conn.transaction():
                board, detail = await prepare(conn, body)
                if body.template == "diagram" and db.settings.grafana_host in ("127.0.0.1", "localhost"):
                    url = (f"http://127.0.0.1:{db.settings.port}/#/diagrams?id={body.diagram_id}"
                           f"&version={body.diagram_version}&at=" + "${__to:date:iso}")
                    board["links"] = [{"type": "link", "title": "Схема на этой машине",
                                       "url": url, "targetBlank": True}]
                if request.url.path.endswith("/preview"):
                    return {"uid":board["uid"], "title":board["title"],
                            "limitations":board.get("description", ""), "panels":[
                        {"title":p["title"],"type":p["type"]} for p in board["panels"]]}
                await conn.execute("SELECT pg_advisory_xact_lock(81002752)")
                existing = await asyncio.to_thread(grafana.saved_dashboards,folder)
                if any(b["uid"]!=board["uid"] and b["title"].casefold()==board["title"].casefold()
                       for b in existing):
                    raise HTTPException(409,"Это название уже используется в папке Grafana")
                new_detail = detail and not (folder / (detail["uid"]+".json")).exists()
                if detail and not new_detail:
                    await asyncio.to_thread(read_board, folder / (detail["uid"]+".json"))
                current = next((b for b in existing if b["uid"] == board["uid"]),None)
                if current or body.replace_revision:
                    if not current or body.replace_revision != (await asyncio.to_thread(
                            read_board, folder / (board["uid"]+".json")))["revision"]:
                        raise HTTPException(409,"Дашборд изменился. Обновите список и подтвердите замену.")
                if new_detail:
                    if any(b["title"].casefold()==detail["title"].casefold() for b in [board,*existing]):
                        raise HTTPException(409,"Название дашборда расследования уже занято")
                    if len(existing)+1+int(not current)>grafana.MAX_DASHBOARDS:
                        raise ValueError("Недостаточно места для двух дашбордов")
                    await asyncio.to_thread(store_board,folder,detail,None)
                return await asyncio.to_thread(store_board,folder,board,body.replace_revision)
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500,"Проверьте доступ приложения к каталогу дашбордов") from exc

    return api
