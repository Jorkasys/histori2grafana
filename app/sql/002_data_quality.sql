-- Нижняя граница непрерывно прочитанного окна. Для старого архива она неизвестна.
ALTER TABLE tag_sync ADD COLUMN IF NOT EXISTS synced_from timestamptz;

CREATE TABLE tag_profile (
    tag_id integer PRIMARY KEY REFERENCES tag(tag_id) ON DELETE CASCADE,
    profile jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE VIEW h2g_source_health AS
SELECT t.source_id,
       count(*) FILTER (WHERE t.active) AS active_tags,
       count(*) FILTER (WHERE t.active AND s.synced_from IS NULL) AS unverified_tags,
       min(s.synced_until) FILTER (WHERE t.active) AS oldest_sync,
       max(s.synced_until) FILTER (WHERE t.active) AS newest_sync,
       sum(coalesce(s.row_count, 0)) AS rows_stored
FROM tag t
LEFT JOIN tag_sync s USING (tag_id)
GROUP BY t.source_id;
