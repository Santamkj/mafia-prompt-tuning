BEGIN;

CREATE FUNCTION mafia_queue.read_bound_rollback(p_id uuid)
RETURNS TABLE (state text, language text, base_version text, version text, fingerprint text,
               release_parent text, release_commit text, base_fingerprint text)
LANGUAGE sql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT p.*, r.base_fingerprint
    FROM mafia_queue.read_rollback_publication(p_id) AS p
    JOIN mafia_queue.round AS r ON r.id = p_id
    WHERE r.base_fingerprint IS NOT NULL;
$$;

-- Only the originally published commit can be fenced. An already-cleared
-- round remains cleared. Pending rounds are invalidated before Git changes.
CREATE FUNCTION mafia_queue.fence_bound_rollback(p_id uuid, p_parent text, p_release text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    release_state text;
BEGIN
    PERFORM mafia_queue.clean();
    SELECT r.state INTO release_state
    FROM mafia_queue.read_bound_rollback(p_id) AS r
    WHERE r.release_parent = p_parent AND r.release_commit = p_release;
    IF NOT FOUND THEN RETURN false; END IF;
    IF release_state IN ('cleared', 'cancelled') THEN RETURN true; END IF;
    RETURN mafia_queue.cancel_bound_publication(p_id, p_release);
END;
$$;

REVOKE ALL ON FUNCTION mafia_queue.read_bound_rollback(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION mafia_queue.fence_bound_rollback(uuid,text,text) FROM PUBLIC;

COMMIT;
