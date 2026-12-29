"""Детализация по сохранённой привязке элемента. Все границы заданы временем среза."""


async def details(conn, node, at):
    asset = node.key if node.source == "state" else node.asset_id
    tag = node.key if node.source == "tag" else None
    metric = node.key if node.source == "calc" else None
    result = {"node_id": node.id, "at": at, "asset": None, "events": [], "tags": [],
              "metrics": [], "balances": []}
    if asset:
        info = await conn.fetchrow("""
            SELECT a.asset_id,a.name,a.kind,a.description,coalesce(c.enabled,false) AS enabled
            FROM asset a LEFT JOIN event_current c USING(asset_id) WHERE a.asset_id=$1
        """, asset)
        if info:
            result["asset"] = dict(info)
        result["connections"] = [dict(row) for row in await conn.fetch("""
            SELECT l.link_id,l.version,l.start_id,l.end_id,l.settings->>'name' AS name,
                   l.settings->>'direction' AS direction,a.name AS origin,b.name AS destination,
                   m.name AS material
            FROM asset_link_current l JOIN asset a ON a.asset_id=l.start_id
            JOIN asset b ON b.asset_id=l.end_id JOIN material m USING(material_id)
            WHERE l.start_id=$1 OR l.end_id=$1 ORDER BY l.link_id
        """, asset)]
        result["state"] = await conn.fetchval("""
            SELECT name FROM h2g_events WHERE asset_id=$1 AND kind<>'alarm'
              AND starts_at<=$2 AND (ends_at>$2 OR (active AND $2-ends_at<interval '90 seconds'))
            ORDER BY starts_at DESC LIMIT 1
        """, asset, at)
        # На границе показываем уже новое состояние. Не раскрываем будущий конец.
        events = await conn.fetch("""
            SELECT name,kind,starts_at,least(ends_at,$2) AS ends_at,
                   ends_at > $2 OR (active AND $2-ends_at<interval '90 seconds') AS current
            FROM h2g_events WHERE asset_id=$1 AND starts_at<=$2
              AND ends_at>$2::timestamptz-interval '24 hours'
            ORDER BY starts_at DESC,event_id DESC LIMIT 6
        """, asset, at)
        result["events"] = [dict(row) for row in events]

    # Связь с объектом задаётся явно. Совпадение имени тега не определяет объект.
    tags = await conn.fetch("""
        SELECT t.tag_id,t.name,t.unit,t.source_id,t.datatype
        FROM tag t JOIN (
            SELECT tag_id FROM asset_tag WHERE asset_id=$1
            UNION SELECT tag_id FROM h2g_event_signals WHERE asset_id=$1
            UNION SELECT tag_id FROM calculation_inputs WHERE $2::int IS NOT NULL AND calculation_id=$2
            UNION SELECT $3::int
        ) links USING(tag_id)
        ORDER BY (t.tag_id=$3) DESC,t.name,t.tag_id LIMIT 41
    """, asset, metric, tag)
    result["tags"] = [dict(row) for row in tags[:40]]
    result["more_tags"] = len(tags) > 40
    if metric:
        rows = await conn.fetch("""
            SELECT starts_at,ends_at,value,quality FROM h2g_metric_windows
            WHERE calculation_id=$1 AND ends_at<=$2 AND ends_at>$2::timestamptz-interval '24 hours'
            ORDER BY ends_at DESC,starts_at DESC LIMIT 48
        """, metric, at)
        result["history"] = [dict(row) for row in reversed(rows)]
    for balance in (False, True):
        if balance and not (asset or metric):
            continue
        # Сначала выбираем последнее окно, включая устаревшие и ожидающие задания.
        # Для показателя отображаем только значение с подтверждённым качеством.
        rows = await conn.fetch("""
            WITH selected AS (
                SELECT c.calculation_id,c.version,c.name,v.options->>'unit' AS unit,
                       b.calculation_id IS NOT NULL AS balance, c.calculation_id=$3 AS primary_metric
                FROM calculation c JOIN calculation_version v USING(calculation_id,version)
                LEFT JOIN balance_version b USING(calculation_id,version)
                WHERE c.enabled AND (b.calculation_id IS NOT NULL)=$5 AND
                  (c.calculation_id=$3 OR b.asset_id=$1 OR
                    (b.calculation_id IS NULL AND EXISTS (
                        SELECT FROM calculation_tag t
                        WHERE t.calculation_id=c.calculation_id AND t.version=c.version AND
                          (t.tag_id=$2 OR t.tag_id IN (SELECT tag_id FROM asset_tag WHERE asset_id=$1)
                           OR t.tag_id IN (SELECT tag_id FROM h2g_event_signals WHERE asset_id=$1))
                    )))
                ORDER BY primary_metric DESC NULLS LAST,c.name,c.calculation_id LIMIT 13
            )
            SELECT s.*,j.job_id::text,j.starts_at,j.ends_at,w.quality,w.coverage,w.value,
                   r.details IS NOT NULL AND w.quality IN ('GOOD','INCOMPLETE','PARTIAL') AS saved
            FROM selected s
            LEFT JOIN LATERAL (
                SELECT job_id,starts_at,ends_at FROM calculation_job
                WHERE calculation_id=s.calculation_id AND version=s.version AND ends_at<=$4
                ORDER BY ends_at DESC,starts_at DESC LIMIT 1
            ) j ON true
            LEFT JOIN h2g_metric_windows w USING(calculation_id,version,starts_at,ends_at)
            LEFT JOIN balance_result r USING(calculation_id,version,starts_at,ends_at)
            ORDER BY primary_metric DESC NULLS LAST,s.name,s.calculation_id
        """, asset, tag, metric, at, balance)
        key = "balances" if balance else "metrics"
        result[key] = [dict(row) for row in rows[:12]]
        result["more_" + key] = len(rows) > 12
    return result