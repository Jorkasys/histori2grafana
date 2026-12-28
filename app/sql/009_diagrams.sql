CREATE TABLE diagram (
    diagram_id serial PRIMARY KEY,
    version integer NOT NULL CHECK (version > 0)
);

CREATE TABLE diagram_version (
    diagram_id integer REFERENCES diagram,
    version integer NOT NULL,
    name text NOT NULL,
    definition jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (diagram_id, version)
);
