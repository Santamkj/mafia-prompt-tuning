BEGIN;

-- Rollback can still inspect the exact publication after consent withdrawal
-- cancels activation. The activation role keeps its original, narrower read.
CREATE FUNCTION mafia_queue.read_rollback_publication(p_id uuid)
RETURNS TABLE (state text, language text, base_version text, version text, fingerprint text,
               release_parent text, release_commit text)
LANGUAGE sql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT r.state, r.language, r.base_version, r.version, r.fingerprint, r.release_parent, r.release_commit
    FROM mafia_queue.round AS r
    WHERE r.id = p_id AND r.release_commit IS NOT NULL AND r.release_parent IS NOT NULL
      AND r.version IS NOT NULL AND r.fingerprint IS NOT NULL
      AND r.state IN ('published', 'cleared', 'cancelled');
$$;

REVOKE ALL ON FUNCTION mafia_queue.read_rollback_publication(uuid) FROM PUBLIC;

COMMIT;
