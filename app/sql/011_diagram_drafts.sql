CREATE TABLE diagram_draft (
    draft_id serial PRIMARY KEY,
    user_id integer NOT NULL REFERENCES user_account,
    diagram_id integer,
    base_version integer,
    head_version integer,
    revision integer NOT NULL DEFAULT 1,
    updated_at timestamptz NOT NULL DEFAULT now(),
    definition jsonb NOT NULL,
    FOREIGN KEY (diagram_id,base_version) REFERENCES diagram_version,
    FOREIGN KEY (diagram_id,head_version) REFERENCES diagram_version,
    CHECK ((diagram_id IS NULL AND base_version IS NULL AND head_version IS NULL)
        OR (diagram_id IS NOT NULL AND base_version IS NOT NULL AND head_version IS NOT NULL
            AND head_version >= base_version))
);
CREATE INDEX diagram_draft_owner ON diagram_draft(user_id,updated_at DESC);
REVOKE ALL ON diagram_draft FROM PUBLIC;
