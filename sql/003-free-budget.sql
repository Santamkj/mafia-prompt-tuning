BEGIN;

CREATE TABLE mafia_queue.free_model (
    supplier text NOT NULL CHECK (supplier ~ '^[a-z][a-z0-9_-]{0,31}$'),
    model text NOT NULL CHECK (char_length(model) BETWEEN 1 AND 128),
    rpm integer NOT NULL CHECK (rpm > 0),
    tpm integer NOT NULL CHECK (tpm > 0),
    rpd integer NOT NULL CHECK (rpd > 0),
    tpd integer NOT NULL CHECK (tpd > 0),
    reset_zone text NOT NULL,
    verified_until timestamptz NOT NULL,
    hard_stop_verified boolean NOT NULL DEFAULT false,
    exclusive_project boolean NOT NULL DEFAULT false,
    paused_until timestamptz,
    needs_review boolean NOT NULL DEFAULT false,
    PRIMARY KEY (supplier, model)
);

CREATE TABLE mafia_queue.free_runner_policy (
    singleton boolean PRIMARY KEY CHECK (singleton),
    verified_at timestamptz NOT NULL,
    verified_until timestamptz NOT NULL CHECK (verified_until > verified_at),
    free_seconds_remaining integer NOT NULL CHECK (free_seconds_remaining >= 0),
    hard_stop_verified boolean NOT NULL DEFAULT false
);

CREATE TABLE mafia_queue.budget_reservation (
    id uuid PRIMARY KEY,
    round_id uuid NOT NULL,
    resource text NOT NULL CHECK (resource IN ('model', 'runner')),
    stage text NOT NULL CHECK (stage IN ('benchmark', 'candidate', 'replay', 'judge', 'runner')),
    supplier text,
    model text,
    supplier_day date,
    reserved_units integer NOT NULL CHECK (reserved_units > 0),
    charged_units integer NOT NULL CHECK (charged_units >= 0),
    charged_calls integer NOT NULL DEFAULT 1 CHECK (charged_calls IN (0, 1)),
    requested_at timestamptz NOT NULL,
    open_until timestamptz,
    state text NOT NULL CHECK (state IN ('open', 'used', 'unknown', 'cancelled', 'rate_limited', 'payment_required')),
    FOREIGN KEY (supplier, model) REFERENCES mafia_queue.free_model (supplier, model),
    CHECK (
        (resource = 'runner' AND stage = 'runner' AND supplier IS NULL AND model IS NULL
            AND supplier_day IS NULL AND open_until IS NULL AND state = 'used')
        OR
        (resource = 'model' AND stage <> 'runner' AND supplier IS NOT NULL AND model IS NOT NULL
            AND supplier_day IS NOT NULL AND open_until IS NOT NULL)
    )
);

CREATE INDEX budget_reservation_by_time ON mafia_queue.budget_reservation(resource, requested_at);
CREATE INDEX budget_reservation_by_supplier ON mafia_queue.budget_reservation(supplier, model, supplier_day)
    WHERE resource = 'model';
CREATE UNIQUE INDEX one_candidate_per_round ON mafia_queue.budget_reservation(round_id)
    WHERE stage = 'candidate' AND charged_calls = 1;

CREATE FUNCTION mafia_queue.reserve_model_budget_at(
    p_id uuid, p_round uuid, p_stage text, p_supplier text, p_model text, p_input integer, p_output integer,
    at_time timestamptz
)
RETURNS text
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    model_rule mafia_queue.free_model%ROWTYPE;
    minute_start timestamptz;
    day_start timestamptz;
    month_start timestamptz;
    provider_day date;
    units integer;
    used record;
BEGIN
    PERFORM pg_advisory_xact_lock(23590, 2);
    minute_start := at_time - interval '60 seconds';
    day_start := date_trunc('day', at_time AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
    month_start := date_trunc('month', at_time AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
    IF p_id IS NULL OR p_round IS NULL OR p_stage IS NULL
        OR p_stage NOT IN ('benchmark', 'candidate', 'replay', 'judge')
        OR p_input IS NULL OR p_input NOT BETWEEN 1 AND 2500
        OR p_output IS NULL OR p_output NOT BETWEEN 1 AND 500 THEN
        RETURN 'request_limit';
    END IF;
    IF EXISTS (SELECT 1 FROM mafia_queue.budget_reservation WHERE id = p_id) THEN
        RETURN 'duplicate';
    END IF;

    SELECT * INTO model_rule FROM mafia_queue.free_model WHERE supplier = p_supplier AND model = p_model;
    IF NOT FOUND OR NOT model_rule.hard_stop_verified OR NOT model_rule.exclusive_project
        OR model_rule.needs_review OR model_rule.verified_until <= at_time
        OR NOT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = model_rule.reset_zone) THEN
        RETURN 'free_unverified';
    END IF;
    IF model_rule.paused_until > at_time THEN RETURN 'supplier_paused'; END IF;
    IF EXISTS (SELECT 1 FROM mafia_queue.budget_reservation
        WHERE resource = 'model' AND state = 'open' AND open_until > at_time) THEN
        RETURN 'concurrency_limit';
    END IF;

    units := p_input + p_output;
    provider_day := (at_time AT TIME ZONE model_rule.reset_zone)::date;
    SELECT
        coalesce(sum(charged_calls) FILTER (WHERE requested_at > minute_start), 0) AS rpm,
        coalesce(sum(charged_units) FILTER (WHERE requested_at > minute_start), 0) AS tpm,
        coalesce(sum(charged_calls) FILTER (WHERE requested_at >= day_start), 0) AS rpd,
        coalesce(sum(charged_units) FILTER (WHERE requested_at >= day_start), 0) AS tpd,
        coalesce(sum(charged_calls) FILTER (WHERE requested_at >= month_start), 0) AS rmonth,
        coalesce(sum(charged_units) FILTER (WHERE requested_at >= month_start), 0) AS tmonth,
        coalesce(sum(charged_calls) FILTER (WHERE stage = 'candidate' AND requested_at >= day_start), 0) AS candidates_day,
        coalesce(sum(charged_calls) FILTER (WHERE stage = 'candidate' AND requested_at >= month_start), 0) AS candidates_month
    INTO used
    FROM mafia_queue.budget_reservation
    WHERE resource = 'model' AND requested_at >= least(minute_start, month_start);
    IF used.rpm + 1 > 2 OR used.tpm + units > 6000 THEN RETURN 'minute_limit'; END IF;
    IF used.rpd + 1 > 12 OR used.tpd + units > 36000 THEN RETURN 'daily_limit'; END IF;
    IF used.rmonth + 1 > 240 OR used.tmonth + units > 720000 THEN RETURN 'monthly_limit'; END IF;
    IF p_stage = 'candidate' AND (used.candidates_day >= 1 OR used.candidates_month >= 20
        OR EXISTS (SELECT 1 FROM mafia_queue.budget_reservation WHERE round_id = p_round
                    AND stage = 'candidate' AND charged_calls = 1)) THEN
        RETURN 'candidate_limit';
    END IF;

    SELECT
        coalesce(sum(charged_calls) FILTER (WHERE requested_at > minute_start), 0) AS rpm,
        coalesce(sum(charged_units) FILTER (WHERE requested_at > minute_start), 0) AS tpm,
        coalesce(sum(charged_calls) FILTER (WHERE supplier_day = provider_day), 0) AS rpd,
        coalesce(sum(charged_units) FILTER (WHERE supplier_day = provider_day), 0) AS tpd
    INTO used
    FROM mafia_queue.budget_reservation
    WHERE resource = 'model' AND supplier = p_supplier AND model = p_model
        AND (supplier_day = provider_day OR requested_at > minute_start);
    IF used.rpm + 1 > model_rule.rpm::bigint * 4 / 5 OR used.tpm + units > model_rule.tpm::bigint * 4 / 5 THEN
        RETURN 'supplier_minute_limit';
    END IF;
    IF used.rpd + 1 > model_rule.rpd::bigint * 4 / 5 OR used.tpd + units > model_rule.tpd::bigint * 4 / 5 THEN
        RETURN 'supplier_day_limit';
    END IF;

    INSERT INTO mafia_queue.budget_reservation (
        id, round_id, resource, stage, supplier, model, supplier_day, reserved_units,
        charged_units, requested_at, open_until, state
    ) VALUES (
        p_id, p_round, 'model', p_stage, p_supplier, p_model, provider_day, units,
        units, at_time, at_time + interval '3 minutes', 'open'
    );
    RETURN 'reserved';
END;
$$;

CREATE FUNCTION mafia_queue.reserve_model_budget(
    p_id uuid, p_round uuid, p_stage text, p_supplier text, p_model text, p_input integer, p_output integer
)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(23590, 2);
    RETURN mafia_queue.reserve_model_budget_at(
        p_id, p_round, p_stage, p_supplier, p_model, p_input, p_output, clock_timestamp()
    );
END;
$$;

CREATE FUNCTION mafia_queue.settle_model_budget(
    p_id uuid, p_outcome text, p_measured_units integer DEFAULT NULL, p_retry_after integer DEFAULT NULL
)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    reservation mafia_queue.budget_reservation%ROWTYPE;
    delay_seconds integer;
BEGIN
    PERFORM pg_advisory_xact_lock(23590, 2);
    IF p_outcome IS NULL OR p_outcome NOT IN ('used', 'unknown', 'cancelled', 'rate_limited', 'payment_required')
        OR p_measured_units < 0 OR (p_outcome <> 'used' AND p_measured_units IS NOT NULL)
        OR (p_outcome <> 'rate_limited' AND p_retry_after IS NOT NULL) THEN
        RETURN false;
    END IF;
    SELECT * INTO reservation FROM mafia_queue.budget_reservation
        WHERE id = p_id AND resource = 'model' AND state = 'open';
    IF NOT FOUND THEN RETURN false; END IF;

    UPDATE mafia_queue.budget_reservation
    SET state = p_outcome,
        charged_units = CASE WHEN p_outcome = 'cancelled' THEN 0
            ELSE coalesce(p_measured_units, reservation.reserved_units) END,
        charged_calls = CASE WHEN p_outcome = 'cancelled' THEN 0 ELSE 1 END
    WHERE id = p_id;

    IF p_outcome = 'payment_required' OR p_measured_units > reservation.reserved_units THEN
        UPDATE mafia_queue.free_model SET needs_review = true
            WHERE supplier = reservation.supplier AND model = reservation.model;
    ELSIF p_outcome = 'rate_limited' THEN
        delay_seconds := greatest(60, least(coalesce(p_retry_after, 900), 86400));
        UPDATE mafia_queue.free_model SET paused_until =
            greatest(paused_until, clock_timestamp() + make_interval(secs => delay_seconds))
            WHERE supplier = reservation.supplier AND model = reservation.model;
    END IF;
    RETURN true;
END;
$$;

CREATE FUNCTION mafia_queue.reserve_runner_budget_at(
    p_id uuid, p_round uuid, p_seconds integer, at_time timestamptz
)
RETURNS text
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    day_start timestamptz;
    month_start timestamptz;
    runner_policy mafia_queue.free_runner_policy%ROWTYPE;
    used record;
BEGIN
    PERFORM pg_advisory_xact_lock(23590, 2);
    day_start := date_trunc('day', at_time AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
    month_start := date_trunc('month', at_time AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
    IF p_id IS NULL OR p_round IS NULL OR p_seconds IS NULL
        OR p_seconds NOT BETWEEN 60 AND 720 OR p_seconds % 60 <> 0 THEN
        RETURN 'request_limit';
    END IF;
    IF EXISTS (SELECT 1 FROM mafia_queue.budget_reservation WHERE id = p_id) THEN RETURN 'duplicate'; END IF;
    SELECT * INTO runner_policy FROM mafia_queue.free_runner_policy WHERE singleton;
    IF NOT FOUND OR NOT runner_policy.hard_stop_verified OR runner_policy.verified_at > at_time
        OR runner_policy.verified_until <= at_time THEN
        RETURN 'free_unverified';
    END IF;

    SELECT coalesce(sum(charged_units) FILTER (WHERE requested_at >= day_start), 0) AS daily,
        coalesce(sum(charged_units) FILTER (WHERE requested_at >= month_start), 0) AS monthly,
        coalesce(sum(charged_units) FILTER (WHERE requested_at >= runner_policy.verified_at), 0) AS since_verified
    INTO used
    FROM mafia_queue.budget_reservation
    WHERE resource = 'runner' AND requested_at >= least(month_start, runner_policy.verified_at);
    IF used.daily + p_seconds > 720 THEN RETURN 'daily_limit'; END IF;
    IF used.monthly + p_seconds > 21600 THEN RETURN 'monthly_limit'; END IF;
    IF used.since_verified + p_seconds > runner_policy.free_seconds_remaining THEN RETURN 'free_remaining_limit'; END IF;
    INSERT INTO mafia_queue.budget_reservation (
        id, round_id, resource, stage, reserved_units, charged_units, requested_at, state
    ) VALUES (p_id, p_round, 'runner', 'runner', p_seconds, p_seconds, at_time, 'used');
    RETURN 'reserved';
END;
$$;

CREATE FUNCTION mafia_queue.reserve_runner_budget(p_id uuid, p_round uuid, p_seconds integer)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(23590, 2);
    RETURN mafia_queue.reserve_runner_budget_at(p_id, p_round, p_seconds, clock_timestamp());
END;
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA mafia_queue FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA mafia_queue FROM PUBLIC;

COMMIT;
