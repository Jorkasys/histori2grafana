"""Состояния на полуоткрытых интервалах. Здесь нет зависимости от смен."""
import operator
from collections import defaultdict
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .calendar_api import Form, Name
from .quality import Finite

OPS = {"gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le,
       "eq": operator.eq, "ne": operator.ne}
Seconds = Annotated[int, Field(ge=0, le=3600, strict=True)]
ID = Annotated[int, Field(gt=0, le=2147483647, strict=True)]


class Rule(Form):
    name: Name
    kind: Literal["run", "wait", "stop", "other", "alarm"]
    tag_id: ID
    op: Literal["gt", "ge", "lt", "le", "eq", "ne"]
    threshold: Finite
    priority: int = Field(default=10, ge=1, le=999)
    confirm_s: Seconds = 0
    minimum_s: Seconds = 0
    release_s: Seconds = 0
    color: str = Field(default="#3176bc", pattern=r"^#[0-9a-fA-F]{6}$")
    description: str = Field(default="", max_length=300)


class Definition(Form):
    asset_id: ID
    rules: list[Rule] = Field(min_length=1, max_length=16)
    short_s: Seconds = 60
    enabled: bool = True
    previous_version: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def unique(self):
        names = {r.name.casefold() for r in self.rules}
        if len(names) != len(self.rules) or "неизвестно" in names:
            raise ValueError("Названия должны различаться. «Неизвестно» зарезервировано.")
        priorities = [r.priority for r in self.rules if r.kind != "alarm"]
        if not priorities or len(set(priorities)) != len(priorities):
            raise ValueError("Нужно хотя бы одно состояние. У состояний должны быть разные приоритеты.")
        return self

    @property
    def tags(self):
        return sorted({r.tag_id for r in self.rules})

    @property
    def padding(self):
        return max(max(r.confirm_s,r.minimum_s) + r.release_s for r in self.rules)


def moment(t):
    return datetime.fromtimestamp(t, timezone.utc)


def matching(rule, spans):
    """Сначала непрерывные истинные отрезки. Ложный импульс короче задержки
    возврата игнорируем только при подтверждённом возврате к тому же условию.
    Потеря качества всегда разрывает отрезок.
    """
    begin = end = None
    for a,b,status,value in spans:
        good = status == "GOOD" and value is not None
        match = good and OPS[rule.op](value,rule.threshold)
        if begin is not None and (not good or a-end >= rule.release_s and a > end):
            yield begin,end
            begin = end = None
        if match:
            if begin is None:
                begin = a
            end = b
    if begin is not None:
        yield begin,end


def timeline(definition, inputs, start, end):
    """Порядок правил в форме не влияет на разрешение конфликтов."""
    updates = defaultdict(list)
    updates[start], updates[end] = [], []
    states = sorted((r for r in definition.rules if r.kind!="alarm"), key=lambda r:r.priority)
    state_tags = {r.tag_id for r in states}
    intervals, alarms = [], []
    conflict_seconds = 0.0

    def change(a,b,key,value):
        if a<b and b>start and a<end:
            updates[max(a,start)].append((key,value))
            updates[min(b,end)].append((key,None))

    for tag in sorted(state_tags):
        for a,b,status,value in inputs[tag]["spans"]:
            if status!="GOOD" or value is None:
                change(a,b,tag,f"#{tag} · {status if status!='GOOD' else 'UNKNOWN'}")
    for rule in definition.rules:
        for a,b in matching(rule,inputs[rule.tag_id]["spans"]):
            if b-a < rule.minimum_s:
                continue
            left, right = max(start,a+rule.confirm_s), min(end,b)
            if left >= right:
                continue
            if rule.kind == "alarm":
                alarms.append((left,right,rule.name,rule.kind,""))
            else:
                change(left,right,rule.name,rule)
    active = {}
    edges = sorted(updates)
    for left,right in zip(edges,edges[1:]):
        for key,value in updates[left]:
            if value is None:
                active.pop(key,None)
            else:
                active[key] = value
        faults = [active[tag] for tag in sorted(state_tags) if tag in active]
        matches = [r for r in states if r.name in active]
        if faults or not matches:
            name,kind,reason = "Неизвестно","unknown",", ".join(faults) or "Нет подходящего условия"
        else:
            rule = matches[0]
            name,kind,reason = rule.name,rule.kind,""
            if len(matches)>1:
                conflict_seconds += right-left
        if intervals and intervals[-1][2:] == (name,kind,reason):
            intervals[-1] = (intervals[-1][0],right,name,kind,reason)
        else:
            intervals.append((left,right,name,kind,reason))
    if len(intervals)+len(alarms)>20000:
        raise ValueError("Более 20 000 событий за сутки. Проверьте фильтр переключений.")
    rows = [(moment(a),moment(b),name,kind,reason) for a,b,name,kind,reason in intervals+alarms]
    return rows, conflict_seconds


def summary(rows, start, end, breaks, short_s):
    """Учитываем только пересечение с периодом. Разрывы покрытия видны отдельно."""
    durations = defaultdict(float)
    names = defaultdict(float)
    stops = []
    planned_stop = confirmed = 0.0
    last_stop_end = None
    for row in rows:
        kind = row["kind"]
        a,b = max(start,row["starts_at"]), min(end,row["ends_at"])
        if a>=b or kind=="alarm":
            continue
        length = (b-a).total_seconds()
        durations[kind] += length
        names[row["name"]] += length
        if kind=="stop":
            if last_stop_end == a:
                stops[-1] += length
            else:
                stops.append(length)
            last_stop_end = b
            planned_stop += sum(max(0,(min(b,y)-max(a,x)).total_seconds()) for x,y in breaks)
            if row["confirmed"]:
                confirmed += length
    seconds = (end-start).total_seconds()
    missing = max(0,seconds-sum(durations.values()))
    durations["unknown"] += missing
    names["Неизвестно"] += missing
    stopped = durations["stop"]
    return {"start":start,"end":end,"seconds":seconds,"durations":dict(durations),
            "coverage":max(0,1-durations["unknown"]/seconds),"pending_s":missing,
            "shares":{name:value/seconds for name,value in names.items()},
            "stop_count":len(stops),"short_count":sum(t<=short_s for t in stops),
            "average_s":stopped/len(stops) if stops else None,"longest_s":max(stops,default=None),
            "planned_stop_s":planned_stop,"unconfirmed_s":stopped-confirmed}
