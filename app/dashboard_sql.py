"""Запросы к локальным представлениям Grafana. Имена и параметры объектов остаются в БД."""

SHIFT = "${shift:sqlstring}"


def shifts(key):
    return f"""
        SELECT 'Предыдущая смена' AS __text, 'previous' AS __value
        UNION ALL SELECT 'Текущая смена', 'current'
        UNION ALL SELECT * FROM (
            SELECT to_char(w.starts_at AT TIME ZONE c.zone,'DD.MM.YYYY HH24:MI') ||
                   ' — ' || to_char(w.ends_at AT TIME ZONE c.zone,'HH24:MI'),
                   w.job_id::text
            FROM public.h2g_balance_windows w JOIN public.h2g_balance_catalog c USING(calculation_id,version)
            WHERE calculation_id={key} ORDER BY w.ends_at DESC LIMIT 200
        ) recent
    """


def selected(key, unit):
    # При отсутствии результата именно этой смены не подставляем другую.
    if unit not in ("kg", "t"):
        raise ValueError("Неизвестная единица баланса")
    return f"""
        WITH catalog AS (
            SELECT *, unit='{unit}' AS matching_unit FROM public.h2g_balance_catalog WHERE calculation_id={key}
        ), picked AS (
            (SELECT s.starts_at,s.ends_at FROM public.h2g_shifts s JOIN catalog USING(calendar_id)
             WHERE ({SHIFT}='current' AND is_current) OR ({SHIFT}='previous' AND s.ends_at<=now())
             ORDER BY s.starts_at DESC LIMIT 1)
            UNION ALL
            SELECT starts_at,ends_at FROM public.h2g_balance_windows
            WHERE calculation_id={key} AND job_id::text={SHIFT}
        ), chosen AS (
            SELECT c.*, p.starts_at,p.ends_at,w.job_id,w.state,w.quality,w.coverage,w.calculated_at,
                   w.available_until,w.residual,w.inlet,w.outlet,w.stock_change,w.relative,w.uncertainty
            FROM catalog c LEFT JOIN picked p ON true LEFT JOIN public.h2g_balance_windows w
            ON c.matching_unit AND w.calculation_id=c.calculation_id AND w.version=c.version
            AND w.starts_at=p.starts_at AND w.ends_at=p.ends_at
        )
    """


STATUS = """
    SELECT
      CASE WHEN NOT matching_unit THEN 'Единица изменилась · опубликуйте шаблон заново'
           WHEN starts_at IS NULL THEN 'Смена недоступна'
           WHEN ends_at>now() THEN 'Смена идёт · итог после завершения'
           WHEN quality='INCOMPLETE' THEN 'Недостаточно данных'
           WHEN quality='PARTIAL' THEN 'Частичный баланс'
           WHEN quality='GOOD' THEN 'Рассчитано'
           WHEN state='error' THEN 'Ошибка расчёта'
           WHEN state='cancelled' THEN 'Задание отменено'
           WHEN state='waiting' THEN 'Догрузка данных'
           WHEN state IN ('queued','running','stale') THEN 'Пересчёт'
           ELSE 'Нет задания за смену' END AS "Состояние",
      round(coverage::numeric*100,2) AS "Покрытие, %",
      to_char(available_until AT TIME ZONE zone,'DD.MM HH24:MI:SS') AS "Данные до",
      zone AS "Часовой пояс", asset AS "Объект", material AS "Материал",
      to_char(starts_at AT TIME ZONE zone,'DD.MM.YYYY HH24:MI') AS "Начало",
      to_char(ends_at AT TIME ZONE zone,'DD.MM.YYYY HH24:MI') AS "Конец",
      to_char(calculated_at AT TIME ZONE zone,'DD.MM HH24:MI:SS') AS "Расчёт",
      version AS "Версия",unit AS "Ед."
    FROM chosen
"""

DETAIL = """
    FROM chosen c JOIN public.h2g_balance_detail d USING(job_id,calculation_id,version,starts_at,ends_at)
"""

COMPONENTS = """
    SELECT e->>'name' AS "Составляющая",e->>'tag_name' AS "Тег",
           CASE e->>'role' WHEN 'inlet' THEN 'Вход' WHEN 'outlet' THEN 'Выход' ELSE 'Запас' END AS "Роль",
           e->>'input_unit' AS "Исх. ед.",(e->>'raw')::float8 AS "До поправки",
           (e->>'value')::float8 AS "Итог",unit AS "Ед.",(e->>'uncertainty')::float8 AS "Неопределённость",
           round((e->>'coverage')::numeric*100,2) AS "Покрытие, %",
           coalesce((SELECT string_agg(note,' · ') FROM jsonb_array_elements_text(e->'warnings') note),'') AS "Замечания"
""" + DETAIL + " CROSS JOIN LATERAL jsonb_array_elements(d.components) e"

TRACE = DETAIL + " CROSS JOIN LATERAL jsonb_array_elements(d.trace) e"
TIME = "to_timestamp((e->>'time')::float8)"
LABELS = {
    "inlet": "Поступило", "outlet": "Вышло", "stock": "Изменение запаса",
    "residual": "Невязка", "rate": "Изменение невязки за час"
}


def trace(fields, detail=False):
    axis = TIME + " AS time" if detail else f"""to_char({TIME} AT TIME ZONE zone,'HH24:MI') AS "Момент" """
    expressions = [f"""(e->>'{field}')::float8 AS "{LABELS[field]}" """ for field in fields]
    limits = f" WHERE {TIME} BETWEEN $__timeFrom() AND $__timeTo()" if detail else ""
    return "SELECT " + ", ".join([axis, *expressions]) + TRACE + limits + " ORDER BY " + TIME


def link_columns(start, end):
    return f"""(extract(epoch FROM {start})*1000)::bigint AS from_ms,
               (extract(epoch FROM {end})*1000)::bigint AS to_ms, job_id::text AS selected_id"""


ANOMALIES = """
    SELECT CASE e->>'state' WHEN 'QUALITY' THEN 'Качество' WHEN 'UNSYNCED' THEN 'Догрузка'
           WHEN 'RECOVERY' THEN 'Данные восстановлены' WHEN 'RETURN' THEN 'Возврат'
           WHEN 'CHANGE' THEN 'Резкое изменение' WHEN 'DRIFT' THEN 'Устойчивое отклонение'
           ELSE 'Отклонение' END AS "Интервал",
           to_char(a AT TIME ZONE zone,'DD.MM HH24:MI:SS') AS "Начало",
           to_char(b AT TIME ZONE zone,'DD.MM HH24:MI:SS') AS "Конец",
           round((e->>'duration')::numeric,1) AS "Секунд",
           (e->>'change')::float8 AS "Изменение", (e->>'residual')::float8 AS "Невязка",
           (SELECT string_agg(label,', ') FROM jsonb_array_elements_text(e->'components') label) AS "Сигналы",
""" + link_columns("a","b") + DETAIL + """
    CROSS JOIN LATERAL jsonb_array_elements(d.anomalies) e
    CROSS JOIN LATERAL (SELECT to_timestamp((e->>'start')::float8) AS a,
                               to_timestamp((e->>'end')::float8) AS b) bounds ORDER BY a
"""

COMPARISON = """
    SELECT * FROM (
        SELECT to_char(w.starts_at AT TIME ZONE c.zone,'DD.MM.YY HH24:MI') AS "Смена",
               w.inlet AS "Поступило",w.outlet AS "Вышло",w.stock_change AS "Изменение запаса",
               w.residual AS "Невязка", c.unit AS "Ед.", w.quality AS "Качество",
               round(w.coverage::numeric*100,2) AS "Покрытие, %",
""" + link_columns("w.starts_at","w.ends_at").replace("job_id::text","w.job_id::text") + """
        FROM chosen c JOIN public.h2g_balance_windows w USING(calculation_id,version)
        WHERE c.matching_unit AND w.ends_at<=least(c.ends_at,now()) AND c.ends_at IS NOT NULL
        ORDER BY w.ends_at DESC LIMIT 14
    ) recent ORDER BY from_ms
"""

SIGNALS = """
    SELECT t.source_id AS "Источник",t.name AS "Сигнал", t.unit AS "Исх. ед.",
           s.synced_from AS "Подтверждено после",s.synced_until AS "Данные до",
           CASE WHEN s.synced_from IS NULL OR s.synced_from>=c.starts_at THEN 'Проверить начало'
                WHEN s.synced_until IS NULL OR s.synced_until<least(c.ends_at,now()) THEN 'Догрузка'
                ELSE 'Архив прочитан' END AS "Чтение"
    FROM chosen c JOIN public.h2g_balance_signals t USING(calculation_id,version)
    LEFT JOIN public.tag_sync s USING(tag_id) WHERE c.starts_at IS NOT NULL ORDER BY 1,2
"""


def raw(role):
    # Запрашиваем только выбранный фрагмент смены. Исходные точки без замены плохих измерений нулём.
    return f"""
        , bounds AS (
            SELECT c.calculation_id, c.version, greatest(c.starts_at,$__timeFrom()) AS a,
                   least(c.ends_at,$__timeTo()) AS b
            FROM chosen c WHERE c.starts_at IS NOT NULL
        )
        SELECT sample.ts AS time, t.name AS metric,
               CASE WHEN sample.quality=0 THEN sample.value END AS value
        FROM bounds JOIN public.h2g_balance_signals t USING(calculation_id,version)
        CROSS JOIN LATERAL (
            (SELECT a AS ts,v.quality,v.value FROM public.tag_value v
             WHERE v.tag_id=t.tag_id AND v.ts<a AND t.method IS DISTINCT FROM 'events'
               AND NOT EXISTS (SELECT FROM public.tag_value m WHERE m.tag_id=t.tag_id AND m.ts=a)
             ORDER BY v.ts DESC LIMIT 1)
            UNION ALL
            (SELECT v.ts,v.quality,v.value FROM public.tag_value v
             WHERE v.tag_id=t.tag_id AND v.ts>=a AND v.ts<b ORDER BY v.ts LIMIT 10001)
        ) sample WHERE a<b AND t.role='{role}' ORDER BY time,metric LIMIT 20000
    """


SOURCES = """
    SELECT s.source_id AS "Источник",
           CASE WHEN d.sampled_at IS NULL OR now()-d.sampled_at>interval '90 seconds' THEN 'Нет связи с приложением'
                ELSE CASE d.sources->>s.source_id WHEN 'live' THEN 'Идёт'
                     WHEN 'error' THEN 'Ошибка' WHEN 'starting' THEN 'Подключение'
                     WHEN 'backfill' THEN 'Догрузка' ELSE 'Остановлено' END END AS "Копирование",
           coalesce(h.active_tags,0) AS "Тегов",h.unverified_tags AS "Без начала архива",
           h.oldest_sync AS "Скопировано до",CASE WHEN h.oldest_sync IS NOT NULL
             THEN greatest(0,extract(epoch FROM now()-h.oldest_sync))::bigint END AS "Задержка, с",
           h.rows_stored AS "Записей"
    FROM (SELECT source_id FROM public.h2g_source_health
          UNION SELECT jsonb_object_keys(sources) FROM public.dashboard_status) s
    LEFT JOIN public.h2g_source_health h USING(source_id)
    LEFT JOIN public.dashboard_status d ON true ORDER BY 1
"""

JOBS = """
    SELECT name AS "Показатель",CASE state WHEN 'queued' THEN 'Очередь' WHEN 'waiting' THEN 'Ожидание'
           WHEN 'running' THEN 'Вычисление' ELSE 'Ошибка' END AS "Состояние",
           jobs AS "Окон",oldest_end AS "Старейшее окно",extract(epoch FROM now()-oldest_end)::bigint AS "Задержка, с"
    FROM public.h2g_job_health ORDER BY oldest_end LIMIT 200
"""

QUALITY = """
    SELECT t.source_id AS "Источник",v.name AS "Тег",ts AS "Последняя запись",synced_until AS "Прочитано до",
        CASE WHEN ts IS NULL THEN 'Нет измерений' WHEN quality<>0 THEN 'Плохая запись'
             ELSE 'Начало не подтверждено' END AS "Причина"
    FROM public.tag_latest v JOIN public.tag t USING(tag_id) LEFT JOIN public.tag_sync USING(tag_id,synced_until)
    WHERE v.active AND (ts IS NULL OR quality<>0 OR synced_from IS NULL)
    ORDER BY 1,2 LIMIT 200
"""
