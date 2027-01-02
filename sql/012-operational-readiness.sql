BEGIN;

CREATE TABLE mafia_queue.operational_identity (
    singleton boolean PRIMARY KEY CHECK (singleton),
    instance_id uuid NOT NULL DEFAULT gen_random_uuid()
);
INSERT INTO mafia_queue.operational_identity (singleton) VALUES (true);
REVOKE ALL ON TABLE mafia_queue.operational_identity FROM PUBLIC;

CREATE FUNCTION mafia_queue.read_operational_identity()
RETURNS TABLE (instance_id uuid, retention_current boolean)
LANGUAGE sql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT o.instance_id, EXISTS (
        SELECT FROM mafia_queue.retention_state
        WHERE singleton AND last_sweep_at > clock_timestamp() - interval '2 hours'
    )
    FROM mafia_queue.operational_identity AS o WHERE o.singleton;
$$;

-- Run as the task's actual login. Inspect only its effective privileges and
-- any additional roles it can reach, including through non-inherited membership.
CREATE FUNCTION mafia_queue.check_operational_role(p_stage text) RETURNS text
LANGUAGE plpgsql SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    stage_functions text[];
    required_functions oid[];
BEGIN
    stage_functions := CASE p_stage
        WHEN 'intake' THEN ARRAY[
            'issue_consent(uuid,uuid,bytea,text,text,text,text,text)',
            'accept_batch(uuid,uuid,bytea,uuid,jsonb)', 'revoke_consent(uuid,uuid,bytea)'
        ]
        WHEN 'retention' THEN ARRAY['run_queue_retention()']
        WHEN 'evaluation' THEN ARRAY[
            'lease_quality_round(uuid,text,text,text,text,text[])', 'read_quality_candidate_round(uuid)',
            'approve_quality_candidate(uuid,text,text,text,text,text,text,text)'
        ]
        WHEN 'publish' THEN ARRAY[
            'read_quality_release(uuid,boolean)', 'record_bound_publication(uuid,text,text,text,text,text,text,text)'
        ]
        WHEN 'activation' THEN ARRAY[
            'read_bound_publication(uuid)', 'confirm_bound_publication(uuid,text,text,text,text)'
        ]
        WHEN 'rollback' THEN ARRAY[
            'read_rollback_publication(uuid)', 'read_bound_rollback(uuid)', 'fence_bound_rollback(uuid,text,text)'
        ]
    END;
    IF stage_functions IS NULL THEN RETURN 'unknown_stage'; END IF;

    SELECT array_agg(to_regprocedure('mafia_queue.' || signature)::oid) INTO required_functions
    FROM unnest(stage_functions || ARRAY['check_operational_role(text)', 'read_operational_identity()']) AS signature;
    IF array_position(required_functions, NULL) IS NOT NULL THEN RETURN 'schema_incomplete'; END IF;
    IF NOT has_schema_privilege('mafia_queue', 'USAGE') OR EXISTS (
        SELECT FROM unnest(required_functions) AS required WHERE NOT has_function_privilege(required, 'EXECUTE')
    ) THEN
        RETURN 'insufficient_privileges';
    END IF;

    IF current_user <> session_user OR EXISTS (
        SELECT FROM pg_roles AS actor
        WHERE pg_has_role(current_user, actor.oid, 'MEMBER')
          AND (actor.rolsuper OR actor.rolcreaterole OR actor.rolcreatedb OR actor.rolbypassrls OR actor.rolreplication
            OR has_schema_privilege(actor.oid, 'mafia_queue', 'CREATE')
            OR EXISTS (
                SELECT FROM pg_class AS relation JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'mafia_queue' AND CASE
                  WHEN relation.relkind IN ('r', 'p', 'v', 'm', 'f') THEN
                    has_table_privilege(actor.oid, relation.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                    OR has_any_column_privilege(actor.oid, relation.oid, 'SELECT,INSERT,UPDATE,REFERENCES')
                  WHEN relation.relkind = 'S' THEN has_sequence_privilege(actor.oid, relation.oid, 'USAGE,SELECT,UPDATE')
                  ELSE false
                END
            )
            OR EXISTS (
                SELECT FROM pg_proc AS fn JOIN pg_namespace AS namespace ON namespace.oid = fn.pronamespace
                WHERE namespace.nspname = 'mafia_queue' AND fn.oid <> ALL(required_functions)
                  AND has_function_privilege(actor.oid, fn.oid, 'EXECUTE')
            )
          )
    ) THEN
        RETURN 'excess_privileges';
    END IF;
    RETURN 'ready';
END;
$$;

REVOKE ALL ON FUNCTION mafia_queue.read_operational_identity() FROM PUBLIC;
REVOKE ALL ON FUNCTION mafia_queue.check_operational_role(text) FROM PUBLIC;

COMMIT;
