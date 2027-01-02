BEGIN;

CREATE TABLE mafia_queue.retention_state (
    singleton boolean PRIMARY KEY CHECK (singleton),
    last_sweep_at timestamptz NOT NULL
);
REVOKE ALL ON TABLE mafia_queue.retention_state FROM PUBLIC;

-- The timer uses only this function. A busy pass leaves the timestamp intact.
CREATE FUNCTION mafia_queue.run_queue_retention() RETURNS text
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NOT pg_try_advisory_xact_lock(23590, 1) THEN RETURN 'busy'; END IF;
    PERFORM mafia_queue.prune_consent();
    INSERT INTO mafia_queue.retention_state (singleton, last_sweep_at)
        VALUES (true, clock_timestamp())
        ON CONFLICT (singleton) DO UPDATE SET last_sweep_at = EXCLUDED.last_sweep_at;
    RETURN 'swept';
END;
$$;

-- Missing maintenance stops new material. Retry/withdrawal of an existing
-- submission still works with the same consent and receipt.
CREATE OR REPLACE FUNCTION mafia_queue.accept_batch(
    p_consent uuid, p_game uuid, p_digest bytea, p_batch uuid, p_events jsonb
) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    receipt mafia_queue.consent%ROWTYPE;
    result text;
BEGIN
    PERFORM mafia_queue.prune_consent();
    SELECT * INTO receipt FROM mafia_queue.consent
        WHERE id = p_consent AND game_id = p_game AND receipt_digest = p_digest;
    IF NOT FOUND THEN RETURN 'unauthorized'; END IF;
    IF receipt.revoked_at IS NOT NULL THEN RETURN 'withdrawn'; END IF;
    IF receipt.accepted_at + interval '7 days' <= CURRENT_TIMESTAMP THEN RETURN 'expired'; END IF;

    IF NOT EXISTS (
        SELECT FROM mafia_queue.retention_state
        WHERE singleton AND last_sweep_at > clock_timestamp() - interval '2 hours'
    ) AND NOT EXISTS (
        SELECT FROM mafia_queue.batch WHERE id = p_batch AND consent_id = receipt.id
    ) THEN
        RETURN 'maintenance_required';
    END IF;

    result := mafia_queue.enqueue(p_batch, receipt.id, receipt.language, receipt.base_version, p_events);
    IF result = 'accepted' AND receipt.source = 'experiment' THEN
        UPDATE mafia_queue.batch SET prompt_source = 'experiment' WHERE id = p_batch;
    END IF;
    RETURN result;
END;
$$;

REVOKE ALL ON FUNCTION mafia_queue.run_queue_retention() FROM PUBLIC;
REVOKE ALL ON FUNCTION mafia_queue.accept_batch(uuid,uuid,bytea,uuid,jsonb) FROM PUBLIC;

COMMIT;
