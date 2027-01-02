BEGIN;

CREATE ROLE fixture_retention;
GRANT USAGE ON SCHEMA mafia_queue TO fixture_retention;
GRANT EXECUTE ON FUNCTION mafia_queue.run_queue_retention() TO fixture_retention;

DO $$
DECLARE
    receipt CONSTANT uuid := '00000001-0000-0000-0000-000000000001';
    game CONSTANT uuid := '00000002-0000-0000-0000-000000000001';
    safe_digest CONSTANT bytea := decode(repeat('ef',32),'hex');
    base CONSTANT text := 'v1-' || repeat('a',64);
    votes CONSTANT jsonb := '[{"kind":"vote_abstained","day":1,"actor":"agent-1","target":""}]';
BEGIN
    IF has_table_privilege('fixture_retention','mafia_queue.batch','SELECT')
       OR has_table_privilege('fixture_retention','mafia_queue.retention_state','UPDATE')
       OR has_function_privilege('fixture_retention',
           'mafia_queue.accept_batch(uuid,uuid,bytea,uuid,jsonb)', 'EXECUTE')
       OR has_function_privilege('fixture_retention',
           'mafia_queue.confirm_bound_publication(uuid,text,text,text,text)', 'EXECUTE') THEN
        RAISE EXCEPTION 'Retention role has excessive privileges';
    END IF;
    IF NOT mafia_queue.issue_consent(receipt,game,safe_digest,'ko','synthetic',base,base,'default') THEN
        RAISE EXCEPTION 'Synthetic consent could not be prepared';
    END IF;
    IF mafia_queue.accept_batch(receipt,game,safe_digest,receipt,votes) <> 'maintenance_required' THEN
        RAISE EXCEPTION 'New data was accepted without scheduled maintenance';
    END IF;
END;
$$;

SET LOCAL ROLE fixture_retention;
SELECT mafia_queue.run_queue_retention();
RESET ROLE;

DO $$
DECLARE
    candidate_round CONSTANT uuid := '00000003-0000-0000-0000-000000000001';
    safe_digest CONSTANT bytea := decode(repeat('ef',32),'hex');
    base CONSTANT text := 'v1-' || repeat('a',64);
    votes CONSTANT jsonb := '[{"kind":"vote_abstained","day":1,"actor":"agent-1","target":""}]';
    receipt uuid;
    game uuid;
    n integer;
BEGIN
    FOR n IN 1..5 LOOP
        receipt := ('00000001-0000-0000-0000-' || lpad(n::text,12,'0'))::uuid;
        game := ('00000002-0000-0000-0000-' || lpad(n::text,12,'0'))::uuid;
        IF NOT mafia_queue.issue_consent(receipt,game,safe_digest,'ko','synthetic',base,base,'default') THEN
            RAISE EXCEPTION 'Synthetic consent could not be issued';
        END IF;
        IF mafia_queue.accept_batch(receipt,game,safe_digest,receipt,votes) <> 'accepted' THEN
            RAISE EXCEPTION 'A current retention pass did not enable intake';
        END IF;
    END LOOP;

    UPDATE mafia_queue.retention_state SET last_sweep_at = clock_timestamp() - interval '3 hours';
    IF mafia_queue.accept_batch(receipt,game,safe_digest,receipt,votes) <> 'pending'
       OR mafia_queue.accept_batch(receipt,game,safe_digest,gen_random_uuid(),votes) <> 'maintenance_required' THEN
        RAISE EXCEPTION 'Stale maintenance should allow an existing receipt retry only';
    END IF;
    IF NOT mafia_queue.revoke_consent(receipt,game,safe_digest) THEN
        RAISE EXCEPTION 'Stale maintenance prevented immediate withdrawal';
    END IF;

    INSERT INTO mafia_queue.round (id,language,base_version,state,version,fingerprint)
        VALUES (candidate_round,'ko','synthetic','published','synthetic-next','v1-' || repeat('b',64));
    UPDATE mafia_queue.batch SET round_id = candidate_round
        WHERE id IN ('00000001-0000-0000-0000-000000000001','00000001-0000-0000-0000-000000000002');
    UPDATE mafia_queue.batch SET expires_at = CURRENT_TIMESTAMP - interval '1 second'
        WHERE id = '00000001-0000-0000-0000-000000000001';
    UPDATE mafia_queue.batch SET expires_at = CURRENT_TIMESTAMP - interval '8 days', state = 'consumed', payload = NULL
        WHERE id = '00000001-0000-0000-0000-000000000004';
    UPDATE mafia_queue.consent SET accepted_at = CURRENT_TIMESTAMP - interval '29 days'
        WHERE id = '00000001-0000-0000-0000-000000000004';
END;
$$;

SET LOCAL ROLE fixture_retention;
DO $$
BEGIN
    IF mafia_queue.run_queue_retention() <> 'swept' OR mafia_queue.run_queue_retention() <> 'swept' THEN
        RAISE EXCEPTION 'Scheduled retention is not idempotent';
    END IF;
END;
$$;
RESET ROLE;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM mafia_queue.batch
          WHERE id = '00000001-0000-0000-0000-000000000001' AND state = 'expired' AND payload IS NULL)
       OR NOT EXISTS (SELECT FROM mafia_queue.round
          WHERE id = '00000003-0000-0000-0000-000000000001' AND state = 'cancelled')
       OR (SELECT count(*) FROM mafia_queue.batch
          WHERE id IN ('00000001-0000-0000-0000-000000000002','00000001-0000-0000-0000-000000000003')
             AND state = 'pending' AND round_id IS NULL AND payload IS NOT NULL) <> 2
       OR EXISTS (SELECT FROM mafia_queue.batch WHERE id = '00000001-0000-0000-0000-000000000004')
       OR EXISTS (SELECT FROM mafia_queue.consent WHERE id = '00000001-0000-0000-0000-000000000004')
       OR NOT EXISTS (SELECT FROM mafia_queue.batch
          WHERE id = '00000001-0000-0000-0000-000000000005' AND state = 'withdrawn' AND payload IS NULL) THEN
        RAISE EXCEPTION 'Retention should erase only expired or withdrawn records and release valid companions';
    END IF;
END;
$$;

ROLLBACK;
