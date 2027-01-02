BEGIN;

ALTER TABLE mafia_queue.round
    ADD COLUMN quality_phase text CHECK (quality_phase IN ('day', 'meeting'));

-- The scored sample IDs are derived from the journal's random game ID, phase and
-- effective fingerprint. No transcripts or score values are read or stored here.
CREATE FUNCTION mafia_queue.lease_quality_round(
    p_id uuid, p_language text, p_version text, p_fingerprint text, p_phase text, p_samples text[]
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    existing mafia_queue.round%ROWTYPE;
    matched uuid[];
    sample_count integer;
BEGIN
    sample_count := cardinality(p_samples);
    IF p_id IS NULL OR p_language IS NULL OR p_language NOT IN ('ko', 'en')
       OR p_version IS NULL OR p_version !~ '^[A-Za-z0-9._-]{1,64}$'
       OR p_fingerprint IS NULL OR p_fingerprint !~ '^v1-[a-f0-9]{64}$'
       OR p_phase IS NULL OR p_phase NOT IN ('day', 'meeting')
       OR sample_count IS NULL OR sample_count NOT BETWEEN 10 AND 12
       OR array_ndims(p_samples) IS DISTINCT FROM 1
       OR EXISTS (SELECT FROM unnest(p_samples) AS sample WHERE sample IS NULL OR sample !~ '^journal-[a-f0-9]{24}$')
       OR sample_count <> (SELECT count(DISTINCT sample) FROM unnest(p_samples) AS sample) THEN
        RETURN false;
    END IF;

    -- Pruning takes the same transaction lock as intake, withdrawal and Clear.
    PERFORM mafia_queue.prune_consent();
    SELECT * INTO existing FROM mafia_queue.round WHERE id = p_id;
    IF FOUND AND (existing.state <> 'leased' OR
        (existing.language, existing.base_version, existing.base_fingerprint, existing.quality_phase)
             IS DISTINCT FROM (p_language, p_version, p_fingerprint, p_phase)) THEN
        RETURN false;
    END IF;

    WITH candidates AS (
        SELECT b.id, 'journal-' || left(encode(sha256(convert_to(
            replace(c.game_id::text, '-', '') || ':' || p_phase || ':' || p_fingerprint,
            'UTF8')), 'hex'), 24) AS sample_id
        FROM mafia_queue.batch AS b
        JOIN mafia_queue.consent AS c ON c.id = b.consent_id
        WHERE b.state = 'pending' AND b.expires_at > clock_timestamp()
          AND b.language = p_language AND c.language = p_language
          AND b.base_version = p_version AND c.base_version = p_version
          AND b.prompt_source = 'default' AND c.source = 'default' AND c.revoked_at IS NULL
          AND c.base_fingerprint = p_fingerprint AND c.effective_fingerprint = p_fingerprint
          AND b.round_id IS NOT DISTINCT FROM existing.id
    )
    SELECT array_agg(id) INTO matched
    FROM candidates WHERE sample_id = ANY(p_samples)
    HAVING count(*) = sample_count AND count(DISTINCT sample_id) = sample_count;

    IF matched IS NULL THEN RETURN false; END IF;
    IF existing.id IS NOT NULL THEN
        RETURN sample_count = (
            SELECT count(*) FROM mafia_queue.batch WHERE round_id = existing.id AND state = 'pending'
        );
    END IF;

    INSERT INTO mafia_queue.round (id, language, base_version, base_fingerprint, quality_phase)
        VALUES (p_id, p_language, p_version, p_fingerprint, p_phase)
        ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE mafia_queue.batch SET round_id = p_id WHERE id = ANY(matched);
    RETURN true;
END;
$$;

REVOKE ALL ON FUNCTION mafia_queue.lease_quality_round(uuid,text,text,text,text,text[]) FROM PUBLIC;

COMMIT;
