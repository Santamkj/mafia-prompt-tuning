BEGIN;

ALTER TABLE mafia_queue.round ADD COLUMN base_fingerprint text
    CHECK (base_fingerprint ~ '^v1-[a-f0-9]{64}$');

CREATE FUNCTION mafia_queue.lease_for_benchmark(
    p_id uuid, p_language text, p_version text, p_fingerprint text, p_limit integer
) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
    ids uuid[];
BEGIN
    IF p_id IS NULL OR p_language IS NULL OR p_language NOT IN ('ko', 'en')
       OR p_version IS NULL OR p_version !~ '^[A-Za-z0-9._-]{1,64}$'
       OR p_fingerprint IS NULL OR p_fingerprint !~ '^v1-[a-f0-9]{64}$'
       OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 10 THEN
        RAISE EXCEPTION 'Invalid benchmark cohort';
    END IF;
    PERFORM mafia_queue.prune_consent();

    IF EXISTS (SELECT 1 FROM mafia_queue.round
        WHERE id = p_id AND language = p_language AND base_version = p_version
          AND base_fingerprint = p_fingerprint AND state = 'leased') THEN
        RETURN (SELECT count(*)::integer FROM mafia_queue.batch WHERE round_id = p_id AND state = 'pending');
    END IF;
    SELECT array_agg(id) INTO ids FROM (
        SELECT batch.id FROM mafia_queue.batch AS batch
        JOIN mafia_queue.consent AS consent ON consent.id = batch.consent_id
        WHERE batch.state = 'pending' AND batch.round_id IS NULL
          AND batch.language = p_language AND batch.base_version = p_version
          AND batch.prompt_source = 'default' AND consent.source = 'default'
          AND consent.base_fingerprint = p_fingerprint AND consent.revoked_at IS NULL
        ORDER BY batch.received_at, batch.id LIMIT p_limit
    ) AS pending;
    IF ids IS NULL THEN RETURN 0; END IF;

    INSERT INTO mafia_queue.round (id, language, base_version, base_fingerprint)
        VALUES (p_id, p_language, p_version, p_fingerprint) ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN RETURN 0; END IF;
    UPDATE mafia_queue.batch SET round_id = p_id WHERE id = ANY(ids);
    RETURN cardinality(ids);
END;
$$;

CREATE FUNCTION mafia_queue.read_benchmark_round(p_id uuid)
RETURNS TABLE (game_id uuid, batch_id uuid, events jsonb)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM mafia_queue.prune_consent();
    RETURN QUERY
    SELECT consent.game_id, batch.id, batch.payload
    FROM mafia_queue.round AS cohort
    JOIN mafia_queue.batch AS batch ON batch.round_id = cohort.id
    JOIN mafia_queue.consent AS consent ON consent.id = batch.consent_id
    WHERE cohort.id = p_id AND cohort.state = 'leased'
      AND batch.state = 'pending' AND batch.prompt_source = 'default'
      AND consent.source = 'default' AND consent.revoked_at IS NULL
      AND consent.base_fingerprint = cohort.base_fingerprint
    ORDER BY batch.received_at, batch.id;
END;
$$;

CREATE FUNCTION mafia_queue.release_benchmark_round(p_id uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM mafia_queue.prune_consent();
    UPDATE mafia_queue.round SET state = 'cancelled'
        WHERE id = p_id AND state = 'leased' AND base_fingerprint IS NOT NULL;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE mafia_queue.batch SET round_id = NULL WHERE round_id = p_id AND state = 'pending';
    RETURN true;
END;
$$;

REVOKE ALL ON FUNCTION mafia_queue.lease_for_benchmark(uuid, text, text, text, integer) FROM PUBLIC;
REVOKE ALL ON FUNCTION mafia_queue.read_benchmark_round(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION mafia_queue.release_benchmark_round(uuid) FROM PUBLIC;

COMMIT;
