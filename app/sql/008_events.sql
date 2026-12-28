-- События живут во времени архива. Границы смен применяются только при чтении.
CREATE TABLE event_rule (
    asset_id integer NOT NULL REFERENCES asset,
    version integer NOT NULL,
    definition jsonb NOT NULL,
    enabled boolean NOT NULL,
    padding integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (asset_id,version)
);
CREATE VIEW event_current AS
SELECT DISTINCT ON (asset_id) * FROM event_rule ORDER BY asset_id,version DESC;

CREATE TABLE event_input (
    asset_id integer NOT NULL,
    version integer NOT NULL,
    tag_id integer NOT NULL REFERENCES tag,
    PRIMARY KEY (asset_id,version,tag_id),
    FOREIGN KEY (asset_id,version) REFERENCES event_rule
);
CREATE INDEX event_input_tag ON event_input(tag_id);
CREATE VIEW h2g_event_signals AS
SELECT i.asset_id,i.tag_id FROM event_input i JOIN event_current c USING(asset_id,version) WHERE c.enabled;
CREATE TABLE event_dirty (
    tag_id integer PRIMARY KEY REFERENCES tag,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL
);
CREATE TABLE event_day (
    asset_id integer NOT NULL,
    version integer NOT NULL,
    day date NOT NULL,
    computed_until timestamptz,
    refreshed_at timestamptz,
    retry_at timestamptz NOT NULL DEFAULT now(),
    dirty boolean NOT NULL DEFAULT true,
    error text,
    conflict_s double precision NOT NULL DEFAULT 0,
    PRIMARY KEY (asset_id,version,day),
    FOREIGN KEY (asset_id,version) REFERENCES event_rule
);
CREATE INDEX event_due ON event_day(retry_at) WHERE dirty;

CREATE TABLE state_interval (
    event_id bigserial PRIMARY KEY,
    asset_id integer NOT NULL,
    version integer NOT NULL,
    day date NOT NULL,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL CHECK(ends_at>starts_at),
    name text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('run','wait','stop','unknown','other','alarm')),
    reason text NOT NULL,
    retired boolean NOT NULL DEFAULT false,
    FOREIGN KEY(asset_id,version,day) REFERENCES event_day
);
CREATE INDEX event_lookup ON state_interval(asset_id,version,day,starts_at);
CREATE TABLE event_comment (
    comment_id bigserial PRIMARY KEY,
    event_id bigint NOT NULL REFERENCES state_interval,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL,
    body text NOT NULL,
    confirmed boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX event_comments ON event_comment(event_id,comment_id DESC);

CREATE VIEW event_pending AS
SELECT d.asset_id,d.version,d.day FROM event_day d JOIN event_current c USING(asset_id,version)
WHERE d.dirty OR EXISTS (
    SELECT FROM event_input i JOIN event_dirty w USING(tag_id)
    WHERE i.asset_id=d.asset_id AND i.version=d.version
      AND w.starts_at<d.computed_until+CASE WHEN d.day=(d.computed_until AT TIME ZONE 'UTC')::date
          THEN interval '0 seconds' ELSE c.padding*interval '1 second' END
      AND w.ends_at>=(d.day::timestamp AT TIME ZONE 'UTC')-c.padding*interval '1 second'
);

CREATE VIEW h2g_events AS
SELECT e.event_id,e.asset_id,a.name AS asset,e.version,e.starts_at,e.ends_at,e.name,e.kind,e.reason,
       extract(epoch FROM e.ends_at-e.starts_at)::float8 AS seconds,
       e.ends_at=d.computed_until AND d.computed_until>=now()-interval '90 seconds'
         AND d.computed_until<(d.day+1)::timestamp AT TIME ZONE 'UTC' AS active,
       EXISTS (SELECT FROM event_comment n WHERE n.event_id=e.event_id AND n.confirmed
         AND n.starts_at=e.starts_at AND n.ends_at=e.ends_at) AS confirmed
FROM state_interval e JOIN event_day d USING(asset_id,version,day)
JOIN event_current c USING(asset_id,version) JOIN asset a USING(asset_id)
WHERE c.enabled AND NOT e.retired AND NOT EXISTS (
    SELECT FROM event_pending w WHERE w.asset_id=e.asset_id AND w.version=e.version AND w.day=e.day
);

CREATE VIEW h2g_event_status AS
SELECT a.asset_id,a.name AS asset,c.version,d.day,d.computed_until,d.refreshed_at,d.conflict_s,
       CASE WHEN d.error IS NOT NULL THEN 'Ошибка' WHEN d.day IS NULL OR w.day IS NOT NULL THEN 'Ожидание'
       ELSE 'Готово' END AS status
FROM event_current c JOIN asset a USING(asset_id)
LEFT JOIN event_day d USING(asset_id,version)
LEFT JOIN event_pending w USING(asset_id,version,day)
WHERE c.enabled;
