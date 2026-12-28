-- Только текущие версии и результаты, прошедшие проверку актуальности.
CREATE VIEW h2g_balance_catalog AS
SELECT c.calculation_id, c.version, c.name, a.name AS asset, m.name AS material,
       p.unit, k.calendar_id, k.zone, k.day_start, k.archived,
       (b.setup->>'partial_scope')::boolean AS partial_scope
FROM calculation c JOIN balance_version b USING(calculation_id,version)
JOIN asset a USING(asset_id) JOIN material m USING(material_id)
JOIN material_property p ON p.material_id=m.material_id AND p.effective=b.material_effective
JOIN calendar k ON k.calendar_id=(b.setup->>'calendar_id')::int
WHERE c.enabled;

CREATE VIEW h2g_balance_signals AS
SELECT c.calculation_id, c.version, t.tag_id, t.name, t.unit,
       coalesce(b.setup->>'role','auxiliary') AS role, b.setup->>'method' AS method, t.source_id
FROM h2g_balance_catalog c JOIN calculation_tag i USING(calculation_id,version)
JOIN tag t USING(tag_id)
LEFT JOIN balance_component b USING(calculation_id,version,tag_id);

CREATE VIEW h2g_balance_windows AS
SELECT j.job_id, j.calculation_id, j.version, j.starts_at, j.ends_at,
       CASE WHEN j.state='done' AND x.quality IS NULL THEN 'stale' ELSE j.state END AS state,
       x.quality, x.coverage, x.available_until, x.calculated_at, x.residual, x.inlet, x.outlet,
       x.stock_change, x.relative, x.uncertainty
FROM calculation_job j JOIN h2g_balance_catalog c USING(calculation_id,version)
LEFT JOIN h2g_balance_results x USING(calculation_id,version,starts_at,ends_at);

CREATE VIEW h2g_balance_detail AS
SELECT j.job_id, j.calculation_id, j.version, j.starts_at, j.ends_at,
       b.details->'trace' AS trace, b.details->'components' AS components,
       b.details->'anomalies' AS anomalies, b.details->'warnings' AS warnings
FROM h2g_calculated_values v JOIN balance_result b USING(calculation_id,version,starts_at,ends_at)
JOIN calculation_job j USING(calculation_id,version,starts_at,ends_at);

CREATE VIEW h2g_metric_windows AS
SELECT j.calculation_id, j.version, j.starts_at, j.ends_at, x.coverage,
       coalesce(x.quality, CASE WHEN j.state='done' THEN 'STALE' ELSE upper(j.state) END) AS quality,
       CASE WHEN x.quality='GOOD' THEN x.value END AS value
FROM calculation_job j JOIN calculation c USING(calculation_id,version)
LEFT JOIN h2g_calculated_values x USING(calculation_id,version,starts_at,ends_at)
WHERE c.enabled;

CREATE VIEW h2g_job_health AS
SELECT j.calculation_id, c.name, j.state, count(*) AS jobs, min(j.ends_at) AS oldest_end
FROM calculation_job j JOIN calculation c USING(calculation_id,version)
WHERE c.enabled AND j.state IN ('queued','running','waiting','error')
GROUP BY j.calculation_id,c.name,j.state;

CREATE VIEW h2g_calendar_days AS
SELECT calendar_id, (d + day_start) AT TIME ZONE zone AS starts_at,
       (d + 1 + day_start) AT TIME ZONE zone AS ends_at
FROM calendar CROSS JOIN LATERAL (
    SELECT (now() AT TIME ZONE zone - (day_start - time '00:00'))::date AS d
) today WHERE NOT archived AND EXISTS (
    SELECT FROM calendar_version v WHERE v.calendar_id=calendar.calendar_id AND v.effective<=d);

CREATE TABLE dashboard_status (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    sampled_at timestamptz NOT NULL,
    free_bytes bigint NOT NULL,
    sources jsonb NOT NULL
);
