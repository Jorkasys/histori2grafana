CREATE TABLE calendar (
    calendar_id serial PRIMARY KEY,
    name text NOT NULL UNIQUE,
    zone text NOT NULL,
    day_start time NOT NULL,
    archived boolean NOT NULL DEFAULT false
);

CREATE TABLE calendar_version (
    calendar_id integer NOT NULL REFERENCES calendar,
    effective date NOT NULL,
    schedule jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (calendar_id, effective)
);

CREATE VIEW calendar_period AS
SELECT c.*, v.effective, v.schedule,
       lead(effective) OVER (PARTITION BY calendar_id ORDER BY effective) AS until_day
FROM calendar c JOIN calendar_version v USING (calendar_id);

-- Смещения в расписании заданы в минутах местных часов от начала суток.
-- Обе границы переводятся независимо, в том числе в дни смены смещения UTC.
CREATE FUNCTION h2g_expand(p calendar_period, first_day date, last_day date)
RETURNS TABLE (work_date date, shift_name text, starts_at timestamptz,
               ends_at timestamptz, breaks jsonb)
LANGUAGE sql STABLE AS $$
    WITH days AS (
        SELECT first_day + i AS d
        FROM generate_series(greatest(0, p.effective - first_day),
            least(last_day - first_day, p.until_day - first_day - 1, 405)) i
    ), shifts AS (
        SELECT d, s, d + p.day_start AS base
        FROM days CROSS JOIN LATERAL jsonb_array_elements(coalesce(
            p.schedule->'exceptions'->to_char(d, 'YYYY-MM-DD'),
            p.schedule->'cycle'->((d - p.effective) % jsonb_array_length(p.schedule->'cycle'))
        )) s
    )
    SELECT d, s->>'name',
           (base + (s->>'start')::int * interval '1 minute') AT TIME ZONE p.zone,
           (base + (s->>'end')::int * interval '1 minute') AT TIME ZONE p.zone,
           s->'breaks'
    FROM shifts
$$;

CREATE VIEW h2g_shifts AS
SELECT p.calendar_id, p.name AS calendar_name, p.zone, p.effective, h.*,
       now() >= starts_at AND now() < ends_at AS is_current
FROM calendar_period p
CROSS JOIN LATERAL h2g_expand(p, current_date - 366, current_date + 32) h
WHERE NOT p.archived AND starts_at < ends_at;

CREATE TABLE script_revision (
    script_id integer NOT NULL REFERENCES script ON DELETE CASCADE,
    revision integer NOT NULL,
    name text NOT NULL,
    code text NOT NULL,
    saved_at timestamptz NOT NULL,
    PRIMARY KEY (script_id, revision)
);
INSERT INTO script_revision
SELECT script_id, 1, name, code, updated_at FROM script;
