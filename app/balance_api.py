"""Объекты, материалы, версии балансов и проверка смен."""

import json
from datetime import timedelta

import asyncpg
from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime, BaseModel

from . import balance_compute, calculations
from .material_balance import Asset, Definition, Material, Property, used_tags


async def load_property(conn, key, effective):
    row = await conn.fetchrow("""
        SELECT effective,unit,density,density_tag_id FROM material_property
        WHERE material_id=$1 AND effective=$2
    """, key, effective)
    if row is None:
        raise ValueError("Версия материала не найдена")
    return Property(**row)


async def validate(conn, body):
    material = await load_property(conn, body.material_id, body.material_effective)
    ids = used_tags(body, material)
    if len(ids) > 40:
        raise ValueError("Для одного баланса допустимо до 40 исходных тегов")
    tags = await conn.fetch("""
        SELECT tag_id,datatype FROM tag WHERE tag_id=ANY($1::int[])
    """, sorted(ids))
    if len(tags) != len(ids) or any(t["datatype"] == "string" for t in tags):
        raise ValueError("Выберите существующие числовые или дискретные теги")
    if not await conn.fetchval("SELECT true FROM asset WHERE asset_id=$1", body.asset_id):
        raise ValueError("Область баланса не найдена")
    if not await conn.fetchval("SELECT true FROM calendar WHERE calendar_id=$1", body.calendar_id):
        raise ValueError("Календарь не найден")
    return material, ids


async def write_definition(conn, body, key):
    material, ids = await validate(conn, body)
    schedule = calculations.Definition(
        name=body.name, description=body.description, code="pass", output="Невязка",
        unit=material.unit, mode="shift", calendar_id=body.calendar_id, history_days=body.history_days)
    saved = await calculations.save(conn, schedule, key, balance=True, tag_ids=ids)
    key, version = saved["calculation_id"], saved["version"]
    await conn.execute("""
        INSERT INTO balance_version VALUES($1,$2,$3,$4,$5,$6)
    """, key, version, body.asset_id, body.material_id, body.material_effective,
        body.model_dump_json(exclude={"components"}))
    await conn.executemany("INSERT INTO balance_component VALUES($1,$2,$3,$4,$5)",
        [(key, version, i, c.tag_id, c.model_dump_json()) for i, c in enumerate(body.components)])
    await conn.executemany("INSERT INTO asset_tag VALUES($1,$2) ON CONFLICT DO NOTHING",
                           [(body.asset_id, tag) for tag in sorted(ids)])
    return saved


async def load_definition(conn, key, version):
    row = await conn.fetchrow("""
        SELECT setup FROM balance_version WHERE calculation_id=$1 AND version=$2
    """, key, version)
    if row is None:
        raise ValueError("Версия баланса не найдена")
    components = await conn.fetch("""
        SELECT setup FROM balance_component WHERE calculation_id=$1 AND version=$2 ORDER BY ordinal
    """, key, version)
    definition = Definition(**json.loads(row["setup"]), components=[json.loads(c["setup"]) for c in components])
    material = await load_property(conn, definition.material_id, definition.material_effective)
    return definition, material


class Preview(BaseModel):
    definition: Definition
    start: AwareDatetime
    end: AwareDatetime


async def add_property(conn, key, prop):
    if prop.density_tag_id and not await conn.fetchval(
            "SELECT true FROM tag WHERE tag_id=$1 AND datatype='float64'", prop.density_tag_id):
        raise ValueError("Выберите числовой тег плотности")
    await conn.execute("INSERT INTO material_property VALUES($1,$2,$3,$4,$5)",
                       key, prop.effective, prop.unit, prop.density, prop.density_tag_id)


def router(db):
    api = APIRouter(prefix="/api/v2")

    @api.get("/assets")
    async def assets():
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT a.*, ARRAY(SELECT tag_id FROM asset_tag WHERE asset_id=a.asset_id ORDER BY tag_id) AS tags
                FROM asset a ORDER BY name
            """)
        return {"items": [dict(row) for row in rows]}

    @api.post("/assets", status_code=201)
    @api.put("/assets/{key}")
    async def save_asset(body: Asset, key: int | None = None):
        try:
            async with db.acquire() as conn, conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(81002751)")
                if key is not None and body.parent_id is not None and await conn.fetchval("""
                    WITH RECURSIVE tree(id) AS (
                        SELECT $1::int UNION SELECT asset_id FROM asset a JOIN tree ON a.parent_id=tree.id
                    ) SELECT EXISTS (SELECT FROM tree WHERE id=$2)
                """, key, body.parent_id):
                    raise HTTPException(400, "Нельзя выбрать родителем сам объект или его потомка")
                if key is None:
                    key = await conn.fetchval("""
                        INSERT INTO asset(name,parent_id,kind,description) VALUES($1,$2,$3,$4)
                        RETURNING asset_id
                    """, body.name, body.parent_id, body.kind, body.description)
                else:
                    key = await conn.fetchval("""
                        UPDATE asset SET name=$1,parent_id=$2,kind=$3,description=$4
                        WHERE asset_id=$5 RETURNING asset_id
                    """, body.name, body.parent_id, body.kind, body.description, key)
                if key is None:
                    raise HTTPException(404, "Объект не найден")
        except asyncpg.ForeignKeyViolationError as exc:
            raise HTTPException(400, "Родительский объект не найден") from exc
        except asyncpg.UniqueViolationError as exc:
            raise HTTPException(409, "Название объекта уже используется в этой области") from exc
        return {"asset_id": key}

    @api.get("/materials")
    async def materials():
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT m.*, jsonb_agg(to_jsonb(p) - 'material_id' ORDER BY p.effective DESC) AS versions
                FROM material m JOIN material_property p USING(material_id)
                GROUP BY material_id ORDER BY m.name
            """)
        return {"items": [{**r, "versions": json.loads(r["versions"])} for r in rows]}

    @api.post("/materials", status_code=201)
    async def save_material(body: Material):
        try:
            async with db.acquire() as conn, conn.transaction():
                key = await conn.fetchval("INSERT INTO material(code,name) VALUES($1,$2) RETURNING material_id",
                                          body.code, body.name)
                await add_property(conn, key, body.property)
        except asyncpg.UniqueViolationError as exc:
            raise HTTPException(409, "Код материала уже используется") from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"material_id": key}

    @api.post("/materials/{key}/properties", status_code=201)
    async def properties(key: int, body: Property):
        try:
            async with db.acquire() as conn, conn.transaction():
                if not await conn.fetchval("SELECT true FROM material WHERE material_id=$1 FOR UPDATE", key):
                    raise HTTPException(404, "Материал не найден")
                latest = await conn.fetchval("SELECT max(effective) FROM material_property WHERE material_id=$1",
                                             key)
                if latest and body.effective <= latest:
                    raise HTTPException(409, "Следующая версия должна начинаться после предыдущей")
                await add_property(conn, key, body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"material_id": key, "effective": body.effective}

    @api.get("/balances")
    async def balances():
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT c.calculation_id,c.version,c.enabled,c.name,a.name AS asset,m.name AS material,
                       x.residual,x.ends_at,x.quality
                FROM balance_version b JOIN calculation c USING(calculation_id,version)
                JOIN asset a USING(asset_id) JOIN material m USING(material_id)
                LEFT JOIN LATERAL (
                    SELECT residual,ends_at,quality FROM h2g_balance_results r
                    WHERE r.calculation_id=c.calculation_id AND r.version=c.version
                    ORDER BY r.ends_at DESC LIMIT 1
                ) x ON true
                ORDER BY c.name
            """)
        return {"items": [dict(row) for row in rows]}

    @api.post("/balances", status_code=201)
    @api.put("/balances/{key}")
    async def save(body: Definition, key: int | None = None):
        try:
            async with db.acquire() as conn, conn.transaction():
                return await write_definition(conn, body, key)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except asyncpg.UniqueViolationError as exc:
            raise HTTPException(409, "Название расчётного показателя уже используется") from exc

    @api.post("/balances/preview")
    async def preview(body: Preview):
        if not timedelta(0) < body.end-body.start <= timedelta(hours=25):
            raise HTTPException(400, "Выберите окно до 25 часов")
        try:
            async with db.acquire() as conn:
                material, _ = await validate(conn, body.definition)
            return await balance_compute.evaluate(db, body.definition, material, body.start, body.end)
        except (ValueError, LookupError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.get("/balances/{key}/versions")
    async def versions(key: int):
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT v.version, v.created_at FROM balance_version b
                JOIN calculation_version v USING(calculation_id,version)
                WHERE b.calculation_id=$1 ORDER BY version DESC
            """, key)
        return {"items": [dict(row) for row in rows]}

    @api.get("/balances/{key}")
    async def definition(key: int, version: int | None = Query(None, ge=1)):
        try:
            async with db.acquire() as conn:
                if version is None:
                    version = await conn.fetchval("SELECT version FROM calculation WHERE calculation_id=$1", key)
                model, _ = await load_definition(conn, key, version)
            return {"version": version, "definition": model}
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.get("/balances/{key}/results")
    async def results(key: int):
        async with db.acquire() as conn:
            rows = await conn.fetch("""
                SELECT j.job_id,j.version,j.state,j.detail,j.starts_at,j.ends_at,b.details IS NOT NULL AS saved,
                       x.quality,x.residual,x.coverage
                FROM calculation_job j JOIN balance_version bv USING(calculation_id,version)
                LEFT JOIN balance_result b USING(calculation_id,version,starts_at,ends_at)
                LEFT JOIN h2g_balance_results x USING(calculation_id,version,starts_at,ends_at)
                WHERE j.calculation_id=$1 ORDER BY j.ends_at DESC,j.version DESC LIMIT 100
            """, key)
        return {"items": [dict(row) for row in rows]}

    @api.get("/balances/{key}/results/{job_id}")
    async def result(key: int, job_id: int):
        async with db.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT b.details,j.version, x.quality IS NOT NULL AS current
                FROM calculation_job j JOIN balance_result b USING(calculation_id,version,starts_at,ends_at)
                LEFT JOIN h2g_balance_results x USING(calculation_id,version,starts_at,ends_at)
                WHERE j.calculation_id=$1 AND j.job_id=$2
            """, key, job_id)
        if row is None:
            raise HTTPException(404, "Сменный итог ещё не рассчитан")
        return {**json.loads(row["details"]), "version": row["version"], "current": row["current"]}

    return api
