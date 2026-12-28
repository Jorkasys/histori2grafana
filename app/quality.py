"""Паспорта тегов и оценка пригодности архивных данных."""

import asyncio
import json
import math
from contextlib import nullcontext
from itertools import groupby
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from . import changes

KINDS = ("analog", "flow", "stock", "counter", "state", "event", "identifier", "category")
STATES = ("GOOD", "BAD", "MISSING", "STALE", "OUT_OF_RANGE", "UNSYNCED", "ESTIMATED", "UNKNOWN")
MAX_ROWS = 100_000
Finite = Annotated[float, Field(allow_inf_nan=False)]


class TagProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field("", max_length=150)
    description: str = Field("", max_length=2000)
    unit: str = Field("", max_length=32)
    kind: Literal["analog", "flow", "stock", "counter", "state", "event",
                  "identifier", "category"] = "analog"
    archive: Literal["unknown", "on_change", "periodic", "event"] = "unknown"
    scale: Finite = 1.0
    offset: Finite = 0.0
    minimum: Finite | None = None
    maximum: Finite | None = None
    max_age_s: Annotated[Finite, Field(gt=0)] | None = None

    @model_validator(mode="after")
    def check_ranges(self):
        if self.scale == 0:
            raise ValueError("Коэффициент преобразования должен быть ненулевым")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("Нижняя граница выше верхней")
        if self.archive == "periodic" and self.max_age_s is None:
            raise ValueError("Укажите допустимую давность для периодических измерений")
        if self.kind == "event" and self.archive not in ("unknown", "event"):
            raise ValueError("Для событий выберите событийный режим архивирования")
        return self


async def tag_profile(db, key):
    where = ("t.tag_id = $1" if isinstance(key, int) else
             "(t.name = $1 OR lower(t.name) = lower($1)) ORDER BY (t.name = $1) DESC, t.tag_id LIMIT 1")
    async with db.acquire() as conn:
        row = await conn.fetchrow(f"""
            SELECT t.tag_id, t.name, t.source_id, t.unit, t.datatype, p.profile,
                   p.updated_at AS profile_updated_at, s.synced_from, s.synced_until
            FROM tag t LEFT JOIN tag_profile p USING (tag_id) LEFT JOIN tag_sync s USING (tag_id)
            WHERE {where}
        """, key)
    if row is None:
        raise LookupError("Тег не найден")
    item = dict(row)
    item["profile"] = json.loads(row["profile"]) if row["profile"] else None
    return item


async def save_profile(db, key, profile):
    async with db.acquire() as conn, conn.transaction():
        await conn.execute("SELECT tag_id FROM tag WHERE tag_id=$1 FOR NO KEY UPDATE", key)
        saved = await conn.fetchval("""
            INSERT INTO tag_profile (tag_id, profile)
            SELECT tag_id, $2::jsonb FROM tag WHERE tag_id = $1
            ON CONFLICT (tag_id) DO UPDATE SET profile = EXCLUDED.profile, updated_at = now()
            RETURNING tag_id
        """, key, profile.model_dump_json())
        if saved is not None:
            await changes.record(conn, [saved])
    if saved is None:
        raise LookupError("Тег не найден")


async def inspect_tag(db, key, start, end, *, connection=None):
    """Снимок окна, включая исходную метку времени последнего значения перед ним."""
    async with (nullcontext(connection) if connection is not None else db.acquire()) as conn:
        predicate = "t.tag_id = $1" if isinstance(key, int) else "t.name = $1"
        fallback = ("" if isinstance(key, int) else
                    " OR lower(t.name) = lower($1) ORDER BY (t.name = $1) DESC, t.tag_id LIMIT 1")
        rows = await conn.fetch(f"""
            WITH selected AS (
                SELECT t.tag_id, t.name, t.unit, t.datatype, s.synced_from, s.synced_until, p.profile
                FROM tag t LEFT JOIN tag_sync s USING (tag_id)
                LEFT JOIN tag_profile p USING (tag_id)
                WHERE {predicate}{fallback}
            )
            SELECT t.*, r.ts, r.value, r.value_text, r.quality
            FROM selected t LEFT JOIN LATERAL (
                (SELECT ts, value, value_text, quality FROM tag_value
                 WHERE tag_id = t.tag_id AND ts = (
                     SELECT ts FROM tag_value WHERE tag_id = t.tag_id AND ts < $2
                     ORDER BY ts DESC LIMIT 1
                 ) LIMIT $4)
                UNION ALL
                (SELECT ts, value, value_text, quality FROM tag_value
                 WHERE tag_id = t.tag_id AND ts >= $2 AND ts < $3 ORDER BY ts LIMIT $4)
            ) r ON true ORDER BY r.ts
        """, key, start, end, MAX_ROWS + 1)
    if not rows:
        raise LookupError("Тег не найден")
    if len(rows) > MAX_ROWS:
        raise ValueError("Слишком много отсчётов для проверки. Сократите период.")
    item = rows[0]
    profile = TagProfile.model_validate_json(item["profile"]) if item["profile"] else TagProfile()
    result = await asyncio.to_thread(assess, profile, start.timestamp(), end.timestamp(),
                    stamp(item["synced_from"]), stamp(item["synced_until"]),
                    [(stamp(r["ts"]), r["value"], r["value_text"], r["quality"])
                     for r in rows if r["ts"] is not None])
    return {**result, "tag_id": item["tag_id"], "name": item["name"],
            "unit": profile.unit or item["unit"], "datatype": item["datatype"],
            "synced_until": stamp(item["synced_until"]), "synced_from": stamp(item["synced_from"])}


def stamp(dt):
    return dt.timestamp() if dt is not None else None


def classify(profile, row):
    _, number, label, quality = row
    if quality != 0:
        return "BAD", None
    if number is None:
        return ("GOOD", label) if label is not None else ("MISSING", None)
    if not math.isfinite(number):
        return "BAD", None
    value = number * profile.scale + profile.offset
    if (not math.isfinite(value)
            or profile.minimum is not None and value < profile.minimum
            or profile.maximum is not None and value > profile.maximum):
        return "OUT_OF_RANGE", None
    return "GOOD", value


def assess(profile, start, end, synced_from, synced_until, observations):
    """Полуоткрытое окно. Для событий покрытие относится к чтению архива."""
    event = profile.archive == "event"
    records = []
    preceding = None
    for ts, same_time in groupby(observations, key=lambda row: row[0]):
        if ts >= end:
            break
        samples = [classify(profile, row) for row in same_time]
        if event:
            records.extend((ts, status, value) for status, value in samples)
        else:
            status, value = samples[0]
            if any(sample != (status, value) for sample in samples[1:]):
                status, value = "UNKNOWN", None
            records.append((ts, status, value))
            if ts < start:
                preceding = records[-1]
    edges = {start, end}
    for t in (synced_from, synced_until):
        if t is not None and start < t < end:
            edges.add(t)
    if not event:
        for i, (ts, state, _) in enumerate(records):
            if start < ts < end:
                edges.add(ts)
            expires = ts + profile.max_age_s if profile.max_age_s else None
            next_ts = records[i + 1][0] if i + 1 < len(records) else end
            if state == "GOOD" and expires is not None and start < expires < min(end, next_ts):
                edges.add(expires)
    boundaries = sorted(edges)
    durations = dict.fromkeys(STATES, 0.0)
    spans = []
    intervals = []
    current = None
    pos = 0
    for left, right in zip(boundaries, boundaries[1:]):
        while pos < len(records) and records[pos][0] <= left:
            current = records[pos]
            pos += 1
        value = None
        if synced_until is None or left >= synced_until:
            status = "UNSYNCED"
        elif synced_from is None or left < synced_from or profile.archive == "unknown":
            status = "UNKNOWN"
        elif event:
            status = "GOOD"
        elif current is None or current[0] <= synced_from:
            status = "MISSING"
        else:
            ts, status, value = current
            if status == "GOOD" and profile.max_age_s is not None and left >= ts + profile.max_age_s:
                status, value = "STALE", None
        spans.append((left, right, status, value))
        durations[status] += right - left
        if intervals and intervals[-1][2] == status:
            intervals[-1] = (intervals[-1][0], right, status)
        else:
            intervals.append((left, right, status))
    samples = [(t, s, v) for t, s, v in records if start <= t < end]
    if event:
        samples = [(t, "UNSYNCED", None) if synced_until is None or t > synced_until
                   else (t, "UNKNOWN", None) if synced_from is None or t <= synced_from
                   else (t, s, v) for t, s, v in samples]
    previous = None
    if preceding is not None:
        ts, state, value = preceding
        if (state == "GOOD" and synced_from is not None and ts > synced_from
                and synced_until is not None and synced_until >= start
                and profile.archive != "unknown"
                # Состояние непосредственно слева ещё действовало при истечении ровно на границе.
                and (profile.max_age_s is None or start <= ts + profile.max_age_s)):
            previous = value
    return {
        "previous": previous,
        "coverage": min(1.0, durations["GOOD"] / (end - start)),
        "coverage_type": "archive" if event else "time",
        "durations": durations,
        "intervals": intervals,
        "spans": spans,
        "samples": samples,
        "last_observation": records[-1][0] if records else None,
        "bad_samples": sum(s != "GOOD" for _, s, _ in samples),
    }


def common_seconds(intervals):
    """Длительность пересечения достоверных интервалов всех рядов."""
    common = [(left, right) for left, right, state in intervals[0] if state == "GOOD"]
    for series in intervals[1:]:
        other = [(left, right) for left, right, state in series if state == "GOOD"]
        i = j = 0
        overlap = []
        while i < len(common) and j < len(other):
            a, b = common[i]
            c, d = other[j]
            if max(a, c) < min(b, d):
                overlap.append((max(a, c), min(b, d)))
            if b <= d:
                i += 1
            else:
                j += 1
        common = overlap
    return math.fsum(right - left for left, right in common)
