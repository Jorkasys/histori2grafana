"""Поля единственного среза Canvas. Имена полей строятся из проверенных ID."""
from .diagram_rules import COMPARE

OPS = {"gt": ">", "ge": ">=", "lt": "<", "le": "<=", "eq": "=", "ne": "<>"}
UNKNOWN = "#CE8E28"
MUTED = "#8895A3"
LINE = "#758DA1"
# Положительные коды зарезервированы для пользовательских правил.
STATE_CODES = {"run": (-5, "#229C89"), "wait": (-4, UNKNOWN),
               "stop": (-3, "#D55757"), "alarm": (-3, "#D55757")}


def bound_color(node):
    return bool(node.source or node.colors or node.visible_when or node.fill_from)


def literal(value):
    # Строка не должна участвовать в подстановках переменных и макросов Grafana.
    return f"convert_from(decode('{value.encode().hex()}','hex'),'UTF8')"


def scalar(value):
    return f"'{float(value)!r}'::float8"


def dynamic(edge, nodes):
    return bool(edge.active_when or edge.direction_from or
                nodes[edge.start].visible_when or nodes[edge.end].visible_when)


def projection(scene, query):
    nodes = {n.id: n for n in scene.nodes}
    inputs = {n.id for n in scene.nodes if n.source}
    numbers = set()

    def numeric(key):
        if key not in inputs:
            return "NULL::float8"
        numbers.add(key)
        return f"x{key}"

    def condition(rule):
        if rule.signal not in inputs:
            return "NULL::boolean"
        if rule.op in COMPARE:
            return f"({numeric(rule.signal)} {OPS[rule.op]} {scalar(rule.value)})"
        op = "=" if rule.op == "is" else "<>"
        return f'(n{rule.signal} COLLATE "C" {op} {literal(rule.value)})'

    rules = []
    fields = ["sampled_at"]
    for node in scene.nodes:
        i = node.id
        if node.visible_when:
            rules.append(f"{condition(node.visible_when)} AS v{i}")
            fields.append(f"CASE WHEN v{i} IS FALSE THEN 'Скрыто' WHEN v{i} IS NULL "
                          f"THEN '? ' || {literal(node.label)} ELSE {literal(node.label)} END AS l{i}")
        if bound_color(node):
            # При неизвестном условии дальнейшие правила не применяются.
            code = "0"
            if node.source:
                states = " ".join(f"WHEN '{kind}' THEN {idx}" for kind, (idx, _) in STATE_CODES.items())
                code = f"CASE WHEN n{i} IS NULL THEN -2 ELSE CASE s{i} {states} ELSE 0 END END"
            for index, rule in reversed(list(enumerate(node.colors, 1))):
                code = (f"CASE {condition(rule)} WHEN true THEN {index} "
                        f"WHEN false THEN {code} ELSE -1 END")
            if node.fill_from:
                code = f"CASE WHEN {numeric(node.fill_from)} IS NULL THEN -1 ELSE {code} END"
            if node.visible_when:
                code = f"CASE v{i} WHEN true THEN {code} WHEN false THEN -2 ELSE -1 END"
            fields.append(f"{code} AS c{i}")
        values = []
        if node.source:
            values.append(f"""coalesce(n{i}, CASE s{i} WHEN 'stale' THEN 'Устарело'
                WHEN 'bad' THEN 'Плохое качество' WHEN 'unsynced' THEN 'Задержка'
                WHEN 'incomplete' THEN 'Неполно' ELSE '—' END)""")
        if node.fill_from:
            x = numeric(node.fill_from)
            # numeric исключает переполнение при очень широком диапазоне.
            lo, hi = (f"'{v!r}'::numeric" for v in (node.low, node.high))
            values.append(f"""CASE WHEN {x} IS NULL THEN '— %'
                ELSE round(100 * greatest(0, least(1, ({x}::numeric - {lo}) / ({hi} - {lo}))), 1)::text || ' %' END""")
        if values:
            reading = " || ' · ' || ".join(values)
            if node.visible_when:
                reading = f"CASE WHEN v{i} IS FALSE THEN ' ' ELSE {reading} END"
            fields.append(f"{reading} AS n{i}")

    edges = []
    for edge in scene.links:
        if not dynamic(edge, nodes):
            continue
        a, b = edge.start, edge.end
        name = f"{a}_{b}"
        # Скрыто, неизвестно, неактивно, прямо, обратно.
        checks = []
        visibility = [f"v{k}" for k in (a, b) if nodes[k].visible_when]
        if visibility:
            visible = " AND ".join(visibility)
            checks.extend([f"WHEN ({visible}) IS FALSE THEN 0", f"WHEN ({visible}) IS NULL THEN 1"])
        if edge.active_when:
            rules.append(f"{condition(edge.active_when)} AS a{name}")
            checks.extend([f"WHEN a{name} IS FALSE THEN 2", f"WHEN a{name} IS NULL THEN 1"])
        if edge.direction_from:
            x = numeric(edge.direction_from)
            checks.extend([f"WHEN {x} IS NULL THEN 1", f"WHEN abs({x}) <= {scalar(edge.deadband)} THEN 2",
                           f"WHEN {x} < 0 THEN 4"])
        edges.append(f"CASE {' '.join(checks)} ELSE 3 END AS e{name}")
        fields.extend([f"e{name}", f"CASE e{name} WHEN 3 THEN 1 WHEN 4 THEN -1 ELSE 0 END AS d{name}"])

    conversions = [f"""CASE WHEN pg_input_is_valid(n{i}, 'float8') AND
        lower(trim(n{i})) NOT IN ('nan','+nan','-nan','inf','+inf','-inf','infinity','+infinity','-infinity')
        THEN n{i}::float8 END AS x{i}""" for i in sorted(numbers)]
    for alias, expressions in (("readings", conversions), ("signals", rules), ("conditions", edges)):
        if expressions:
            query = "SELECT *, " + ", ".join(expressions) + f" FROM ({query}) {alias}"
    return "SELECT " + ", ".join(fields) + f" FROM ({query}) snapshot"


def palette(panel, field, colors):
    steps = [{"value": value, "color": color} for value, color in colors]
    panel["fieldConfig"]["overrides"].append({
        "matcher": {"id": "byName", "options": field},
        "properties": [{"id": "color", "value": {"mode": "thresholds"}},
                       {"id": "thresholds", "value": {"mode": "absolute", "steps": steps}}]})


def node_color(node):
    if bound_color(node):
        return {"field": f"c{node.id}"}
    return {"fixed": node.color}


def configure(panel, scene):
    nodes = {n.id: n for n in scene.nodes}
    for node in scene.nodes:
        if bound_color(node):
            palette(panel, f"c{node.id}", [(None, MUTED), *sorted(set(STATE_CODES.values())),
                                          (-2, MUTED), (-1, UNKNOWN), (0, node.color),
                                          *((j, r.color) for j, r in enumerate(node.colors, 1))])
    for edge in scene.links:
        if dynamic(edge, nodes):
            active = "#229C89" if edge.active_when or edge.direction_from else LINE
            palette(panel, f"e{edge.start}_{edge.end}",
                    [(None, "transparent"), (1, UNKNOWN), (2, MUTED), (3, active)])


def description(scene):
    notes = ["Срез на конец периода дашборда."]
    if any(n.colors for n in scene.nodes):
        notes.append("Правила меняют цвет рамки и подписи.")
    if any(n.visible_when for n in scene.nodes):
        notes.append("Вместо скрытого элемента остаётся рамка с надписью «Скрыто». "
                     "Знак «?» означает неизвестную видимость. Условия не ограничивают доступ к данным.")
    nodes = {n.id: n for n in scene.nodes}
    if any(dynamic(edge, nodes) for edge in scene.links):
        notes.append("Активная связь отмечена зелёной стрелкой. Серая линия без стрелки означает отсутствие активности, "
                     "янтарная — недостаток данных.")
    if any(n.fill_from for n in scene.nodes):
        notes.append("Заполнение показано в процентах.")
    if any(n.kind == "image" for n in scene.nodes):
        notes.append("Изображения заменены подписями.")
    if any(n.kind in ("diamond", "gauge") for n in scene.nodes):
        notes.append("Шкалы и ромбы представлены блоками.")
    if any(n.kind == "circle" for n in scene.nodes):
        notes.append("Индикаторы показаны эллипсами.")
    if any(n.child for n in scene.nodes):
        notes.append("Переходы к дочерним схемам доступны в приложении.")
    return " ".join(notes)
