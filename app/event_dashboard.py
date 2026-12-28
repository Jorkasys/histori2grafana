"""Локальная панель расследования для одного объекта."""
from .dashboards import DB, panel, target


def panels(key, definition):
    base = f"""
        WITH period AS (
            SELECT e.*, greatest(starts_at,$__timeFrom()) AS a, least(ends_at,$__timeTo()) AS b
            FROM public.h2g_events e WHERE asset_id={key}
              AND starts_at<$__timeTo() AND ends_at>$__timeFrom()
        )
    """
    yield panel("Текущие состояния и предупреждения",f"""
        SELECT name AS "Событие",starts_at AS "Начало",ends_at AS "Данные до",
               round(seconds::numeric/60,2) AS "Минут",reason AS "Качество"
        FROM public.h2g_events WHERE asset_id={key} AND active ORDER BY starts_at
    """,height=5)
    line = panel("Состояния объекта",base+"""
        SELECT a AS time,b AS "timeEnd",name AS "Состояние"
        FROM period WHERE kind<>'alarm' ORDER BY a LIMIT 10000
    ""","state-timeline",height=5)
    palette = {r["name"]:{"color":r["color"]} for r in definition["rules"]}
    palette["Неизвестно"] = {"color":"#87909e"}
    line["fieldConfig"]["defaults"].update(mappings=[{"type":"value","options":palette}],
                                             custom={"spanNulls":False})
    line["options"] = {"mergeValues":True}
    yield line
    yield panel("Продолжительность состояний",base+"""
        SELECT name AS "Состояние",sum(extract(epoch FROM b-a))::float8 AS "Длительность"
        FROM period WHERE kind<>'alarm' GROUP BY name ORDER BY 2 DESC
    ""","barchart",unit="s",width=12)
    yield panel("Остановки по сменам · без календаря по часам UTC",base+"""
        , segments AS (
            SELECT s.starts_at AS bucket, to_char(s.starts_at AT TIME ZONE s.zone,'DD.MM HH24:MI')||
                   ' · '||s.shift_name AS label,p.kind,
                   extract(epoch FROM least(s.ends_at,p.b)-greatest(s.starts_at,p.a)) AS duration
            FROM public.h2g_shifts s JOIN period p ON s.starts_at<p.b AND s.ends_at>p.a
            WHERE s.calendar_id::text=${calendar:sqlstring} AND p.kind<>'alarm'
            UNION ALL
            SELECT h,to_char(h AT TIME ZONE 'UTC','DD.MM HH24:MI'),p.kind,
                   extract(epoch FROM least(h+interval '1 hour',p.b)-greatest(h,p.a))
            FROM period p CROSS JOIN LATERAL generate_series(date_trunc('hour',p.a,'UTC'),
                p.b-interval '1 microsecond',interval '1 hour') h
            WHERE ${calendar:sqlstring}='0' AND p.kind<>'alarm'
        )
        SELECT label AS "Смена",
               sum(CASE WHEN kind='stop' THEN duration ELSE 0 END)::float8 AS "Остановка",
               sum(CASE WHEN kind='unknown' THEN duration ELSE 0 END)::float8 AS "Неизвестно"
        FROM segments GROUP BY bucket,label ORDER BY bucket
    ""","barchart",unit="s",width=12)
    listing = panel("Журнал · выберите событие для разбора",base+"""
        SELECT name AS "Событие",starts_at AS "Начало",ends_at AS "Конец фрагмента",
               round(extract(epoch FROM b-a)/60,2) AS "Минут в периоде",
               CASE WHEN confirmed THEN 'Подтверждена' ELSE '—' END AS "Причина",
               reason AS "Качество",version AS "Версия",
               (extract(epoch FROM starts_at)*1000)::bigint AS from_ms,
               (extract(epoch FROM ends_at)*1000)::bigint AS to_ms
        FROM period ORDER BY starts_at DESC LIMIT 500
    """)
    rules = listing["fieldConfig"]["overrides"]
    for field in ("from_ms","to_ms"):
        rules.append({"matcher":{"id":"byName","options":field},
                      "properties":[{"id":"custom.hidden","value":True}]})
    rules.append({"matcher":{"id":"byName","options":"Событие"},"properties":[
        {"id":"links","value":[{"title":"Разобрать интервал","targetBlank":True,
         "url":'/d/${__dashboard.uid}/events?from=${__data.fields["from_ms"]}&to=${__data.fields["to_ms"]}&var-calendar=${calendar}'}]}]})
    yield listing
    signals = panel("Исходные значения · до 20 000 точек",f"""
        SELECT v.ts AS time,t.name AS metric,CASE WHEN v.quality=0 THEN v.value END AS value
        FROM public.h2g_event_signals s JOIN public.tag t USING(tag_id)
        CROSS JOIN LATERAL (
            (SELECT $__timeFrom()::timestamptz AS ts,x.value,x.quality FROM public.tag_value x
             WHERE x.tag_id=t.tag_id AND x.ts<$__timeFrom()
             AND NOT EXISTS (SELECT FROM public.tag_value m WHERE m.tag_id=t.tag_id AND m.ts=$__timeFrom())
             ORDER BY x.ts DESC LIMIT 1)
            UNION ALL
            (SELECT x.ts,x.value,x.quality FROM public.tag_value x WHERE x.tag_id=t.tag_id
             AND x.ts>=$__timeFrom() AND x.ts<$__timeTo() ORDER BY x.ts LIMIT 20000)
        ) v WHERE s.asset_id={key} ORDER BY time,metric LIMIT 20000
    ""","timeseries")
    signals["fieldConfig"]["defaults"]["custom"]["lineInterpolation"] = "stepAfter"
    signals["description"] = ("Значения до преобразования. В начале показана последняя известная "
                              "точка слева. Для оценки давности и качества используйте паспорт тега.")
    yield signals
    yield panel("Обработка архива · сутки UTC",f"""
        SELECT day AS "Дата", status AS "Статус",computed_until AS "Рассчитано до",
            refreshed_at AS "Обновление",conflict_s AS "Конфликты, с",version AS "Версия"
        FROM public.h2g_event_status WHERE asset_id={key} ORDER BY day DESC LIMIT 31
    """,height=6)


def configure(board,key):
    for item in board["panels"]:
        for rule in item["fieldConfig"]["overrides"]:
            for prop in rule["properties"]:
                if prop["id"]=="links":
                    for link in prop["value"]:
                        link["url"] = link["url"].replace("${__dashboard.uid}",board["uid"])
    calendars = """
        SELECT 'Без расписания' AS __text,'0' AS __value UNION ALL
        SELECT DISTINCT calendar_name,calendar_id::text FROM public.h2g_shifts
    """
    board["templating"]["list"].append({"name":"calendar","label":"Календарь","type":"query",
        "datasource":DB,"query":calendars,"definition":calendars,"refresh":1,
        "current":{"value":"0","text":"Без расписания"}})
    query = target(f"""
        SELECT starts_at AS time, name AS text FROM public.h2g_events WHERE asset_id={key}
        AND starts_at>=$__timeFrom() AND starts_at<$__timeTo()
        AND kind IN ('alarm','stop','unknown') ORDER BY starts_at LIMIT 500
    """)
    board["annotations"] = {"list":[{"name":"События","enable":True,"datasource":DB,
        "iconColor":"#ed993c","target":query,"rawSql":query["rawSql"]}]}
