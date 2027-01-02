BEGIN;

CREATE ROLE fixture_rollback_reader;
GRANT USAGE ON SCHEMA mafia_queue TO fixture_rollback_reader;
GRANT EXECUTE ON FUNCTION mafia_queue.read_rollback_publication(uuid) TO fixture_rollback_reader;

INSERT INTO mafia_queue.round (id,language,base_version,state,version,fingerprint,release_parent,release_commit)
SELECT ('00110000-0000-0000-0000-' || lpad(i::text,12,'0'))::uuid,
       'ko', 'fixture-' || i,
       (ARRAY['published','cleared','cancelled','leased','cancelled'])[i],
       'fixture-' || i || '-vote1', 'v1-' || repeat('a',64),
       CASE WHEN i < 5 THEN repeat('b',40) END, CASE WHEN i < 5 THEN lpad(i::text,40,'c') END
FROM generate_series(1,5) AS i;

SET LOCAL ROLE fixture_rollback_reader;
DO $$
BEGIN
    IF (SELECT count(*) FROM generate_series(1,5) AS i
        CROSS JOIN LATERAL mafia_queue.read_rollback_publication(
            ('00110000-0000-0000-0000-' || lpad(i::text,12,'0'))::uuid)
       ) <> 3 THEN
        RAISE EXCEPTION 'Rollback may only read the exact previously bound publication';
    END IF;
    IF has_table_privilege(current_user,'mafia_queue.batch','SELECT')
       OR has_function_privilege(current_user,'mafia_queue.read_bound_publication(uuid)','EXECUTE')
       OR has_function_privilege(current_user,'mafia_queue.confirm_bound_publication(uuid,text,text,text,text)','EXECUTE')
       OR has_function_privilege(current_user,'mafia_queue.cancel_bound_publication(uuid,text)','EXECUTE') THEN
        RAISE EXCEPTION 'Rollback readers gained privileges beyond publication metadata';
    END IF;
END;
$$;
RESET ROLE;

ROLLBACK;
