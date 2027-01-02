BEGIN;

CREATE TABLE mafia_queue.consent (
    id uuid PRIMARY KEY,
    game_id uuid UNIQUE NOT NULL,
    receipt_digest bytea NOT NULL CHECK (octet_length(receipt_digest) = 32),
    language text NOT NULL CHECK (language IN ('ko', 'en')),
    base_version text NOT NULL CHECK (base_version ~ '^[A-Za-z0-9._-]{1,64}$'),
    base_fingerprint text NOT NULL CHECK (base_fingerprint ~ '^v1-[a-f0-9]{64}$'),
    effective_fingerprint text NOT NULL CHECK (effective_fingerprint ~ '^v1-[a-f0-9]{64}$'),
    source text NOT NULL CHECK (source IN ('default', 'experiment')),
    accepted_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    revoked_at timestamptz,
    CHECK ((source = 'default') = (base_fingerprint = effective_fingerprint))
);

ALTER TABLE mafia_queue.batch ADD COLUMN prompt_source text NOT NULL DEFAULT 'default'
    CHECK (prompt_source IN ('default', 'experiment'));

-- A benchmark round for the shipped default cannot lease user experiments.
CREATE OR REPLACE FUNCTION mafia_queue.lease(p_id uuid, p_language text, p_version text, p_limit integer)
RETURNS SETOF uuid
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    ids uuid[];
BEGIN
    PERFORM mafia_queue.clean();
    IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 10 THEN
        RAISE EXCEPTION 'Invalid lease batch limit';
    END IF;
    SELECT array_agg(id) INTO ids FROM (
        SELECT id FROM mafia_queue.batch WHERE state = 'pending' AND round_id IS NULL
            AND language = p_language AND base_version = p_version AND prompt_source = 'default'
        ORDER BY received_at, id LIMIT p_limit
    ) AS pending;
    IF ids IS NULL THEN RETURN; END IF;

    INSERT INTO mafia_queue.round (id, language, base_version) VALUES (p_id, p_language, p_version)
        ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN RETURN; END IF;
    UPDATE mafia_queue.batch SET round_id = p_id WHERE id = ANY(ids);
    RETURN QUERY SELECT unnest(ids);
END;
$$;

CREATE FUNCTION mafia_queue.prune_consent() RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM mafia_queue.clean();
    DELETE FROM mafia_queue.consent
        WHERE accepted_at + interval '28 days' <= CURRENT_TIMESTAMP;
END;
$$;

-- The backend calls this only after authenticated game ownership and explicit upload consent.
CREATE FUNCTION mafia_queue.issue_consent(
    p_id uuid, p_game uuid, p_digest bytea, p_language text, p_version text,
    p_base_fingerprint text, p_effective_fingerprint text, p_source text
)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM mafia_queue.prune_consent();
    IF (SELECT count(*) FROM mafia_queue.consent) >= 2000 THEN RETURN false; END IF;
    INSERT INTO mafia_queue.consent (
        id, game_id, receipt_digest, language, base_version, base_fingerprint, effective_fingerprint, source
    ) VALUES (
        p_id, p_game, p_digest, p_language, p_version, p_base_fingerprint, p_effective_fingerprint, p_source
    )
    ON CONFLICT DO NOTHING;
    RETURN FOUND OR EXISTS (
        SELECT 1 FROM mafia_queue.consent WHERE id = p_id AND game_id = p_game
            AND receipt_digest = p_digest AND language = p_language AND base_version = p_version
            AND base_fingerprint = p_base_fingerprint AND effective_fingerprint = p_effective_fingerprint
            AND source = p_source AND revoked_at IS NULL AND accepted_at + interval '7 days' > CURRENT_TIMESTAMP
    );
END;
$$;

-- For replay the bearer receipt is separate from the Unity session token.
-- The backend accepts only the structured pilot event format.
CREATE FUNCTION mafia_queue.accept_batch(
    p_consent uuid, p_game uuid, p_digest bytea, p_batch uuid, p_events jsonb
)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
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

    result := mafia_queue.enqueue(p_batch, receipt.id, receipt.language, receipt.base_version, p_events);
    IF result = 'accepted' AND receipt.source = 'experiment' THEN
        UPDATE mafia_queue.batch SET prompt_source = 'experiment' WHERE id = p_batch;
    END IF;
    RETURN result;
END;
$$;

CREATE FUNCTION mafia_queue.revoke_consent(p_consent uuid, p_game uuid, p_digest bytea)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM mafia_queue.prune_consent();
    UPDATE mafia_queue.consent SET revoked_at = coalesce(revoked_at, CURRENT_TIMESTAMP)
        WHERE id = p_consent AND game_id = p_game AND receipt_digest = p_digest;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM mafia_queue.withdraw(p_consent);
    RETURN true;
END;
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA mafia_queue FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA mafia_queue FROM PUBLIC;

COMMIT;
