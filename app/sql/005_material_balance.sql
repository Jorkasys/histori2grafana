CREATE TABLE asset (
    asset_id serial PRIMARY KEY,
    parent_id integer REFERENCES asset,
    name text NOT NULL,
    kind text NOT NULL,
    description text NOT NULL,
    UNIQUE NULLS NOT DISTINCT (parent_id, name)
);

CREATE TABLE asset_tag (
    asset_id integer NOT NULL REFERENCES asset,
    tag_id integer NOT NULL REFERENCES tag,
    PRIMARY KEY (asset_id, tag_id)
);

CREATE TABLE material (
    material_id serial PRIMARY KEY,
    code text NOT NULL UNIQUE,
    name text NOT NULL
);

CREATE TABLE material_property (
    material_id integer NOT NULL REFERENCES material,
    effective date NOT NULL,
    unit text NOT NULL CHECK (unit IN ('kg', 't')),
    density double precision,
    density_tag_id integer REFERENCES tag,
    PRIMARY KEY (material_id, effective),
    CHECK (density IS NULL OR density_tag_id IS NULL)
);

CREATE TABLE balance_version (
    calculation_id integer NOT NULL,
    version integer NOT NULL,
    asset_id integer NOT NULL REFERENCES asset,
    material_id integer NOT NULL,
    material_effective date NOT NULL,
    setup jsonb NOT NULL,
    PRIMARY KEY (calculation_id, version),
    FOREIGN KEY (calculation_id, version) REFERENCES calculation_version,
    FOREIGN KEY (material_id, material_effective) REFERENCES material_property
);

CREATE TABLE balance_component (
    calculation_id integer NOT NULL,
    version integer NOT NULL,
    ordinal integer NOT NULL,
    tag_id integer NOT NULL REFERENCES tag,
    setup jsonb NOT NULL,
    PRIMARY KEY (calculation_id, version, ordinal),
    FOREIGN KEY (calculation_id, version) REFERENCES balance_version
);

CREATE TABLE balance_result (
    calculation_id integer NOT NULL,
    version integer NOT NULL,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL,
    details jsonb NOT NULL,
    PRIMARY KEY (calculation_id, version, starts_at, ends_at),
    FOREIGN KEY (calculation_id, version) REFERENCES balance_version
);

CREATE VIEW h2g_balance_results AS
SELECT v.calculation_id, v.name, v.version, v.starts_at, v.ends_at, v.unit, v.quality,
       v.coverage, v.available_until, v.calculated_at, v.value AS residual,
       (r.details->>'inlet')::double precision AS inlet,
       (r.details->>'outlet')::double precision AS outlet,
       (r.details->>'stock_change')::double precision AS stock_change,
       (r.details->>'relative')::double precision AS relative,
       (r.details->>'uncertainty')::double precision AS uncertainty,
       (r.details->>'partial_scope')::boolean AS partial_scope
FROM h2g_calculated_values v JOIN balance_result r USING(calculation_id, version, starts_at, ends_at);
