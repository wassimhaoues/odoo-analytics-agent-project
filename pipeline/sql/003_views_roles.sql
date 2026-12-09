-- Read side (plan 0002 §6): the API and Grafana read views only, as api_reader.
-- Passwords are set by db-init from pipeline/.env (psql variables), never stored here.

CREATE OR REPLACE VIEW v_metric AS
    SELECT metric_key, window_start, window_end, segment, dataset, source,
           numerator, denominator, value, computed_at, change_seq
    FROM metric;

CREATE OR REPLACE VIEW v_alert AS
    SELECT alert_type, segment, window_start, window_end, dataset, source, severity,
           measured, baseline, threshold, sample_size, detection_rule, evidence,
           computed_at, change_seq
    FROM alert;

CREATE OR REPLACE VIEW v_health AS
    SELECT query, kind, at, batch, input_rows, rows_per_s, offsets, error,
           now() - at AS age
    FROM stream_health;

CREATE OR REPLACE VIEW v_ingest_hourly AS
    SELECT hour, query, rows FROM ingest_hourly;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'spark_writer') THEN
        CREATE ROLE spark_writer LOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'api_reader') THEN
        CREATE ROLE api_reader LOGIN;
    END IF;
END $$;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO spark_writer, api_reader;
GRANT SELECT, INSERT, UPDATE ON metric, alert, stream_health, ingest_hourly, dirty_date
    TO spark_writer;
GRANT USAGE ON SEQUENCE change_seq TO spark_writer;
GRANT SELECT ON v_metric, v_alert, v_health, v_ingest_hourly TO api_reader;

ALTER ROLE spark_writer PASSWORD :'writer_password';
ALTER ROLE api_reader PASSWORD :'reader_password';
