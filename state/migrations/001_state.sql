BEGIN;

CREATE ROLE opspilot_store LOGIN NOSUPERUSER PASSWORD 'state-store-local';
REVOKE CONNECT ON DATABASE opspilot_state FROM PUBLIC;
GRANT CONNECT ON DATABASE opspilot_state TO opspilot_store;

CREATE TABLE incidents (
    id uuid PRIMARY KEY,
    scenario_id text,
    status text NOT NULL CHECK (status IN ('received', 'investigating', 'awaiting_approval', 'executing', 'verifying', 'resolved', 'escalated')),
    opened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    closed_at timestamptz
);

CREATE TABLE steps (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    incident_id uuid NOT NULL REFERENCES incidents(id),
    payload jsonb NOT NULL
);
CREATE INDEX steps_incident_seq ON steps (incident_id, seq);

CREATE TABLE tool_calls (
    incident_id uuid NOT NULL REFERENCES incidents(id),
    idempotency_key text NOT NULL,
    tool text NOT NULL,
    arguments jsonb NOT NULL,
    decision text NOT NULL CHECK (decision IN ('auto', 'ask')),
    status text NOT NULL CHECK (status IN ('started', 'finished', 'reconciled', 'uncertain')),
    result jsonb,
    PRIMARY KEY (incident_id, idempotency_key)
);

CREATE TABLE approvals (
    id uuid PRIMARY KEY,
    incident_id uuid NOT NULL REFERENCES incidents(id),
    action_hash text NOT NULL,
    tool text NOT NULL,
    arguments jsonb NOT NULL,
    decision text NOT NULL CHECK (decision IN ('pending', 'approved', 'rejected')),
    expires_at timestamptz NOT NULL DEFAULT (clock_timestamp() + interval '10 minutes'),
    used_at timestamptz
);
CREATE INDEX approvals_incident ON approvals (incident_id);

CREATE TABLE eval_runs (
    batch_id text NOT NULL,
    scenario_id text NOT NULL,
    model text NOT NULL,
    repetition smallint NOT NULL,
    result jsonb NOT NULL,
    PRIMARY KEY (batch_id, scenario_id, model, repetition)
);

GRANT USAGE ON SCHEMA public TO opspilot_store;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO opspilot_store;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO opspilot_store;

COMMIT;
