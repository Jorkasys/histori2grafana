"""Версии направленных связей объектов. Описание связи не подтверждает движение."""
import json
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import Field, model_validator

from .material_balance import Component, Finite, Key, Label, Model, Positive, VOLUME


class Condition(Model):
    tag_id: Key
    op: Literal["gt", "ge", "lt", "le", "eq", "ne"]
    value: Finite


class Definition(Model):
    name: Label
    start_id: Key
    end_id: Key
    material_id: Key
    material_effective: date
    direction: Literal["forward", "both"] = "forward"
    tag_id: Key
    method: Literal["flow", "counter", "events"]
    unit: Label
    factor: Positive = 1
    counter_mode: Literal["strict", "zero", "wrap", "correction"] = "strict"
    modulus: Positive | None = None
    available_when: Condition | None = None
    active_when: Condition | None = None
    max_age_s: Annotated[int, Field(gt=0, le=31536000)] = 300
    min_coverage: Annotated[Finite, Field(gt=0, le=1)] = 1

    @model_validator(mode="after")
    def check(self):
        if self.start_id == self.end_id:
            raise ValueError("Выберите два разных объекта")
        if self.direction == "both" and self.method != "flow":
            raise ValueError("Для двусторонней связи нужен расход со знаком")
        if self.method != "counter" and self.counter_mode != "strict":
            raise ValueError("Правило уменьшения применимо только к счётчику")
        if self.modulus is not None and self.counter_mode != "wrap":
            raise ValueError("Модуль применяется только при переполнении")
        self.unit = Component(name=self.name, role="outlet", method=self.method, tag_id=self.tag_id,
                              unit=self.unit, counter_mode=self.counter_mode, modulus=self.modulus).unit
        return self


class Save(Model):
    definition: Definition
    previous_version: Key | None = None


class Revision(Model):
    previous_version: Key


def unpack(row):
    fields = dict(row)
    definition = json.loads(fields.pop("settings"))
    for name in ("start_id", "end_id", "material_id", "material_effective", "tag_id"):
        definition[name] = fields.pop(name)
    for field, column in (("available_when", "availability_tag"), ("active_when", "activity_tag")):
        tag = fields.pop(column)
        if tag:
            definition[field]["tag_id"] = tag
    return {**fields, "definition": definition}


async def validate(conn, item, key):
    if await conn.fetchval("SELECT count(*) FROM asset WHERE asset_id=ANY($1::int[])",
                           [item.start_id, item.end_id]) != 2:
        raise HTTPException(422, "Один из объектов не найден")
    prop = await conn.fetchrow("""
        SELECT density,density_tag_id FROM material_property WHERE material_id=$1 AND effective=$2
    """, item.material_id, item.material_effective)
    if not prop:
        raise HTTPException(422, "Версия свойств материала не найдена")
    ids = {item.tag_id, *(r.tag_id for r in (item.available_when, item.active_when) if r)}
    if item.unit.partition("/")[0] in VOLUME:
        if prop["density_tag_id"]:
            ids.add(prop["density_tag_id"])
        elif prop["density"] is None:
            raise HTTPException(422, "Для объёма задайте плотность в свойствах материала")
    if await conn.fetchval("SELECT count(*) FROM tag WHERE tag_id=ANY($1::int[]) AND datatype<>'string'",
                           list(ids)) != len(ids):
        raise HTTPException(422, "Проверьте теги количества, условий и плотности. Нужны числовые значения.")
    # Сериализуем только изменения модели. Общий тег на разных ветвях допустим.
    await conn.execute("SELECT pg_advisory_xact_lock(81002753)")
    if await conn.fetchval("""
        SELECT EXISTS(SELECT FROM asset_link_current WHERE tag_id=$1 AND material_id=$2
          AND link_id IS DISTINCT FROM $3 AND ((start_id=$4 AND end_id=$5)
          OR (start_id=$5 AND end_id=$4 AND ($6 OR settings->>'direction'='both'))))
    """, item.tag_id, item.material_id, key, item.start_id, item.end_id, item.direction=="both"):
        raise HTTPException(409, "Связь с этим направлением, материалом и тегом уже существует")


async def save(conn, key, body):
    item = body.definition
    await validate(conn, item, key)
    if key is None:
        if body.previous_version is not None:
            raise HTTPException(422, "Для создания не нужна предыдущая версия")
        key = await conn.fetchval("INSERT INTO asset_link(version) VALUES(1) RETURNING link_id")
        version = 1
    else:
        version = await advance(conn, key, body.previous_version)
    settings = item.model_dump(mode="json", exclude={"start_id","end_id","material_id","material_effective","tag_id"})
    gates = [settings[field].pop("tag_id") if settings[field] else None
             for field in ("available_when", "active_when")]
    await conn.execute("""
        INSERT INTO asset_link_version(link_id,version,archived,start_id,end_id,material_id,
            material_effective,tag_id,availability_tag,activity_tag,settings)
        VALUES($1,$2,false,$3,$4,$5,$6,$7,$8,$9,$10)
    """, key, version, item.start_id, item.end_id, item.material_id, item.material_effective,
        item.tag_id, *gates, json.dumps(settings))
    return {"link_id": key, "version": version}


async def advance(conn, key, expected):
    version = await conn.fetchval("""
        UPDATE asset_link SET version=version+1 WHERE link_id=$1 AND version=$2 RETURNING version
    """, key, expected)
    if not version:
        raise HTTPException(409, "Связь изменилась. Откройте актуальную версию.")
    return version


def router(db):
    api = APIRouter(prefix="/api/v2/asset-links")

    @api.get("")
    async def listing():
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT v.*, t.name AS tag_name, t.source_id,
                       count(*) FILTER (WHERE NOT v.archived) OVER (PARTITION BY v.tag_id) AS uses
                FROM asset_link l JOIN asset_link_version v USING(link_id,version)
                JOIN tag t USING(tag_id) ORDER BY v.settings->>'name',v.link_id
            """)
        return {"items": [unpack(r) for r in rows]}

    @api.get("/{key}/versions")
    async def versions(key: Key):
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM asset_link_version WHERE link_id=$1 ORDER BY version DESC
            """, key)
        if not rows:
            raise HTTPException(404, "Связь не найдена")
        return {"items": [unpack(r) for r in rows]}

    @api.post("", status_code=201)
    async def create(body: Save):
        async with db.acquire() as conn, conn.transaction():
            return await save(conn, None, body)

    @api.put("/{key}")
    async def update(key: Key, body: Save):
        async with db.acquire() as conn, conn.transaction():
            return await save(conn, key, body)

    @api.put("/{key}/archive")
    async def archive(key: Key, body: Revision):
        async with db.acquire() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(81002753)")
            version = await advance(conn, key, body.previous_version)
            saved = await conn.fetchval("""
                INSERT INTO asset_link_version(link_id,version,archived,start_id,end_id,material_id,
                    material_effective,tag_id,availability_tag,activity_tag,settings)
                SELECT link_id,$3,true,start_id,end_id,material_id,material_effective,tag_id,
                       availability_tag,activity_tag,settings FROM asset_link_version
                WHERE link_id=$1 AND version=$2 AND NOT archived RETURNING version
            """, key, body.previous_version, version)
            if not saved:
                raise HTTPException(409, "Связь уже в архиве")
        return {"link_id": key, "version": version}

    return api