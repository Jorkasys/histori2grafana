"""Шаблоны Grafana OSS для локальной публикации."""
from datetime import timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from . import dashboard_sql as sql

DB = {"type": "postgres", "uid": "historian-db"}
TEMPLATES = {
    "balance": "Материальный баланс",
    "overview": "Обзор смены",
    "investigate": "Расследование расхождений",
    "compare": "Сравнение смен",
    "events": "Состояния и простои",
    "quality": "Качество данных",
    "sources": "Состояние источников",
    "metric": "Динамика показателя",
}
BALANCE_BOARDS = {"balance", "overview", "investigate", "compare"}
TYPES = ("stat", "timeseries", "table", "gauge", "bargauge", "barchart", "state-timeline", "heatmap", "canvas")
COLORS = {"inlet": "blue", "outlet": "green", "stock_change": "purple", "residual": "orange"}
TITLES = {"inlet": "Поступило", "outlet": "Вышло", "stock_change": "Изменение запаса", "residual": "Невязка"}


class Panel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    calculation_id: int = Field(gt=0, le=2147483647)
    kind: str = "stat"
    period: Literal["dashboard", "last", "current", "previous", "day", "fixed", "offset"] = "dashboard"
    minutes: int = Field(default=60, ge=1, le=576000)
    calendar_id: int | None = Field(default=None, gt=0, le=2147483647)
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    minimum: float | None = None
    maximum: float | None = None

    @model_validator(mode="after")
    def check(self):
        if self.kind not in TYPES:
            raise ValueError("Выберите тип панели")
        if self.period in ("current", "previous", "day") and not self.calendar_id:
            raise ValueError("Выберите календарь")
        if self.period == "fixed" and (not self.start or not self.end or
                                      not timedelta(0) < self.end-self.start <= timedelta(days=400)):
            raise ValueError("Укажите период до 400 суток")
        if self.kind in ("gauge", "bargauge") and (
                self.minimum is None or self.maximum is None or self.minimum>=self.maximum):
            raise ValueError("Проверьте границы шкалы")
        if self.kind in ("timeseries", "state-timeline", "heatmap") and self.period != "dashboard":
            raise ValueError("Для отдельного периода используйте столбцы, таблицу или итог. "
                             "У временного графика ось совпадает с периодом дашборда.")
        return self


def period(panel):
    if panel.period == "dashboard":
        return "$__timeFrom()::timestamptz, $__timeTo()::timestamptz"
    if panel.period == "offset":
        delta = f" - interval '{panel.minutes} minutes'"
        return f"$__timeFrom()::timestamptz{delta}, $__timeTo()::timestamptz{delta}"
    if panel.period == "fixed":
        return f"'{panel.start.isoformat()}'::timestamptz, '{panel.end.isoformat()}'::timestamptz"
    if panel.period == "last":
        return f"now()-interval '{panel.minutes} minutes', now()"
    table = "h2g_calendar_days" if panel.period == "day" else "h2g_shifts"
    where = {"current": "is_current", "previous": "ends_at<=now()", "day": "true"}[panel.period]
    return (f"starts_at,ends_at FROM public.{table} WHERE calendar_id={panel.calendar_id} "
            f"AND {where} ORDER BY starts_at DESC LIMIT 1")


def target(query, series=False):
    return {"datasource": DB, "format": "time_series" if series else "table",
            "editorMode": "code", "refId": "A", "rawQuery": True, "rawSql": query.strip()}


def panel(title, query, kind="table", *, height=8, width=24, unit=None, color=None):
    defaults = {"noValue": "—"}
    if unit:
        defaults["unit"] = unit
    # Встроенный порог Grafana для числовых панелей не учитывает единицы и
    # направление показателя. Не сигнализируем об аварии без заданного правила.
    if color is None and kind in ("stat","gauge","bargauge","canvas"):
        color = "blue"
    if color:
        defaults["color"] = {"mode": "fixed", "fixedColor": color}
    options = {}
    if kind in ("stat", "gauge", "bargauge"):
        options = {"reduceOptions": {"values": False, "fields": "", "calcs": ["last"]},
                   "graphMode": "none", "textMode": "value"}
    if kind == "timeseries":
        defaults["custom"] = {"spanNulls": False, "showPoints": "auto", "fillOpacity": 6}
        options = {"tooltip": {"mode": "multi"}}
    if kind == "barchart":
        options = {"orientation": "vertical", "showValue": "never", "tooltip": {"mode": "multi"},
                   "xTickLabelSpacing": 100}
    if kind == "heatmap":
        options = {"calculate": True}
    if kind == "canvas":
        options = {"inlineEditing": False, "root": {"name": "Frame", "type": "frame", "elements": [
            {"name": "Итог", "type": "metric-value", "placement": {"top": 15, "left": 15, "width": 240,
             "height": 75}, "config": {"text": {"field": "Итог", "mode": "field"}, "size": 32}}
        ]}}
    return {"title": title, "type": kind, "datasource": DB,
            "gridPos": {"h": height, "w": width}, "options": options,
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "targets": [target(query, kind in ("timeseries", "heatmap"))]}


def linked(item, key, column):
    link = (f"/d/h2g-investigate-{key}/detail?var-shift="
            '${__data.fields["selected_id"]}&from=${__data.fields["from_ms"]}&to=${__data.fields["to_ms"]}')
    rules = item["fieldConfig"]["overrides"]
    for field in ("from_ms", "to_ms", "selected_id"):
        rules.append({"matcher": {"id": "byName", "options": field},
                      "properties": [{"id": "custom.hidden", "value": True}]})
    rules.append({"matcher": {"id": "byName", "options": column}, "properties": [
        {"id": "links", "value": [{"title": "Разобрать интервал", "url": link, "targetBlank": True}]}
    ]})
    return item


def balance_panels(template, key, unit):
    prefix = sql.selected(key,unit)
    status = panel("Выбранная смена", prefix+sql.STATUS, height=4)
    status["fieldConfig"]["overrides"] = [
        {"matcher":{"id":"byName", "options":field}, "properties":[{"id":"custom.width","value":width}]}
        for field,width in (("Состояние",280),("Покрытие, %",115),("Часовой пояс",145))
    ]
    yield status
    if template == "investigate":
        yield panel("Невязка с начала смены", prefix+sql.trace(["residual"], True), "timeseries",
                    unit=unit, width=12)
        yield panel("Скорость изменения невязки", prefix+sql.trace(["rate"], True), "timeseries",
                    unit=unit+"/ч", width=12)
        yield panel("Накопленные величины", prefix+sql.trace(["inlet","outlet","stock"], True),
                    "timeseries", unit=unit)
        for role, name in (("inlet","Входы"),("outlet","Выходы"),("stock","Запасы"),("auxiliary","Условия и плотность")):
            item = panel(name+" · исходные значения", prefix+sql.raw(role), "timeseries", width=12)
            item["description"] = ("Исходные значения в единицах тегов. Для непрерывных сигналов "
                                   "показано последнее состояние до начала. До 10 001 точки на сигнал "
                                   "и 20 000 на панель. При плотной записи сузьте период.")
            item["fieldConfig"]["defaults"]["custom"]["lineInterpolation"] = "stepAfter"
            yield item
        yield panel("Состояние чтения исходных сигналов", prefix+sql.SIGNALS)
        yield panel("Составляющие за всю смену", prefix+sql.COMPONENTS)
        return
    if template != "compare":
        for field, title in TITLES.items():
            yield panel(title, prefix+f'SELECT {field} AS "Итог" FROM chosen', "stat",
                        height=5, width=6, unit=unit, color=COLORS[field])
    if template == "balance":
        yield panel("Поступление и выход с начала смены", prefix+sql.trace(["inlet","outlet"]),
                    "barchart", width=12, unit=unit)
        yield panel("Динамика невязки", prefix+sql.trace(["residual"]), "barchart", width=12, unit=unit)
        yield panel("Составляющие", prefix+sql.COMPONENTS)
        yield panel("Пояснения к расчёту", prefix+' SELECT jsonb_array_elements_text(d.warnings) AS "Причина" '
                    +sql.DETAIL, height=4)
    if template != "compare":
        yield linked(panel("Отклонения · выберите интервал для разбора", prefix+sql.ANOMALIES), key, "Интервал")
        yield panel("Готовность архива", prefix+sql.SIGNALS)
    if template in ("balance", "compare"):
        yield panel("Невязка по сменам", prefix+' SELECT "Смена","Невязка" FROM ('+sql.COMPARISON+
                    ') compare ORDER BY from_ms', "barchart", unit=unit)
    yield linked(panel("Последние 14 смен · выберите смену для разбора", prefix+sql.COMPARISON),
                 key, "Смена")


def health_panels(template):
    yield panel("Размер базы", "SELECT pg_database_size(current_database()) AS bytes", "stat",
                width=8, height=5, unit="bytes")
    yield panel("Свободно на диске приложения", """
        SELECT free_bytes FROM public.dashboard_status WHERE sampled_at>=now()-interval '90 seconds'
    """, "stat", width=8, height=5, unit="bytes")
    yield panel("Возраст снимка приложения", """
        SELECT extract(epoch FROM now()-sampled_at)::float8 AS age FROM public.dashboard_status
    """, "stat", width=8, height=5, unit="s")
    yield panel("Копирование и задержки", sql.SOURCES)
    yield panel("Очередь и ошибки вычислений", sql.JOBS)
    if template == "quality":
        yield panel("Теги для проверки · последние показания", sql.QUALITY)
        yield panel("Неполные результаты за выбранный период", """
            SELECT name AS "Показатель",ends_at AS "Конец",quality AS "Качество",
                   round(coverage::numeric*100,2) AS "Покрытие, %"
            FROM public.h2g_calculated_values WHERE quality<>'GOOD' AND $__timeFilter(ends_at)
            ORDER BY ends_at DESC LIMIT 200
        """)


def metric_panel(spec, name, unit, version):
    base = f"""
        WITH bounds(a,b) AS (SELECT {period(spec)}), points AS (
            SELECT v.* FROM public.h2g_metric_windows v CROSS JOIN bounds
            WHERE v.calculation_id={spec.calculation_id} AND v.version={version}
              AND v.ends_at>a AND v.ends_at<=b
              AND v.ends_at>b-interval '400 days'
        )
    """
    if spec.kind == "table":
        select = ('SELECT starts_at AS "Начало",ends_at AS "Конец",value AS "Итог",quality AS "Качество",'
                  'coverage*100 AS "Покрытие, %" FROM points ORDER BY ends_at DESC LIMIT 500')
    elif spec.kind == "barchart":
        select = ('SELECT ends_at::text AS "Конец",value AS "Итог" FROM '
                  '(SELECT * FROM points ORDER BY ends_at DESC LIMIT 200) recent ORDER BY recent.ends_at')
    elif spec.kind == "state-timeline":
        select = 'SELECT ends_at AS time,quality AS "Качество" FROM points ORDER BY ends_at LIMIT 10000'
    elif spec.kind in ("timeseries","heatmap"):
        select = ('SELECT ends_at AS time,value AS "Итог" FROM '
                  '(SELECT * FROM points ORDER BY ends_at DESC LIMIT 10000) recent ORDER BY ends_at')
    else:
        select = 'SELECT value AS "Итог" FROM points ORDER BY ends_at DESC,starts_at DESC LIMIT 1'
    title = name.replace("$","＄") + f" · v{version}"
    item = panel(title, base+select, spec.kind, unit=unit if spec.kind not in ("table","state-timeline") else None)
    item["description"] = ("Только достоверные итоги выбранной версии. После изменения формулы "
                           "опубликуйте дашборд заново. Окно определяется по времени окончания. "
                           "До 400 дней, 10 000 точек, 500 строк таблицы или 200 столбцов.")
    if spec.kind in ("gauge","bargauge"):
        item["fieldConfig"]["defaults"].update(min=spec.minimum,max=spec.maximum)
    return item


def build(uid, title, template, items, key=None, editable=False):
    variables = []
    if key:
        query = sql.shifts(key)
        variables.append({"name":"shift", "label":"Смена", "type":"query", "datasource":DB,
                          "query":query, "definition":query, "refresh":1, "multi":False, "includeAll":False,
                          "current":{"value":"previous", "text":"Предыдущая смена"}})
    if template == "investigate":
        items.append({"title":"Как читать графики", "type":"text", "gridPos":{"w":24,"h":4},
                      "options":{"mode":"markdown","content":"Время расследования задаёт верхний фильтр. "
                                 "Итоги и покрытие относятся ко всей смене. Разрывы требуют проверки качества. "
                                 "Невязка сама по себе не подтверждает потери."}})
    x = y = row = 0
    for i, item in enumerate(items,1):
        grid = item["gridPos"]
        if x + grid["w"] > 24:
            x, y, row = 0, y + row, 0
        grid.update(x=x,y=y)
        item["id"] = i
        x += grid["w"]
        row = max(row, grid["h"])
    return {"uid":uid,"title":title,"schemaVersion":39,"timezone":"browser","editable":editable,
            "graphTooltip":1,"refresh":"30s","tags":["historian2grafana","copy" if editable else "managed"],
            "time":{"from":"now-24h","to":"now"},"templating":{"list":variables},"panels":items}
