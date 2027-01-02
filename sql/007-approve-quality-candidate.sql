BEGIN;

CREATE TABLE mafia_queue.quality_candidate (
    round_id uuid PRIMARY KEY REFERENCES mafia_queue.round(id) ON DELETE CASCADE,
    version text NOT NULL CHECK (version ~ '^[A-Za-z0-9._-]{1,64}$'),
    fingerprint text NOT NULL CHECK (fingerprint ~ '^v1-[a-f0-9]{64}$'),
    parent_commit text NOT NULL CHECK (parent_commit ~ '^[a-f0-9]{40}$'),
    candidate_commit text NOT NULL CHECK (candidate_commit ~ '^[a-f0-9]{40}$' AND candidate_commit <> parent_commit)
);
REVOKE ALL ON TABLE mafia_queue.quality_candidate FROM PUBLIC;

-- Grant these two functions only to the local candidate evaluation identity.
CREATE FUNCTION mafia_queue.read_quality_candidate_round(p_id uuid)
RETURNS TABLE (language text, base_version text, base_fingerprint text, phase text)
LANGUAGE sql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT r.language, r.base_version, r.base_fingerprint, r.quality_phase
    FROM mafia_queue.round AS r
    WHERE r.id = p_id AND r.state = 'leased' AND r.quality_phase IS NOT NULL
      AND r.deadline > clock_timestamp()
      AND EXISTS (SELECT FROM mafia_queue.batch AS b WHERE b.round_id = r.id AND b.state = 'pending')
      AND NOT EXISTS (
          SELECT FROM mafia_queue.batch AS b
          WHERE b.round_id = r.id AND b.state = 'pending' AND b.expires_at <= clock_timestamp()
      );
$$;

CREATE FUNCTION mafia_queue.approve_quality_candidate(
    p_id uuid, p_language text, p_base_version text, p_base_fingerprint text,
    p_version text, p_fingerprint text, p_parent text, p_commit text
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF p_version IS NULL OR p_fingerprint IS NULL OR p_parent IS NULL OR p_commit IS NULL
       OR p_version <> (p_base_version || '-vote1')
       OR p_fingerprint = p_base_fingerprint OR p_parent = p_commit THEN
        RETURN false;
    END IF;
    PERFORM mafia_queue.prune_consent();
    IF NOT EXISTS (
        SELECT FROM mafia_queue.read_quality_candidate_round(p_id) AS r
        WHERE r.language = p_language AND r.base_version = p_base_version
          AND r.base_fingerprint = p_base_fingerprint AND r.phase = 'day'
    ) THEN
        RETURN false;
    END IF;

    INSERT INTO mafia_queue.quality_candidate (round_id, version, fingerprint, parent_commit, candidate_commit)
        VALUES (p_id, p_version, p_fingerprint, p_parent, p_commit)
        ON CONFLICT DO NOTHING;
    RETURN FOUND OR EXISTS (
        SELECT FROM mafia_queue.quality_candidate AS c WHERE c.round_id = p_id
          AND (c.version, c.fingerprint, c.parent_commit, c.candidate_commit)
                = (p_version, p_fingerprint, p_parent, p_commit)
    );
END;
$$;

CREATE OR REPLACE FUNCTION mafia_queue.record_bound_publication(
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
        WHERE r.id = p_id AND r.state = 'leased' AND r.deadline > clock_timestamp()
          AND r.language = p_language AND r.base_version = p_base_version AND r.base_fingerprint = p_base_fingerprint
          AND EXISTS (SELECT FROM mafia_queue.batch AS b WHERE b.round_id = r.id AND b.state = 'pending')
          AND NOT EXISTS (SELECT FROM mafia_queue.batch AS b WHERE b.round_id = r.id
                            AND b.state = 'pending' AND b.expires_at <= clock_timestamp())
          AND NOT EXISTS (SELECT FROM mafia_queue.used_release_commit AS used WHERE used.commit_sha = p_commit)
          AND (r.quality_phase IS NULL OR EXISTS (
              SELECT FROM mafia_queue.quality_candidate AS c WHERE c.round_id = r.id
                AND (c.version, c.fingerprint, c.parent_commit, c.candidate_commit)
                       = (p_version, p_fingerprint, p_parent, p_commit)
          ));
    IF FOUND THEN
        INSERT INTO mafia_queue.used_release_commit (commit_sha) VALUES (p_commit);
        RETURN true;
    END IF;
    RETURN EXISTS (
        SELECT FROM mafia_queue.round AS r
        WHERE r.id = p_id AND r.state IN ('published', 'cleared')
          AND r.language = p_language AND r.base_version = p_base_version AND r.base_fingerprint = p_base_fingerprint
          AND (r.version, r.fingerprint, r.release_parent, r.release_commit)
                = (p_version, p_fingerprint, p_parent, p_commit)
    );
END;
$$;

REVOKE ALL ON FUNCTION mafia_queue.read_quality_candidate_round(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION mafia_queue.approve_quality_candidate(uuid,text,text,text,text,text,text,text) FROM PUBLIC;
REVOKE ALL ON FUNCTION mafia_queue.record_bound_publication(uuid,text,text,text,text,text,text,text) FROM PUBLIC;

COMMIT;
