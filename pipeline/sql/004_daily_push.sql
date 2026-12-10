-- Phase D (plan 0002 §6, §8, §4.1): daily aggregates, batch runs, the Odoo pusher's cursor.

-- distinct sessions per funnel step and UTC day (spec 02 §5: real session conversion).
-- Overwritten per date by the daily job (idempotent, P16).
CREATE TABLE IF NOT EXISTS daily_funnel (
    date              date             NOT NULL,
    dataset           text             NOT NULL CHECK (dataset IN ('real', 'demo')),
    events            bigint           NOT NULL,  -- after event_id dedup
    sessions          bigint           NOT NULL,  -- any event
    page_view         bigint           NOT NULL,
    product_view      bigint           NOT NULL,
    add_to_cart       bigint           NOT NULL,
    checkout_started  bigint           NOT NULL,
    order_confirmed   bigint           NOT NULL,
    conversion        double precision NOT NULL,  -- order_confirmed / sessions
    cart_to_order     double precision NOT NULL,  -- order_confirmed / add_to_cart sessions
    computed_at       timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (date, dataset)
);

-- per metric and segment: the day's 288 five-minute slots (missing slot = 0 for counts;
-- ratios over the slots that had a denominator). Baseline material for the agent and Grafana.
CREATE TABLE IF NOT EXISTS daily_baseline (
    date        date             NOT NULL,
    metric_key  text             NOT NULL,
    segment     text             NOT NULL,
    dataset     text             NOT NULL CHECK (dataset IN ('real', 'demo')),
    slots       integer          NOT NULL,  -- slots in the mean (288, or slots with traffic)
    total       double precision NOT NULL,  -- sum of numerators over the day
    mean        double precision NOT NULL,
    stddev      double precision NOT NULL,
    max         double precision NOT NULL,
    computed_at timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (date, metric_key, segment, dataset)
);

-- one row per date: the last run of the daily job for it (scheduler and pipeline.sh batch)
CREATE TABLE IF NOT EXISTS batch_run (
    date        date        PRIMARY KEY,
    status      text        NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    rows        bigint,                 -- events read for that date, after dedup
    started_at  timestamptz NOT NULL,
    finished_at timestamptz,
    error       text
);

-- gateway → Odoo pusher: highest change_seq Odoo acknowledged, per table; status for /v1/health
CREATE TABLE IF NOT EXISTS push_cursor (
    tbl          text        PRIMARY KEY CHECK (tbl IN ('metric', 'alert')),
    change_seq   bigint      NOT NULL DEFAULT 0,
    last_success timestamptz
);
INSERT INTO push_cursor (tbl) VALUES ('metric'), ('alert') ON CONFLICT DO NOTHING;

CREATE OR REPLACE VIEW v_daily_funnel AS
    SELECT date, dataset, events, sessions, page_view, product_view, add_to_cart,
           checkout_started, order_confirmed, conversion, cart_to_order, computed_at
    FROM daily_funnel;

CREATE OR REPLACE VIEW v_daily_baseline AS
    SELECT date, metric_key, segment, dataset, slots, total, mean, stddev, max, computed_at
    FROM daily_baseline;

CREATE OR REPLACE VIEW v_batch_run AS
    SELECT date, b.status, b.rows, b.started_at, b.finished_at, b.error,
           d.touched_at,
           -- events arrived for that date after its last good run: the scheduler reruns it
           d.touched_at IS NOT NULL AND (b.status IS DISTINCT FROM 'ok'
                                         OR d.touched_at > b.started_at) AS dirty
    FROM batch_run b FULL JOIN dirty_date d USING (date);

CREATE OR REPLACE VIEW v_push_cursor AS
    SELECT tbl, change_seq, last_success FROM push_cursor;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'gateway_pusher') THEN
        CREATE ROLE gateway_pusher LOGIN;
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO gateway_pusher;

-- Spark (daily job, scheduler): overwrite per date, retention deletes (P15)
GRANT SELECT, INSERT, UPDATE, DELETE ON daily_funnel, daily_baseline, batch_run TO spark_writer;
GRANT DELETE ON metric, alert, ingest_hourly, dirty_date TO spark_writer;

GRANT SELECT ON v_daily_funnel, v_daily_baseline, v_batch_run, v_push_cursor TO api_reader;

-- pusher: reads what it sends through the views, moves only its own cursor
GRANT SELECT ON v_metric, v_alert, v_health, v_push_cursor TO gateway_pusher;
GRANT SELECT, UPDATE ON push_cursor TO gateway_pusher;

ALTER ROLE gateway_pusher PASSWORD :'pusher_password';
