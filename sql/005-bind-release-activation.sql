BEGIN;

ALTER TABLE mafia_queue.round
    ADD COLUMN release_parent text CHECK (release_parent ~ '^[a-f0-9]{40}$'),
    ADD COLUMN release_commit text CHECK (release_commit ~ '^[a-f0-9]{40}$'),
    ADD CONSTRAINT round_release_commit_pair CHECK (
        (release_parent IS NULL AND release_commit IS NULL)
        OR (release_parent IS NOT NULL AND release_commit IS NOT NULL AND release_parent <> release_commit)
    );

-- Retain only the public commit ID so an old release cannot be assigned to a new
-- round after evaluation records expire.
CREATE TABLE mafia_queue.used_release_commit (
    commit_sha text PRIMARY KEY CHECK (commit_sha ~ '^[a-f0-9]{40}$')
);
REVOKE ALL ON TABLE mafia_queue.used_release_commit FROM PUBLIC;

-- The publishing role records the exact manifest commit it authorized.
CREATE FUNCTION mafia_queue.record_bound_publication(
    p_id uuid, p_language text, p_base_version text, p_base_fingerprint text,
    p_version text, p_fingerprint text, p_parent text, p_commit text
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF p_parent IS NULL OR p_commit IS NULL OR p_parent = p_commit
       OR p_version IS NULL OR p_fingerprint IS NULL THEN
        RETURN false;
    END IF;
    PERFORM mafia_queue.clean();
    UPDATE mafia_queue.round AS r
        SET state = 'published', version = p_version, fingerprint = p_fingerprint,
            release_parent = p_parent, release_commit = p_commit, deadline = CURRENT_TIMESTAMP
        WHERE r.id = p_id AND r.state = 'leased'
          AND r.language = p_language AND r.base_version = p_base_version AND r.base_fingerprint = p_base_fingerprint
          AND EXISTS (SELECT 1 FROM mafia_queue.batch AS b WHERE b.round_id = r.id AND b.state = 'pending')
          AND NOT EXISTS (SELECT 1 FROM mafia_queue.used_release_commit AS used WHERE used.commit_sha = p_commit);
    IF FOUND THEN
        INSERT INTO mafia_queue.used_release_commit (commit_sha) VALUES (p_commit);
        RETURN true;
    END IF;
    RETURN EXISTS (
        SELECT 1 FROM mafia_queue.round AS r
        WHERE r.id = p_id AND r.state IN ('published', 'cleared')
          AND r.language = p_language AND r.base_version = p_base_version AND r.base_fingerprint = p_base_fingerprint
          AND r.version = p_version AND r.fingerprint = p_fingerprint
          AND r.release_parent = p_parent AND r.release_commit = p_commit
    );
END;
$$;

-- The activation role sees approval metadata only, with no access to queue payloads.
CREATE FUNCTION mafia_queue.read_bound_publication(p_id uuid)
RETURNS TABLE (state text, language text, base_version text, version text, fingerprint text,
               release_parent text, release_commit text)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    RETURN QUERY
    SELECT r.state, r.language, r.base_version, r.version, r.fingerprint, r.release_parent, r.release_commit
    FROM mafia_queue.round AS r
    WHERE r.id = p_id AND r.release_commit IS NOT NULL
      AND (r.state = 'cleared' OR (r.state = 'published'
          AND EXISTS (SELECT 1 FROM mafia_queue.batch AS b WHERE b.round_id = r.id AND b.state = 'pending')
          AND NOT EXISTS (
              SELECT 1 FROM mafia_queue.batch AS b
              WHERE b.round_id = r.id AND b.state = 'pending' AND b.expires_at <= clock_timestamp()
          )));
END;
$$;

CREATE FUNCTION mafia_queue.confirm_bound_publication(
    p_id uuid, p_language text, p_version text, p_fingerprint text, p_commit text
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    -- Share the queue's lock with withdrawal, expiration and other activation attempts.
    PERFORM pg_advisory_xact_lock(23590, 1);
    IF NOT EXISTS (
        SELECT 1 FROM mafia_queue.round AS r
        WHERE r.id = p_id AND r.state IN ('published', 'cleared') AND r.language = p_language
          AND r.version = p_version AND r.fingerprint = p_fingerprint AND r.release_commit = p_commit
          AND NOT EXISTS (
              SELECT 1 FROM mafia_queue.batch AS b
              WHERE b.round_id = r.id AND b.state = 'pending' AND b.expires_at <= clock_timestamp()
          )
    ) THEN
        RETURN false;
    END IF;
    RETURN mafia_queue.confirm_new_game(p_id, p_language, p_version, p_fingerprint);
END;
$$;

-- The publisher calls this before reverting a release that is still awaiting activation.
CREATE FUNCTION mafia_queue.cancel_bound_publication(p_id uuid, p_commit text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    PERFORM mafia_queue.clean();
    UPDATE mafia_queue.round
        SET state = 'cancelled'
        WHERE id = p_id AND state = 'published' AND release_commit = p_commit;
    IF FOUND THEN
        PERFORM mafia_queue.clean();
        RETURN true;
    END IF;
    RETURN EXISTS (
        SELECT 1 FROM mafia_queue.round WHERE id = p_id AND state = 'cancelled' AND release_commit = p_commit
    );
END;
$$;

REVOKE ALL ON FUNCTION mafia_queue.record_bound_publication(uuid, text, text, text, text, text, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION mafia_queue.read_bound_publication(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION mafia_queue.confirm_bound_publication(uuid, text, text, text, text) FROM PUBLIC;

REVOKE ALL ON FUNCTION mafia_queue.cancel_bound_publication(uuid, text) FROM PUBLIC;

COMMIT;
