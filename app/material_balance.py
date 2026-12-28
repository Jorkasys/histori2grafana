"""Формулы материального баланса для полуоткрытого окна смены."""

import bisect
import math
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import quality

Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Uncertainty = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
Label = Annotated[str, Field(min_length=1, max_length=100)]
Key = Annotated[int, Field(gt=0, le=2147483647)]
Mass = Literal["kg", "t"]
MASS = {"g": 0.001, "kg": 1.0, "t": 1000.0}
VOLUME = {"L": 0.001, "m3": 1.0}
TIME = {"s": 1.0, "min": 60.0, "h": 3600.0}
SIGN = {"inlet": 1, "outlet": -1, "stock": -1}


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Asset(Model):
    name: Label
    parent_id: Key | None = None
    kind: Label = "Область"
    description: str = Field("", max_length=1000)


class Property(Model):
    effective: date
    unit: Mass = "kg"
    density: Positive | None = None
    density_tag_id: Key | None = None

    @model_validator(mode="after")
    def density_choice(self):
        if self.density is not None and self.density_tag_id is not None:
            raise ValueError("Укажите постоянную плотность или тег плотности")
        return self


class Material(Model):
    code: Label
    name: Label
    property: Property


def canonical(unit):
    text = unit.strip().replace(" ", "").replace("³", "3").lower()
    translations = {"г": "g", "кг": "kg", "т": "t", "л": "L", "l": "L", "м3": "m3",
                    "с": "s", "мин": "min", "ч": "h"}
    return "/".join(translations.get(token, token) for token in text.split("/"))


class Component(Model):
    name: Label
    role: Literal["inlet", "outlet", "stock"]
    method: Literal["flow", "counter", "events", "stock"]
    tag_id: Key
    unit: Label
    factor: Positive = 1.0
    gate_id: Key | None = None
    gate_value: Finite = 1
    counter_mode: Literal["strict", "zero", "wrap", "correction"] = "strict"
    modulus: Positive | None = None
    bias: Finite = 0
    uncertainty_abs: Uncertainty | None = None
    uncertainty_rel: Uncertainty | None = None
    uncertainty_group: str = Field("", max_length=64)
    uncertainty_source: str = Field("", max_length=200)

    @model_validator(mode="after")
    def check_component(self):
        if (self.role == "stock") != (self.method == "stock"):
            raise ValueError("Запас требует метода «Изменение запаса»")
        if self.gate_id and self.method not in ("flow", "events"):
            raise ValueError("Условие включения доступно для расхода и событий")
        if self.gate_id == self.tag_id:
            raise ValueError("Для условия включения используйте отдельный тег")
        if self.counter_mode == "wrap" and self.modulus is None:
            raise ValueError("Для переполнения укажите модуль счётчика")
        self.unit = canonical(self.unit)
        base, sep, period = self.unit.partition("/")
        if (base not in MASS and base not in VOLUME or
                (self.method == "flow" and (not sep or period not in TIME)) or
                (self.method != "flow" and sep)):
            raise ValueError(f"{self.name} — несовместимая единица для выбранного метода")
        return self


class Correlation(Model):
    a: Key
    b: Key
    coefficient: Annotated[float, Field(ge=-1, le=1, allow_inf_nan=False)]


class Definition(Model):
    name: Label
    description: str = Field("", max_length=1000)
    asset_id: Key
    material_id: Key
    material_effective: date
    calendar_id: Key
    history_days: int = Field(0, ge=0, le=400)
    partial_scope: bool = False
    threshold: Positive | None = None
    rate_threshold: Positive | None = None
    components: list[Component] = Field(min_length=1, max_length=20)
    correlations: list[Correlation] = Field(default_factory=list, max_length=190)

    @model_validator(mode="after")
    def check_definition(self):
        ids = {c.tag_id for c in self.components}
        if len(ids) != len(self.components):
            raise ValueError("Один тег можно учесть только один раз")
        if not self.partial_scope and not {"inlet", "outlet"} <= {c.role for c in self.components}:
            raise ValueError("Для полного баланса укажите вход и выход либо отметьте неполный состав")
        pairs = set()
        for pair in self.correlations:
            key = tuple(sorted((pair.a, pair.b)))
            if pair.a == pair.b or not set(key) <= ids or key in pairs:
                raise ValueError("Проверьте пары коэффициентов корреляции")
            pairs.add(key)
        return self


def used_tags(body, material):
    tags = {c.tag_id for c in body.components}
    tags.update(c.gate_id for c in body.components if c.gate_id)
    if any(c.unit.split("/")[0] in VOLUME for c in body.components):
        if material.density_tag_id:
            tags.add(material.density_tag_id)
        elif not material.density:
            raise ValueError("Для объёмных сигналов укажите плотность материала")
    return tags


class Signal:
    def __init__(self, data):
        self.data = data
        self.spans = data["spans"]
        self.edges = [s[0] for s in self.spans]

    def at(self, t, *, left=False):
        if left and t <= self.edges[0]:
            return self.data["previous"]
        index = (bisect.bisect_left if left else bisect.bisect_right)(self.edges, t) - 1
        _, _, state, value = self.spans[index]
        return value if state == "GOOD" and isinstance(value, (int, float)) else None


def compact(intervals, a, b, good):
    state = "GOOD" if good else "MISSING"
    if intervals and intervals[-1][2] == state:
        intervals[-1] = (intervals[-1][0], b, state)
    else:
        intervals.append((a, b, state))


def convert(c, material, density):
    base, _, per = c.unit.partition("/")
    k = c.factor / MASS[material.unit]
    if per:
        k /= TIME[per]
    if base in MASS:
        return lambda t, left=False: MASS[base] * k
    if density is None:
        return lambda t, left=False: VOLUME[base] * material.density * k
    dk = 1000 if canonical(density.data["unit"] or "") == "kg/L" else 1

    def volumetric(t, left=False):
        amount = density.at(t, left=left)
        return VOLUME[base] * amount * dk * k if amount is not None and amount > 0 else None
    return volumetric


def component_result(c, material, data, grid):
    start, end = grid[0], grid[-1]
    signal = data[c.tag_id]
    gate = data.get(c.gate_id)
    density = data.get(material.density_tag_id) if c.unit.split("/")[0] in VOLUME else None
    factor = convert(c, material, density)
    problems = []
    actual_unit = canonical(signal.data["unit"] or "")
    event_archive = signal.data["coverage_type"] == "archive"
    if actual_unit and actual_unit != canonical(c.unit):
        problems.append("Единица паспорта отличается от настроек составляющей")
    if event_archive != (c.method == "events"):
        problems.append("Режим архивирования не соответствует методу")
    if gate and gate.data["coverage_type"] == "archive":
        problems.append("Для условия нужен непрерывный тег")
    if density and (density.data["coverage_type"] == "archive" or
                    canonical(density.data["unit"] or "") not in ("kg/m3", "kg/L")):
        problems.append("Для плотности нужен непрерывный тег в кг/м³ или кг/л")

    edges = set(grid)
    for source in (signal, gate, density):
        if source is not None:
            edges.update(source.edges)
    edges = sorted(edges)
    intervals = []
    pieces = [0.0] * len(grid)
    trace = []
    count = resets = 0
    before = signal.at(start, left=True)
    boundary = signal.at(end, left=True)
    for a, b in zip(edges, edges[1:]):
        enabled = gate.at(a) if gate else c.gate_value
        on = enabled == c.gate_value
        value = signal.at(a)
        k = factor(a) if on else 1
        if c.method == "events":
            i = bisect.bisect_right(signal.edges, a)-1
            signal_ok = signal.spans[i][2] == "GOOD"
        else:
            signal_ok = value is not None
        good = enabled is not None and (not on or (signal_ok and k is not None))
        compact(intervals, a, b, good and not problems)
        if good and on and c.method == "flow":
            pieces[bisect.bisect_left(grid, b)] += value * k * (b-a)

    if c.method == "stock":
        if before is None or boundary is None:
            problems.append("Нет достоверного состояния на границе смены")
        start_factor = factor(start, True)
        if start_factor is None:
            problems.append("Нет плотности перед началом смены")
    if c.method == "events":
        lo = signal.data["synced_from"]
        active_at_start = gate is None or gate.at(start) == c.gate_value
        if active_at_start and (lo is None or lo >= start):
            problems.append("Не подтверждена левая граница архива событий")
    if c.method == "counter" and before is None:
        problems.append("Нет исходного значения счётчика")
    if c.method in ("events", "counter"):
        previous = before
        for t, state, value in signal.data["samples"]:
            if gate and gate.at(t) != c.gate_value:
                continue
            if state != "GOOD" or type(value) not in (int, float):
                if "Есть недостоверные записи" not in problems:
                    problems.append("Есть недостоверные записи")
                continue
            delta = value
            if c.method == "counter":
                if c.counter_mode == "wrap" and (not 0 <= value < c.modulus or
                                                  previous is not None and not 0 <= previous < c.modulus):
                    problems.append("Значение счётчика за пределами модуля")
                    break
                if previous is None:
                    previous = value
                    continue
                delta = value - previous
                previous = value
                if delta < 0:
                    if c.counter_mode == "wrap":
                        delta += c.modulus
                        resets += 1
                    elif c.counter_mode == "zero" and value == 0:
                        delta = 0
                        resets += 1
                    elif c.counter_mode != "correction":
                        problems.append(f"Неоднозначное уменьшение счётчика в {t:.3f} UTC Unix")
                        break
            k = factor(t)
            if k is not None:
                pieces[bisect.bisect_right(grid, t)] += delta * k
                count += 1
    first_gap = next((a for a, _, status in intervals if status != "GOOD"), end)
    for i, t in enumerate(grid):
        if c.method == "stock":
            v = signal.at(t, left=True)
            k = factor(t, True)
            total = v*k-before*start_factor if None not in (v, k, before, start_factor) else None
        else:
            total = math.fsum(pieces[:i+1])
        trace.append(total if i == 0 or t <= first_gap else None)
    if first_gap < end:
        problems.append("Неполное покрытие составляющей")
    value = trace[-1] if not problems else None
    if "Есть недостоверные записи" in problems or problems and first_gap == end:
        trace = [None] * len(grid)
    spread = None
    if value is not None and (c.uncertainty_abs is not None or c.uncertainty_rel is not None):
        spread = math.hypot(c.uncertainty_abs or 0, abs(value-c.bias) * (c.uncertainty_rel or 0)/100)
    return {
        "name": c.name, "role": c.role, "method": c.method, "tag_id": c.tag_id,
        "tag_name": signal.data["name"], "input_unit": c.unit,
        "raw": value, "value": value-c.bias if value is not None else None, "bias": c.bias,
        "coverage": min(1.0, quality.common_seconds([intervals])/(end-start)), "warnings": problems,
        "uncertainty": spread, "uncertainty_source": c.uncertainty_source,
        "records": count, "resets": resets,
    }, intervals, trace
