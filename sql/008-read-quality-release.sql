BEGIN;

CREATE FUNCTION mafia_queue.read_quality_release(p_id uuid, p_hold_for_push boolean)
RETURNS TABLE (state text, language text, base_version text, base_fingerprint text,
               version text, fingerprint text, parent_commit text, candidate_commit text)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    -- The publisher can briefly fence a checked push without acquiring any
    -- direct write privileges. A concurrent withdrawal wins if it has the lock.
    IF p_hold_for_push THEN
        IF NOT pg_try_advisory_xact_lock(23590, 1) THEN RETURN; END IF;
    END IF;

    RETURN QUERY
    SELECT r.state, r.language, r.base_version, r.base_fingerprint,
           q.version, q.fingerprint, q.parent_commit, q.candidate_commit
    FROM mafia_queue.round AS r
    JOIN mafia_queue.quality_candidate AS q ON q.round_id = r.id
    WHERE r.id = p_id AND r.quality_phase = 'day'
      AND ((NOT p_hold_for_push AND r.state = 'leased' AND r.deadline > clock_timestamp())
           OR (r.state = 'published' AND (r.version, r.fingerprint, r.release_parent, r.release_commit)
                   = (q.version, q.fingerprint, q.parent_commit, q.candidate_commit)))
      AND EXISTS (SELECT FROM mafia_queue.batch AS b WHERE b.round_id = r.id AND b.state = 'pending')
      AND NOT EXISTS (
          SELECT FROM mafia_queue.batch AS b WHERE b.round_id = r.id
            AND b.state = 'pending' AND b.expires_at <= clock_timestamp()
      );
END;
$$;

REVOKE ALL ON FUNCTION mafia_queue.read_quality_release(uuid, boolean) FROM PUBLIC;

COMMIT;
