CREATE TABLE calculation (
    calculation_id serial PRIMARY KEY,
    name text NOT NULL UNIQUE,
    enabled boolean NOT NULL DEFAULT true,
    version integer NOT NULL,
    planned_until timestamptz NOT NULL
);

CREATE TABLE calculation_version (
    calculation_id integer NOT NULL REFERENCES calculation,
    version integer NOT NULL,
    code text NOT NULL,
    options jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (calculation_id, version)
);

CREATE TABLE calculation_dependency (
    calculation_id integer NOT NULL,
    version integer NOT NULL,
    dependency_id integer NOT NULL REFERENCES calculation,
    PRIMARY KEY (calculation_id, version, dependency_id),
    FOREIGN KEY (calculation_id, version) REFERENCES calculation_version
);

CREATE TABLE calculation_tag (
    calculation_id integer NOT NULL,
    version integer NOT NULL,
    tag_id integer NOT NULL REFERENCES tag,
    PRIMARY KEY (calculation_id, version, tag_id),
    FOREIGN KEY (calculation_id, version) REFERENCES calculation_version
);

CREATE VIEW calculation_inputs AS
WITH RECURSIVE tree(root, child) AS (
    SELECT calculation_id, calculation_id FROM calculation
    UNION
    SELECT tree.root, d.dependency_id FROM tree
    JOIN calculation c ON c.calculation_id = tree.child
    JOIN calculation_dependency d USING (calculation_id, version)
)
SELECT DISTINCT tree.root AS calculation_id, t.tag_id
FROM tree JOIN calculation c ON c.calculation_id = tree.child
JOIN calculation_tag t USING (calculation_id, version);

CREATE TABLE calculation_job (
    job_id bigserial PRIMARY KEY,
    calculation_id integer NOT NULL,
    version integer NOT NULL,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL CHECK (starts_at < ends_at),
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'running', 'waiting', 'done', 'error', 'cancelled')),
    generation bigint NOT NULL DEFAULT 0,
    ready_at timestamptz NOT NULL DEFAULT now(),
    priority integer NOT NULL DEFAULT 0,
    detail text,
    UNIQUE (calculation_id, version, starts_at, ends_at),
    FOREIGN KEY (calculation_id, version) REFERENCES calculation_version
);
CREATE INDEX calculation_job_ready ON calculation_job (priority DESC, ready_at, job_id)
WHERE state IN ('queued', 'waiting');
CREATE INDEX calculation_job_window ON calculation_job (calculation_id, version, ends_at, starts_at);

CREATE TABLE calculation_run (
    run_id bigserial PRIMARY KEY,
    job_id bigint NOT NULL REFERENCES calculation_job,
    state text NOT NULL,
    detail text,
    elapsed_ms integer NOT NULL,
    finished_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE calculated_value (
    calculation_id integer NOT NULL,
    version integer NOT NULL,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL,
    value double precision,
    quality text NOT NULL,
    coverage double precision NOT NULL CHECK (coverage BETWEEN 0 AND 1),
    available_until timestamptz,
    calculated_at timestamptz NOT NULL DEFAULT now(),
    warnings text[] NOT NULL,
    PRIMARY KEY (calculation_id, version, starts_at, ends_at),
    FOREIGN KEY (calculation_id, version) REFERENCES calculation_version
);

CREATE TABLE changed_interval (
    tag_id integer PRIMARY KEY REFERENCES tag,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL
);

CREATE VIEW h2g_calculated_values AS
SELECT c.calculation_id, c.name, v.version, v.starts_at, v.ends_at,
       v.value, cv.options->>'unit' AS unit, v.quality, v.coverage,
       v.available_until, v.calculated_at
FROM calculated_value v
JOIN calculation_job j USING (calculation_id, version, starts_at, ends_at)
JOIN calculation c USING (calculation_id, version)
JOIN calculation_version cv USING (calculation_id, version)
WHERE c.enabled AND j.state = 'done' AND NOT EXISTS (
    SELECT FROM calculation_inputs i JOIN changed_interval w USING (tag_id)
    WHERE i.calculation_id = c.calculation_id
    AND w.starts_at <= v.ends_at AND w.ends_at >= v.starts_at
);
