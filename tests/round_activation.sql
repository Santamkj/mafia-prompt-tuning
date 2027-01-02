BEGIN;

CREATE ROLE fixture_publisher;
CREATE ROLE fixture_activator;
GRANT USAGE ON SCHEMA mafia_queue TO fixture_publisher, fixture_activator;
GRANT EXECUTE ON FUNCTION mafia_queue.record_bound_publication(uuid,text,text,text,text,text,text,text),
    mafia_queue.cancel_bound_publication(uuid,text) TO fixture_publisher;
GRANT EXECUTE ON FUNCTION mafia_queue.read_bound_publication(uuid),
    mafia_queue.confirm_bound_publication(uuid,text,text,text,text) TO fixture_activator;

INSERT INTO mafia_queue.round (id,language,base_version,base_fingerprint)
SELECT ('00000000-0000-0000-0000-' || lpad(i::text,12,'0'))::uuid,
       CASE WHEN i = 2 THEN 'en' ELSE 'ko' END, 'fixture-base-' || i, 'v1-' || repeat('a',64)
FROM generate_series(1,7) AS i;

INSERT INTO mafia_queue.batch (id,consent_id,language,base_version,payload,round_id)
SELECT ('00000001-0000-0000-0000-' || lpad(i::text,12,'0'))::uuid,
       ('00000002-0000-0000-0000-' || lpad(i::text,12,'0'))::uuid,
       CASE WHEN i = 2 THEN 'en' ELSE 'ko' END, 'fixture-base-' || i, '[]'::jsonb,
       ('00000000-0000-0000-0000-' || lpad(i::text,12,'0'))::uuid
FROM generate_series(1,7) AS i;

SET LOCAL ROLE fixture_publisher;

DO $$
DECLARE
    i integer;
    round_id uuid;
    lang text;
BEGIN
    FOR i IN 1..5 LOOP
        round_id := ('00000000-0000-0000-0000-' || lpad(i::text,12,'0'))::uuid;
        lang := CASE WHEN i = 2 THEN 'en' ELSE 'ko' END;
        IF NOT mafia_queue.record_bound_publication(round_id, lang, 'fixture-base-' || i,
                    'v1-' || repeat('a',64), 'fixture-next-' || i, 'v1-' || repeat('b',64),
                    repeat('c',40), lpad(i::text,40,'d')) THEN
            RAISE EXCEPTION 'Binding the fixture release failed';
        END IF;
        IF mafia_queue.record_bound_publication(round_id, lang, 'fixture-base-' || i,
                    'v1-' || repeat('a',64), 'fixture-next-' || i, 'v1-' || repeat('b',64),
                    repeat('c',40), repeat('e',40)) THEN
            RAISE EXCEPTION 'A different commit replaced an approval';
        END IF;
    END LOOP;

    IF mafia_queue.record_bound_publication('00000000-0000-0000-0000-000000000006','ko','fixture-base-6',
                'v1-' || repeat('a',64),'fixture-next-6','v1-' || repeat('b',64),repeat('c',40),lpad('1',40,'d')) THEN
        RAISE EXCEPTION 'The same release commit was assigned to two rounds';
    END IF;

    IF has_table_privilege(current_user, 'mafia_queue.batch', 'SELECT')
       OR has_function_privilege(current_user,
           'mafia_queue.confirm_bound_publication(uuid,text,text,text,text)', 'EXECUTE') THEN
        RAISE EXCEPTION 'Publishing role has excessive privileges';
    END IF;
END;
$$;
RESET ROLE;

SELECT mafia_queue.record_publication('00000000-0000-0000-0000-000000000006',
                                     'fixture-next-6', 'v1-' || repeat('b',64));

SET LOCAL ROLE fixture_activator;
DO $$
DECLARE
    first_round CONSTANT uuid := '00000000-0000-0000-0000-000000000001';
    withdrawn_round CONSTANT uuid := '00000000-0000-0000-0000-000000000003';
    approved_commit CONSTANT text := lpad('1',40,'d');
    approved_fingerprint CONSTANT text := 'v1-' || repeat('b',64);
BEGIN
    IF has_table_privilege(current_user, 'mafia_queue.batch', 'SELECT')
       OR has_table_privilege(current_user, 'mafia_queue.round', 'UPDATE')
       OR has_function_privilege(current_user, 'mafia_queue.confirm_new_game(uuid,text,text,text)', 'EXECUTE')
       OR has_function_privilege(current_user, 'mafia_queue.cancel_bound_publication(uuid,text)', 'EXECUTE')
       OR has_function_privilege(current_user,
           'mafia_queue.record_bound_publication(uuid,text,text,text,text,text,text,text)', 'EXECUTE') THEN
        RAISE EXCEPTION 'Activation role has excessive privileges';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM mafia_queue.read_bound_publication(first_round)
                      WHERE state = 'published' AND release_commit = approved_commit)
       OR NOT EXISTS (SELECT 1 FROM mafia_queue.read_bound_publication(withdrawn_round)
                      WHERE state = 'published')
       OR EXISTS (SELECT 1 FROM mafia_queue.read_bound_publication('00000000-0000-0000-0000-000000000006')) THEN
        RAISE EXCEPTION 'Round metadata was not limited to a current bound publication';
    END IF;

    IF mafia_queue.confirm_bound_publication(first_round,'ko','fixture-next-1',approved_fingerprint,repeat('e',40))
       OR mafia_queue.confirm_bound_publication(first_round,'en','fixture-next-1',approved_fingerprint,approved_commit)
       OR mafia_queue.confirm_bound_publication(first_round,'ko','fixture-next-1','v1-' || repeat('f',64),approved_commit) THEN
        RAISE EXCEPTION 'An unrelated proof could clear a round';
    END IF;

    IF NOT mafia_queue.confirm_bound_publication(first_round,'ko','fixture-next-1',approved_fingerprint,approved_commit)
       OR NOT EXISTS (SELECT 1 FROM mafia_queue.read_bound_publication(first_round) WHERE state = 'cleared') THEN
        RAISE EXCEPTION 'The matching publication did not clear the intended round';
    END IF;
END;
$$;
RESET ROLE;

SELECT mafia_queue.withdraw('00000002-0000-0000-0000-000000000003');
UPDATE mafia_queue.batch SET expires_at = clock_timestamp() - interval '1 second'
    WHERE round_id = '00000000-0000-0000-0000-000000000004';

SET LOCAL ROLE fixture_publisher;
DO $$
DECLARE
    rollback_round CONSTANT uuid := '00000000-0000-0000-0000-000000000005';
BEGIN
    IF mafia_queue.cancel_bound_publication(rollback_round,repeat('e',40))
       OR NOT mafia_queue.cancel_bound_publication(rollback_round,lpad('5',40,'d'))
       OR NOT mafia_queue.cancel_bound_publication(rollback_round,lpad('5',40,'d')) THEN
        RAISE EXCEPTION 'The rollback fence did not cancel exactly the approved commit';
    END IF;
END;
$$;
RESET ROLE;

SET LOCAL ROLE fixture_activator;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM mafia_queue.read_bound_publication('00000000-0000-0000-0000-000000000003'))
       OR EXISTS (SELECT 1 FROM mafia_queue.read_bound_publication('00000000-0000-0000-0000-000000000004'))
       OR mafia_queue.confirm_bound_publication('00000000-0000-0000-0000-000000000003','ko',
                    'fixture-next-3','v1-' || repeat('b',64),lpad('3',40,'d'))
       OR mafia_queue.confirm_bound_publication('00000000-0000-0000-0000-000000000004','ko',
                    'fixture-next-4','v1-' || repeat('b',64),lpad('4',40,'d'))
       OR mafia_queue.confirm_bound_publication('00000000-0000-0000-0000-000000000005','ko',
                    'fixture-next-5','v1-' || repeat('b',64),lpad('5',40,'d')) THEN
        RAISE EXCEPTION 'A withdrawn, expired or rolled back round could be cleared';
    END IF;
END;
$$;
RESET ROLE;

DO $$
BEGIN
    IF (SELECT count(*) FROM mafia_queue.batch WHERE state = 'consumed') <> 1
       OR NOT EXISTS (SELECT 1 FROM mafia_queue.batch
                      WHERE round_id = '00000000-0000-0000-0000-000000000001'
                        AND state = 'consumed' AND payload IS NULL)
       OR NOT EXISTS (SELECT 1 FROM mafia_queue.batch
                      WHERE id = '00000001-0000-0000-0000-000000000005'
                        AND state = 'pending' AND round_id IS NULL)
       OR (SELECT count(*) FROM mafia_queue.batch
           WHERE id IN ('00000001-0000-0000-0000-000000000002','00000001-0000-0000-0000-000000000005',
                        '00000001-0000-0000-0000-000000000006')
           AND state = 'pending' AND payload IS NOT NULL) <> 3 THEN
        RAISE EXCEPTION 'Clear changed a batch outside the approved round';
    END IF;
END;
$$;

-- An old public commit stays unavailable for other rounds after private metadata is pruned.
DELETE FROM mafia_queue.round WHERE id = '00000000-0000-0000-0000-000000000001';
SET LOCAL ROLE fixture_publisher;
DO $$
BEGIN
    IF mafia_queue.record_bound_publication('00000000-0000-0000-0000-000000000007','ko','fixture-base-7',
                'v1-' || repeat('a',64),'fixture-next-7','v1-' || repeat('b',64),repeat('c',40),lpad('1',40,'d')) THEN
        RAISE EXCEPTION 'A retired release commit was reused';
    END IF;
END;
$$;
RESET ROLE;

ROLLBACK;
