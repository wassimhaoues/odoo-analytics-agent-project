-- change_seq (plan 0002 §6): one sequence, set on every insert AND update of metric / alert.
-- The only paging cursor (snapshot API, pusher): it never ties and follows write order.
CREATE OR REPLACE FUNCTION set_change_seq() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.change_seq := nextval('change_seq');
    NEW.computed_at := now();
    RETURN NEW;
END $$;

CREATE OR REPLACE TRIGGER metric_change_seq BEFORE INSERT OR UPDATE ON metric
    FOR EACH ROW EXECUTE FUNCTION set_change_seq();
CREATE OR REPLACE TRIGGER alert_change_seq BEFORE INSERT OR UPDATE ON alert
    FOR EACH ROW EXECUTE FUNCTION set_change_seq();
