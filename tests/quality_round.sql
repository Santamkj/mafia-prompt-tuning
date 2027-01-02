BEGIN;

SELECT mafia_queue.run_queue_retention();

CREATE ROLE fixture_quality_worker;
CREATE ROLE fixture_quality_approver;
CREATE ROLE fixture_quality_publisher;
GRANT USAGE ON SCHEMA mafia_queue TO fixture_quality_worker;
GRANT EXECUTE ON FUNCTION mafia_queue.lease_quality_round(uuid,text,text,text,text,text[]) TO fixture_quality_worker;
GRANT USAGE ON SCHEMA mafia_queue TO fixture_quality_approver, fixture_quality_publisher;
GRANT EXECUTE ON FUNCTION mafia_queue.read_quality_candidate_round(uuid),
    mafia_queue.approve_quality_candidate(uuid,text,text,text,text,text,text,text) TO fixture_quality_approver;
GRANT EXECUTE ON FUNCTION mafia_queue.record_bound_publication(uuid,text,text,text,text,text,text,text),
    mafia_queue.read_quality_release(uuid,boolean)
    TO fixture_quality_publisher;

-- Stable commands and game UUIDs below are generated test fixtures.
CREATE TEMP TABLE quality_cases ON COMMIT DROP AS
SELECT i,
       ('00000011-0000-0000-0000-' || lpad(i::text,12,'0'))::uuid AS batch_id,
       lpad(i::text,32,'0')::uuid AS game_id,
       CASE WHEN i = 13 THEN 'en' ELSE 'ko' END AS language,
       'fixture-default-v12' AS version,
       'v1-' || repeat('a',64) AS base_fingerprint,
       CASE WHEN i = 12 THEN 'v1-' || repeat('b',64) ELSE 'v1-' || repeat('a',64) END AS fingerprint
FROM generate_series(1,13) AS i;

DO $$
DECLARE
    sample record;
    test_digest bytea := decode(repeat('01',32),'hex');
BEGIN
    FOR sample IN SELECT * FROM quality_cases LOOP
        IF NOT mafia_queue.issue_consent(sample.batch_id,sample.game_id,test_digest,sample.language,
              sample.version,sample.base_fingerprint,sample.fingerprint,
              CASE WHEN sample.i = 12 THEN 'experiment' ELSE 'default' END)
           OR mafia_queue.accept_batch(sample.batch_id,sample.game_id,test_digest,sample.batch_id,
              '[{"kind":"vote_recorded","day":1,"actor":"agent-1","target":"agent-2"}]'::jsonb) <> 'accepted' THEN
            RAISE EXCEPTION 'Synthetic consent and intake failed';
        END IF;
    END LOOP;
END;
$$;

CREATE TEMP TABLE quality_sample_ids ON COMMIT DROP AS
SELECT i, 'journal-' || left(encode(sha256(convert_to(
    replace(game_id::text,'-','') || ':day:' || base_fingerprint,'UTF8'
)), 'hex'),24) AS sample
FROM quality_cases;
GRANT SELECT ON quality_sample_ids TO fixture_quality_worker;

SET LOCAL ROLE fixture_quality_worker;
DO $$
DECLARE
    ids text[] := (SELECT array_agg(sample ORDER BY i) FROM quality_sample_ids WHERE i <= 10);
    round_a CONSTANT uuid := '00000010-0000-0000-0000-000000000001';
    round_b CONSTANT uuid := '00000010-0000-0000-0000-000000000002';
    base CONSTANT text := 'v1-' || repeat('a',64);
BEGIN
    IF ids[1] <> 'journal-975fd06eaa5914fe2690e710' THEN
        RAISE EXCEPTION 'The SQL hash is not aligned with the external sample contract';
    END IF;
    IF has_table_privilege(current_user, 'mafia_queue.batch', 'SELECT')
       OR has_function_privilege(current_user, 'mafia_queue.read_benchmark_round(uuid)', 'EXECUTE')
       OR has_function_privilege(current_user, 'mafia_queue.confirm_bound_publication(uuid,text,text,text,text)', 'EXECUTE') THEN
        RAISE EXCEPTION 'Quality lease role has excessive privileges';
    END IF;
    IF mafia_queue.lease_quality_round(round_a,'ko','fixture-default-v12',base,'day',
             ids[1:9] || ids[1])
       OR mafia_queue.lease_quality_round(round_a,'ko','fixture-default-v12',base,'day',
             ids[1:9] || (SELECT sample FROM quality_sample_ids WHERE i = 12))
       OR mafia_queue.lease_quality_round(round_a,'ko','fixture-default-v12',base,'day',
             ids[1:9] || (SELECT sample FROM quality_sample_ids WHERE i = 13))
       OR mafia_queue.lease_quality_round(round_a,'ko','fixture-default-v12','v1-' || repeat('b',64),'day',ids)
       OR mafia_queue.lease_quality_round(round_a,'ko','fixture-default-v12',base,'meeting',ids) THEN
        RAISE EXCEPTION 'An incorrect or non-consented cohort was leased';
    END IF;
    IF NOT mafia_queue.lease_quality_round(round_a,'ko','fixture-default-v12',base,'day',ids)
       OR NOT mafia_queue.lease_quality_round(round_a,'ko','fixture-default-v12',base,'day',ids)
       OR mafia_queue.lease_quality_round(round_b,'ko','fixture-default-v12',base,'day',ids)
       OR mafia_queue.lease_quality_round(round_a,'ko','fixture-default-v12',base,'day',
             ids[1:9] || (SELECT sample FROM quality_sample_ids WHERE i = 11)) THEN
        RAISE EXCEPTION 'Quality lease did not enforce the exact set or idempotency';
    END IF;
END;
$$;
RESET ROLE;

DO $$
DECLARE
    round_a CONSTANT uuid := '00000010-0000-0000-0000-000000000001';
    round_b CONSTANT uuid := '00000010-0000-0000-0000-000000000002';
    base CONSTANT text := 'v1-' || repeat('a',64);
    candidate CONSTANT text := 'v1-' || repeat('e',64);
    release_sha CONSTANT text := repeat('d',40);
    next_version CONSTANT text := 'fixture-default-v12-vote1';
    test_digest bytea := decode(repeat('01',32),'hex');
    withdrawal record;
    replacement_ids text[] := (SELECT array_agg(sample) FROM quality_sample_ids WHERE i BETWEEN 2 AND 11);
BEGIN
    IF has_function_privilege('fixture_quality_publisher',
           'mafia_queue.approve_quality_candidate(uuid,text,text,text,text,text,text,text)', 'EXECUTE')
       OR has_function_privilege('fixture_quality_approver',
           'mafia_queue.record_bound_publication(uuid,text,text,text,text,text,text,text)', 'EXECUTE')
       OR has_table_privilege('fixture_quality_publisher','mafia_queue.quality_candidate','UPDATE') THEN
        RAISE EXCEPTION 'Quality review and publication privileges have not been separated';
    END IF;
    IF (SELECT count(*) FROM mafia_queue.batch WHERE round_id = round_a AND state = 'pending') <> 10
       OR EXISTS (SELECT FROM mafia_queue.batch AS b JOIN quality_cases AS q ON q.batch_id = b.id
                            WHERE q.i > 10 AND b.round_id IS NOT NULL) THEN
        RAISE EXCEPTION 'An unrelated game entered the scored round';
    END IF;

    SELECT * INTO withdrawal FROM quality_cases WHERE i = 1;
    IF NOT mafia_queue.revoke_consent(withdrawal.batch_id,withdrawal.game_id,test_digest) THEN
        RAISE EXCEPTION 'Synthetic consent could not be withdrawn';
    END IF;
    IF mafia_queue.approve_quality_candidate(round_a,'ko','fixture-default-v12',base,next_version,
            candidate,repeat('c',40),release_sha)
       OR mafia_queue.record_bound_publication(round_a,'ko','fixture-default-v12',base,next_version,
            candidate,repeat('c',40),release_sha) THEN
        RAISE EXCEPTION 'Withdrawal did not invalidate the scored round';
    END IF;

    IF NOT mafia_queue.lease_quality_round(round_b,'ko','fixture-default-v12',base,'day',replacement_ids) THEN
        RAISE EXCEPTION 'Synthetic replacement evaluation did not lease the exact games';
    END IF;
    IF EXISTS (SELECT FROM mafia_queue.read_quality_release(round_b,false)) THEN
        RAISE EXCEPTION 'Unapproved quality candidate was visible to publication';
    END IF;
    IF mafia_queue.record_bound_publication(round_b,'ko','fixture-default-v12',base,next_version,
            candidate,repeat('c',40),release_sha) THEN
        RAISE EXCEPTION 'An unreviewed quality candidate could be published';
    END IF;
    IF NOT mafia_queue.approve_quality_candidate(round_b,'ko','fixture-default-v12',base,next_version,
            candidate,repeat('c',40),release_sha) THEN
        RAISE EXCEPTION 'The evaluated exact candidate could not be approved';
    END IF;
    IF NOT EXISTS (SELECT FROM mafia_queue.read_quality_release(round_b,false) WHERE state = 'leased')
       OR EXISTS (SELECT FROM mafia_queue.read_quality_release(round_b,true)) THEN
        RAISE EXCEPTION 'A candidate must be bound before claiming the push fence';
    END IF;
    IF NOT mafia_queue.approve_quality_candidate(round_b,'ko','fixture-default-v12',base,next_version,
            candidate,repeat('c',40),release_sha)
       OR mafia_queue.approve_quality_candidate(round_b,'ko','fixture-default-v12',base,next_version,
            candidate,repeat('c',40),repeat('f',40))
       OR mafia_queue.record_bound_publication(round_b,'ko','fixture-default-v12',base,next_version,
            candidate,repeat('c',40),repeat('f',40))
       OR mafia_queue.record_bound_publication(round_b,'ko','fixture-default-v12',base,next_version,
            'v1-' || repeat('2',64),repeat('c',40),release_sha) THEN
        RAISE EXCEPTION 'Approval did not bind the fingerprint and exact commit';
    END IF;
    IF NOT mafia_queue.record_bound_publication(round_b,'ko','fixture-default-v12',base,next_version,
            candidate,repeat('c',40),release_sha) THEN
        RAISE EXCEPTION 'Synthetic replacement evaluation could not bind publication';
    END IF;
    IF NOT EXISTS (
        SELECT FROM mafia_queue.read_quality_release(round_b,true)
        WHERE state = 'published' AND candidate_commit = release_sha AND parent_commit = repeat('c',40)
    ) THEN
        RAISE EXCEPTION 'Only the bound Git commit should be available to the fenced publisher';
    END IF;
    IF (SELECT count(*) FROM mafia_queue.batch WHERE state = 'consumed') <> 0
       OR mafia_queue.confirm_bound_publication(round_b,'ko',next_version,candidate,repeat('a',40)) THEN
        RAISE EXCEPTION 'A pending or unrelated release cleared the evaluated sample';
    END IF;
    IF NOT mafia_queue.confirm_bound_publication(round_b,'ko',next_version,candidate,release_sha) THEN
        RAISE EXCEPTION 'The synthetic published version could not confirm the exact cohort';
    END IF;
    IF (SELECT count(*) FROM mafia_queue.batch WHERE state = 'consumed' AND payload IS NULL) <> 10
       OR (SELECT count(*) FROM mafia_queue.batch WHERE state = 'pending' AND payload IS NOT NULL) <> 2
       OR (SELECT count(*) FROM mafia_queue.batch WHERE state = 'withdrawn' AND payload IS NULL) <> 1 THEN
        RAISE EXCEPTION 'Clear changed a batch outside the confirmed cohort';
    END IF;
END;
$$;

ROLLBACK;
