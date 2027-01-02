BEGIN;

CREATE SCHEMA mafia_queue;
REVOKE ALL ON SCHEMA mafia_queue FROM PUBLIC;

CREATE TABLE mafia_queue.round (
    id uuid PRIMARY KEY,
    language text NOT NULL CHECK (language IN ('ko', 'en')),
    base_version text NOT NULL CHECK (base_version ~ '^[A-Za-z0-9._-]{1,64}$'),
    state text NOT NULL DEFAULT 'leased'
        CHECK (state IN ('leased', 'published', 'cleared', 'cancelled')),
    deadline timestamptz NOT NULL DEFAULT (CURRENT_TIMESTAMP + interval '1 hour'),
    version text CHECK (version ~ '^[A-Za-z0-9._-]{1,64}$' AND version <> base_version),
    fingerprint text CHECK (fingerprint ~ '^v1-[a-f0-9]{64}$'),
    CHECK ((version IS NULL) = (fingerprint IS NULL))
);

CREATE UNIQUE INDEX one_open_round
    ON mafia_queue.round (language, base_version)
    WHERE state IN ('leased', 'published');

CREATE TABLE mafia_queue.batch (
    id uuid PRIMARY KEY,
    consent_id uuid NOT NULL,
    language text NOT NULL CHECK (language IN ('ko', 'en')),
    base_version text NOT NULL CHECK (base_version ~ '^[A-Za-z0-9._-]{1,64}$'),
    payload jsonb,
    received_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at timestamptz NOT NULL DEFAULT (CURRENT_TIMESTAMP + interval '14 days'),
    round_id uuid REFERENCES mafia_queue.round (id) ON DELETE SET NULL,
    state text NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'consumed', 'expired', 'withdrawn')),
    CHECK ((state = 'pending') = (payload IS NOT NULL)),
    CHECK (octet_length(payload::text) <= 65536)
);

CREATE INDEX batch_ready ON mafia_queue.batch (language, base_version, received_at)
    WHERE state = 'pending' AND round_id IS NULL;

CREATE INDEX batch_consent ON mafia_queue.batch (consent_id);

CREATE TABLE mafia_queue.withdrawal (
    consent_id uuid PRIMARY KEY,
    expires_at timestamptz NOT NULL DEFAULT (CURRENT_TIMESTAMP + interval '21 days')
);

CREATE FUNCTION mafia_queue.clean() RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    -- The pilot admits one queue mutation at a time so capacity, expiry and clear are atomic.
    PERFORM pg_advisory_xact_lock(23590, 1);
    UPDATE mafia_queue.round AS rounds SET state = 'cancelled'
    WHERE (rounds.state = 'leased' AND rounds.deadline <= CURRENT_TIMESTAMP)
       OR (rounds.state IN ('leased', 'published') AND EXISTS (
            SELECT 1 FROM mafia_queue.batch AS batch
            WHERE batch.round_id = rounds.id AND batch.state = 'pending'
                AND batch.expires_at <= CURRENT_TIMESTAMP
       ));
    UPDATE mafia_queue.batch SET state = 'expired', payload = NULL
        WHERE state = 'pending' AND expires_at <= CURRENT_TIMESTAMP;
    UPDATE mafia_queue.batch AS batch SET round_id = NULL FROM mafia_queue.round AS rounds
        WHERE batch.round_id = rounds.id AND batch.state = 'pending' AND rounds.state = 'cancelled';
    DELETE FROM mafia_queue.batch
        WHERE state <> 'pending' AND expires_at + interval '7 days' <= CURRENT_TIMESTAMP;
    DELETE FROM mafia_queue.withdrawal WHERE expires_at <= CURRENT_TIMESTAMP;
    DELETE FROM mafia_queue.round AS rounds
        WHERE rounds.state IN ('cleared', 'cancelled') AND rounds.deadline + interval '21 days' <= CURRENT_TIMESTAMP
            AND NOT EXISTS (SELECT 1 FROM mafia_queue.batch AS batch WHERE batch.round_id = rounds.id);
END;
$$;

CREATE FUNCTION mafia_queue.enqueue(p_id uuid, p_consent uuid, p_language text, p_version text, p_events jsonb)
RETURNS text
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    existing mafia_queue.batch%ROWTYPE;
BEGIN
    PERFORM mafia_queue.clean();
    IF EXISTS (SELECT 1 FROM mafia_queue.withdrawal WHERE consent_id = p_consent) THEN
        RETURN 'withdrawn';
    END IF;
    IF p_events IS NULL OR jsonb_typeof(p_events) <> 'array' OR octet_length(p_events::text) > 65536 THEN
        RAISE EXCEPTION 'Invalid evaluation batch';
    END IF;
    IF jsonb_array_length(p_events) NOT BETWEEN 1 AND 500 OR EXISTS (
        SELECT 1 FROM jsonb_array_elements(p_events) AS event(value)
        WHERE jsonb_typeof(value) <> 'object' OR NOT (value ?& ARRAY['kind', 'day', 'actor', 'target'])
            OR value <> jsonb_build_object('kind', value->'kind', 'day', value->'day',
                                          'actor', value->'actor', 'target', value->'target')
            OR value->>'kind' NOT IN ('vote_recorded', 'vote_abstained', 'own_vote_claim')
            OR jsonb_typeof(value->'day') <> 'number' OR value->>'day' !~ '^([1-9]|[1-9][0-9]|100)$'
            OR jsonb_typeof(value->'actor') <> 'string' OR value->>'actor' !~ '^agent-([1-9]|1[0-2])$'
            OR jsonb_typeof(value->'target') <> 'string'
            OR (value->>'kind' = 'vote_abstained' AND value->>'target' <> '')
            OR (value->>'kind' <> 'vote_abstained'
                AND (value->>'target' !~ '^agent-([1-9]|1[0-2])$' OR value->>'target' = value->>'actor'))
            OR jsonb_typeof(value->'kind') <> 'string'
    ) THEN
        RAISE EXCEPTION 'Invalid structured evaluation events';
    END IF;

    SELECT * INTO existing FROM mafia_queue.batch WHERE id = p_id;
    IF FOUND THEN
        IF (existing.consent_id, existing.language, existing.base_version) IS DISTINCT FROM (p_consent, p_language, p_version)
            OR (existing.state = 'pending' AND existing.payload IS DISTINCT FROM p_events) THEN
            RAISE EXCEPTION 'Conflicting evaluation batch';
        END IF;
        RETURN existing.state;
    END IF;

    IF (SELECT count(*) FROM mafia_queue.batch) >= 2000 OR
       (SELECT coalesce(sum(octet_length(payload::text)), 0) FROM mafia_queue.batch WHERE state = 'pending')
           + octet_length(p_events::text) > 32 * 1024 * 1024 THEN
        RETURN 'capacity';
    END IF;
    INSERT INTO mafia_queue.batch (id, consent_id, language, base_version, payload)
        VALUES (p_id, p_consent, p_language, p_version, p_events);
    RETURN 'accepted';
END;
$$;

CREATE FUNCTION mafia_queue.lease(p_id uuid, p_language text, p_version text, p_limit integer)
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
            AND language = p_language AND base_version = p_version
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

CREATE FUNCTION mafia_queue.record_publication(p_id uuid, p_version text, p_fingerprint text)
RETURNS boolean
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM mafia_queue.clean();
    UPDATE mafia_queue.round SET state = 'published', version = p_version,
        fingerprint = p_fingerprint, deadline = CURRENT_TIMESTAMP
    WHERE id = p_id AND state = 'leased' AND p_version IS NOT NULL AND p_fingerprint IS NOT NULL;
    RETURN FOUND OR EXISTS (
        SELECT 1 FROM mafia_queue.round WHERE id = p_id AND state = 'published'
            AND version = p_version AND fingerprint = p_fingerprint
    );
END;
$$;

CREATE FUNCTION mafia_queue.confirm_new_game(p_id uuid, p_language text, p_version text, p_fingerprint text)
RETURNS boolean
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM mafia_queue.clean();
    UPDATE mafia_queue.round SET state = 'cleared', deadline = CURRENT_TIMESTAMP
    WHERE id = p_id AND state = 'published' AND language = p_language
        AND version = p_version AND fingerprint = p_fingerprint
        AND EXISTS (SELECT 1 FROM mafia_queue.batch WHERE round_id = p_id AND state = 'pending');
    IF FOUND THEN
        UPDATE mafia_queue.batch SET state = 'consumed', payload = NULL
            WHERE round_id = p_id AND state = 'pending';
        RETURN true;
    END IF;
    RETURN EXISTS (SELECT 1 FROM mafia_queue.round WHERE id = p_id AND state = 'cleared'
        AND language = p_language AND version = p_version AND fingerprint = p_fingerprint);
END;
$$;

CREATE FUNCTION mafia_queue.withdraw(p_consent uuid) RETURNS void
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM mafia_queue.clean();
    INSERT INTO mafia_queue.withdrawal (consent_id) VALUES (p_consent)
        ON CONFLICT (consent_id) DO NOTHING;
    UPDATE mafia_queue.round SET state = 'cancelled'
        WHERE state IN ('leased', 'published') AND id IN (
            SELECT round_id FROM mafia_queue.batch WHERE consent_id = p_consent AND state = 'pending'
        );
    UPDATE mafia_queue.batch SET state = 'withdrawn', payload = NULL
        WHERE consent_id = p_consent AND state = 'pending';
    PERFORM mafia_queue.clean();
END;
$$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA mafia_queue FROM PUBLIC;

COMMIT;
