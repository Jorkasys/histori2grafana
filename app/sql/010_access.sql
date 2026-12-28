CREATE TABLE user_account (
    user_id serial PRIMARY KEY,
    login text NOT NULL UNIQUE,
    role text NOT NULL CHECK (role IN ('admin','engineer','analyst','viewer')),
    password_hash text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    revision integer NOT NULL DEFAULT 1,
    last_login timestamptz
);

CREATE TABLE audit_log (
    id bigserial PRIMARY KEY,
    happened_at timestamptz NOT NULL DEFAULT now(),
    actor text NOT NULL,
    action text NOT NULL,
    target text NOT NULL,
    status integer NOT NULL
);
REVOKE ALL ON user_account, audit_log FROM PUBLIC;
