"""Правила читают исходные значения одного среза, без цепочек вычислений."""
import math
import operator
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Key = Annotated[int, Field(gt=0, le=2147483647)]
Color = Annotated[str, Field(pattern=r"^#[a-fA-F0-9]{6}$")]
COMPARE = {"gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le,
           "eq": operator.eq, "ne": operator.ne}
VALID = {"good", "run", "wait", "stop", "alarm", "other"}


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    signal: Key
    op: Literal["gt", "ge", "lt", "le", "eq", "ne", "is", "is_not"]
    value: str = Field(max_length=100)


class ColorRule(Condition):
    color: Color


def number(value):
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (ValueError, TypeError, OverflowError):
        return None


def numeric_signals(scene):
    """Проверяем ссылки до отбора видимых слоёв. Черновики могут быть неполными."""
    sources = {n.id: n for n in scene.nodes if n.source}
    numeric = set()
    for item in [*scene.nodes, *scene.links]:
        if hasattr(item, "colors"):
            rules = [item.visible_when, *item.colors]
            key = item.fill_from
            if key and (item.kind not in ("object", "ellipse", "diamond") or item.high <= item.low):
                raise ValueError("Для заполнения выберите блок, эллипс или ромб и проверьте границы")
        else:
            rules = [item.active_when]
            key = item.direction_from
        if key:
            numeric.add(key)
        for rule in rules:
            if not rule:
                continue
            if rule.signal not in sources or not rule.value:
                raise ValueError("Выберите сигнал и задайте значение условия")
            if rule.op in COMPARE:
                if number(rule.value) is None:
                    raise ValueError("Для числового условия нужен конечный порог")
                numeric.add(rule.signal)
    if any(key not in sources or sources[key].source == "state" for key in numeric):
        raise ValueError("Выберите числовой источник для правила")
    return numeric


def evaluate(scene, data):
    """Неизвестный результат сохраняется отдельно от ложного условия."""
    def sample(key):
        if data.get(f"s{key}") in VALID:
            return data.get(f"n{key}")

    def matches(rule):
        raw = sample(rule.signal)
        if raw is None:
            return None
        if rule.op in COMPARE:
            x = number(raw)
            return None if x is None else COMPARE[rule.op](x, float(rule.value))
        equal = str(raw) == rule.value
        return equal if rule.op == "is" else not equal

    nodes, links = {}, {}
    for node in scene.nodes:
        style = {}
        if node.visible_when:
            style["visible"] = matches(node.visible_when)
        for index, rule in enumerate(node.colors):
            match = matches(rule)
            if match is None:
                style.update(color=None, unknown_rule=index)
                break
            if match:
                style.update(color=rule.color, rule=index)
                break
        if node.fill_from:
            x = number(sample(node.fill_from))
            if x is None:
                style["fill"] = None
            elif x <= node.low:
                style["fill"] = 0
            elif x >= node.high:
                style["fill"] = 1
            else:
                span = node.high - node.low
                style["fill"] = ((x-node.low)/span if math.isfinite(span)
                                 else (x/2-node.low/2)/(node.high/2-node.low/2))
        if style:
            nodes[str(node.id)] = style

    for edge in scene.links:
        if not (edge.active_when or edge.direction_from):
            continue
        active = matches(edge.active_when) if edge.active_when else True
        status = "unknown" if active is None else "inactive" if not active else "forward"
        if active and edge.direction_from:
            x = number(sample(edge.direction_from))
            if x is None:
                status = "unknown"
            elif abs(x) <= edge.deadband:
                status = "inactive"
            elif x < 0:
                status = "reverse"
        links[f"{edge.start}:{edge.end}"] = status
    return {"nodes": nodes, "links": links}
