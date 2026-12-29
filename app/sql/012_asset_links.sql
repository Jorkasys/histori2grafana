-- Логические связи существуют независимо от версий графических схем.
CREATE TABLE asset_link (
    link_id serial PRIMARY KEY,
    version integer NOT NULL CHECK (version > 0)
);

CREATE TABLE asset_link_version (
    link_id integer NOT NULL REFERENCES asset_link,
    version integer NOT NULL CHECK (version > 0),
    archived boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    start_id integer NOT NULL REFERENCES asset,
    end_id integer NOT NULL REFERENCES asset CHECK (end_id <> start_id),
    material_id integer NOT NULL,
    material_effective date NOT NULL,
    tag_id integer NOT NULL REFERENCES tag,
    availability_tag integer REFERENCES tag,
    activity_tag integer REFERENCES tag,
    settings jsonb NOT NULL,
    PRIMARY KEY (link_id,version),
    FOREIGN KEY (material_id,material_effective) REFERENCES material_property
);
CREATE INDEX asset_link_start ON asset_link_version(start_id);
CREATE INDEX asset_link_end ON asset_link_version(end_id);
CREATE INDEX asset_link_signal ON asset_link_version(tag_id);

CREATE VIEW asset_link_current AS
SELECT v.* FROM asset_link l JOIN asset_link_version v USING(link_id,version)
WHERE NOT v.archived;
