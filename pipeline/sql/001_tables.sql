-- Serving tables of the pipeline (plan 0002 §6). Idempotent: applied on every `up` by db-init.
-- metric / alert: same keys and columns as Odoo's vela.analytics.metric / .alert
-- (tracking-contract.md "Metrics and alerts"), source always 'pipeline'.

CREATE SEQUENCE IF NOT EXISTS change_seq;

CREATE TABLE IF NOT EXISTS metric (
    metric_key   text             NOT NULL,
    window_start timestamptz      NOT NULL,
    window_end   timestamptz      NOT NULL,
    segment      text             NOT NULL DEFAULT 'all',
    dataset      text             NOT NULL CHECK (dataset IN ('real', 'demo')),
    source       text             NOT NULL DEFAULT 'pipeline',
    numerator    double precision NOT NULL,
    denominator  double precision NOT NULL DEFAULT 0,
    value        double precision NOT NULL,
    computed_at  timestamptz      NOT NULL DEFAULT now(),
    change_seq   bigint           NOT NULL DEFAULT 0,  -- set by the trigger (002)
    PRIMARY KEY (metric_key, window_start, segment, dataset)
);
CREATE INDEX IF NOT EXISTS metric_change_seq ON metric (change_seq);
CREATE INDEX IF NOT EXISTS metric_window ON metric (dataset, window_start);

CREATE TABLE IF NOT EXISTS alert (
    alert_type     text             NOT NULL,
    segment        text             NOT NULL DEFAULT 'all',
    window_start   timestamptz      NOT NULL,
    window_end     timestamptz      NOT NULL,
    dataset        text             NOT NULL CHECK (dataset IN ('real', 'demo')),
    source         text             NOT NULL DEFAULT 'pipeline',
    severity       text             NOT NULL,
    measured       double precision NOT NULL,
    baseline       double precision NOT NULL,
    threshold      double precision NOT NULL,
    sample_size    integer          NOT NULL,
    detection_rule text             NOT NULL,
    evidence       jsonb            NOT NULL,
    computed_at    timestamptz      NOT NULL DEFAULT now(),
    change_seq     bigint           NOT NULL DEFAULT 0,
    PRIMARY KEY (alert_type, segment, window_start, dataset)
);
CREATE INDEX IF NOT EXISTS alert_change_seq ON alert (change_seq);

-- latest progress of each streaming query: heartbeat (Odoo freshness) and Kafka offsets (lag)
CREATE TABLE IF NOT EXISTS stream_health (
    query      text        PRIMARY KEY,
    kind       text        NOT NULL,  -- progress | idle | started | terminated
    at         timestamptz NOT NULL,
    batch      bigint,
    input_rows bigint,
    rows_per_s double precision,
    offsets    jsonb,                 -- {"<partition>": <next offset>} after the last batch
    error      text
);

-- rows written per ingest query and hour (clean, quarantine): throughput, quarantine counts
CREATE TABLE IF NOT EXISTS ingest_hourly (
    hour  timestamptz NOT NULL,
    query text        NOT NULL,
    rows  bigint      NOT NULL,
    PRIMARY KEY (hour, query)
);

-- event days that received events: the daily job (phase D) recomputes them
CREATE TABLE IF NOT EXISTS dirty_date (
    date       date        PRIMARY KEY,
    touched_at timestamptz NOT NULL DEFAULT now()
);
