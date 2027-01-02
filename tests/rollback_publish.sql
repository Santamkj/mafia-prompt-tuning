BEGIN;

CREATE ROLE fixture_rollback_apply;
CREATE ROLE fixture_rollback_activation;
GRANT USAGE ON SCHEMA mafia_queue TO fixture_rollback_apply, fixture_rollback_activation;
GRANT EXECUTE ON FUNCTION mafia_queue.read_bound_rollback(uuid),mafia_queue.fence_bound_rollback(uuid,text,text)
    TO fixture_rollback_apply;
GRANT EXECUTE ON FUNCTION mafia_queue.confirm_bound_publication(uuid,text,text,text,text)
    TO fixture_rollback_activation;

INSERT INTO mafia_queue.round (
    id,language,base_version,base_fingerprint,state,version,fingerprint,release_parent,release_commit
)
VALUES
    ('00120000-0000-0000-0000-000000000001','ko','fixture-ko','v1-'||repeat('a',64),
     'published','fixture-ko-vote1','v1-'||repeat('b',64),repeat('a',40),repeat('b',40)),
    ('00120000-0000-0000-0000-000000000002','en','fixture-en','v1-'||repeat('c',64),
     'cleared','fixture-en-vote1','v1-'||repeat('d',64),repeat('c',40),repeat('d',40));

INSERT INTO mafia_queue.batch (id,consent_id,language,base_version,payload,round_id)
VALUES
    ('00120000-0000-0000-0000-000000000003','00120000-0000-0000-0000-000000000004','ko',
     'fixture-ko','[{"kind":"vote_abstained","day":1,"actor":"agent-1","target":""}]',
     '00120000-0000-0000-0000-000000000001'),
    ('00120000-0000-0000-0000-000000000005','00120000-0000-0000-0000-000000000006','en',
     'fixture-en','[{"kind":"vote_abstained","day":1,"actor":"agent-2","target":""}]',NULL);

SET LOCAL ROLE fixture_rollback_apply;
DO $$
DECLARE
    published CONSTANT uuid := '00120000-0000-0000-0000-000000000001';
    cleared CONSTANT uuid := '00120000-0000-0000-0000-000000000002';
BEGIN
    IF has_table_privilege(current_user,'mafia_queue.batch','SELECT')
       OR has_function_privilege(current_user,'mafia_queue.confirm_bound_publication(uuid,text,text,text,text)','EXECUTE')
       OR has_function_privilege(current_user,'mafia_queue.record_bound_publication(uuid,text,text,text,text,text,text,text)','EXECUTE')
       OR has_function_privilege(current_user,'mafia_queue.cancel_bound_publication(uuid,text)','EXECUTE') THEN
        RAISE EXCEPTION 'Rollback writer has excessive permissions';
    END IF;
    IF NOT EXISTS (SELECT FROM mafia_queue.read_bound_rollback(published)
                   WHERE state = 'published' AND base_fingerprint = 'v1-' || repeat('a',64)) THEN
        RAISE EXCEPTION 'Rollback cannot see the previous approved default identity';
    END IF;
    IF mafia_queue.fence_bound_rollback(published,repeat('c',40),repeat('b',40))
       OR mafia_queue.fence_bound_rollback(published,repeat('a',40),repeat('c',40)) THEN
        RAISE EXCEPTION 'Rollback fence accepted a different release';
    END IF;
    IF NOT mafia_queue.fence_bound_rollback(published,repeat('a',40),repeat('b',40))
       OR NOT mafia_queue.fence_bound_rollback(cleared,repeat('c',40),repeat('d',40)) THEN
        RAISE EXCEPTION 'Exact rollback publication could not be fenced';
    END IF;
    IF NOT mafia_queue.fence_bound_rollback(published,repeat('a',40),repeat('b',40))
       OR NOT EXISTS (SELECT FROM mafia_queue.read_bound_rollback(published) WHERE state = 'cancelled')
       OR NOT EXISTS (SELECT FROM mafia_queue.read_bound_rollback(cleared) WHERE state = 'cleared') THEN
        RAISE EXCEPTION 'Rollback fence did not preserve the original clearance state';
    END IF;
END;
$$;
RESET ROLE;

SET LOCAL ROLE fixture_rollback_activation;
DO $$
BEGIN
    IF mafia_queue.confirm_bound_publication('00120000-0000-0000-0000-000000000001',
            'ko','fixture-ko-vote1','v1-'||repeat('b',64),repeat('b',40)) THEN
        RAISE EXCEPTION 'A rollback-fenced round could still be cleared';
    END IF;
END;
$$;
RESET ROLE;

DO $$
BEGIN
    IF (SELECT count(*) FROM mafia_queue.batch WHERE state = 'pending' AND payload IS NOT NULL
             AND round_id IS NULL) <> 2 THEN
        RAISE EXCEPTION 'Rollback modified or consumed queued evidence';
    END IF;
END;
$$;

ROLLBACK;
