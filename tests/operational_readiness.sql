BEGIN;

CREATE ROLE readiness_intake LOGIN;
CREATE ROLE readiness_retention LOGIN;
CREATE ROLE readiness_evaluation LOGIN;
CREATE ROLE readiness_publish LOGIN;
CREATE ROLE readiness_activation LOGIN;
CREATE ROLE readiness_rollback LOGIN;
CREATE ROLE readiness_missing LOGIN;
CREATE ROLE readiness_transitive NOLOGIN;
CREATE ROLE readiness_inherited LOGIN;
CREATE ROLE readiness_extra_publish LOGIN;

GRANT USAGE ON SCHEMA mafia_queue TO readiness_intake, readiness_retention, readiness_evaluation,
    readiness_publish, readiness_activation, readiness_rollback, readiness_missing, readiness_transitive,
    readiness_inherited, readiness_extra_publish;
GRANT EXECUTE ON FUNCTION mafia_queue.check_operational_role(text), mafia_queue.read_operational_identity()
    TO readiness_intake, readiness_retention, readiness_evaluation, readiness_publish, readiness_activation,
       readiness_rollback, readiness_missing, readiness_inherited, readiness_extra_publish;
GRANT EXECUTE ON FUNCTION mafia_queue.issue_consent(uuid,uuid,bytea,text,text,text,text,text),
    mafia_queue.accept_batch(uuid,uuid,bytea,uuid,jsonb), mafia_queue.revoke_consent(uuid,uuid,bytea)
    TO readiness_intake, readiness_inherited;
GRANT EXECUTE ON FUNCTION mafia_queue.run_queue_retention() TO readiness_retention, readiness_extra_publish;
GRANT EXECUTE ON FUNCTION mafia_queue.lease_quality_round(uuid,text,text,text,text,text[]),
    mafia_queue.read_quality_candidate_round(uuid),
    mafia_queue.approve_quality_candidate(uuid,text,text,text,text,text,text,text) TO readiness_evaluation;
GRANT EXECUTE ON FUNCTION mafia_queue.read_quality_release(uuid,boolean),
    mafia_queue.record_bound_publication(uuid,text,text,text,text,text,text,text)
    TO readiness_publish, readiness_extra_publish;
GRANT EXECUTE ON FUNCTION mafia_queue.read_bound_publication(uuid),
    mafia_queue.confirm_bound_publication(uuid,text,text,text,text) TO readiness_activation;
GRANT EXECUTE ON FUNCTION mafia_queue.read_rollback_publication(uuid), mafia_queue.read_bound_rollback(uuid),
    mafia_queue.fence_bound_rollback(uuid,text,text) TO readiness_rollback;
GRANT SELECT (id) ON mafia_queue.batch TO readiness_transitive;
GRANT readiness_transitive TO readiness_inherited WITH INHERIT FALSE;

SET SESSION AUTHORIZATION readiness_intake;
DO $$
BEGIN
    IF mafia_queue.check_operational_role('intake') <> 'ready'
       OR EXISTS (SELECT FROM mafia_queue.read_operational_identity() WHERE retention_current) THEN
        RAISE EXCEPTION 'A restricted intake login or its cold maintenance status was misclassified';
    END IF;
END;
$$;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION readiness_retention;
DO $$
BEGIN
    IF mafia_queue.check_operational_role('retention') <> 'ready'
       OR mafia_queue.run_queue_retention() <> 'swept' THEN
        RAISE EXCEPTION 'The restricted retention login was misclassified';
    END IF;
    IF NOT EXISTS (SELECT FROM mafia_queue.read_operational_identity() WHERE retention_current) THEN
        RAISE EXCEPTION 'The maintenance success was not visible to the readiness probe';
    END IF;
END;
$$;
RESET SESSION AUTHORIZATION;

SET SESSION AUTHORIZATION readiness_evaluation;
DO $$
BEGIN
    IF mafia_queue.check_operational_role('evaluation') <> 'ready' THEN
        RAISE EXCEPTION 'The restricted evaluation login was misclassified';
    END IF;
END;
$$;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION readiness_publish;
DO $$
BEGIN
    IF mafia_queue.check_operational_role('publish') <> 'ready' THEN
        RAISE EXCEPTION 'The restricted publication login was misclassified';
    END IF;
END;
$$;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION readiness_activation;
DO $$
BEGIN
    IF mafia_queue.check_operational_role('activation') <> 'ready' THEN
        RAISE EXCEPTION 'The restricted activation login was misclassified';
    END IF;
END;
$$;
RESET SESSION AUTHORIZATION;
SET SESSION AUTHORIZATION readiness_rollback;
DO $$
BEGIN
    IF mafia_queue.check_operational_role('rollback') <> 'ready' THEN
        RAISE EXCEPTION 'The restricted rollback login was misclassified';
    END IF;
END;
$$;
RESET SESSION AUTHORIZATION;

SET SESSION AUTHORIZATION readiness_missing;
DO $$
BEGIN
    IF mafia_queue.check_operational_role('intake') <> 'insufficient_privileges' THEN
        RAISE EXCEPTION 'An intake login missing restricted grants was accepted';
    END IF;
END;
$$;
RESET SESSION AUTHORIZATION;

SET SESSION AUTHORIZATION readiness_inherited;
DO $$
BEGIN
    IF has_any_column_privilege('mafia_queue.batch','SELECT')
       OR mafia_queue.check_operational_role('intake') <> 'excess_privileges' THEN
        RAISE EXCEPTION 'A role reachable through SET ROLE can read queue records';
    END IF;
END;
$$;
RESET SESSION AUTHORIZATION;

SET SESSION AUTHORIZATION readiness_extra_publish;
DO $$
BEGIN
    IF mafia_queue.check_operational_role('publish') <> 'excess_privileges' THEN
        RAISE EXCEPTION 'A publication role with maintenance access was accepted';
    END IF;
END;
$$;
RESET SESSION AUTHORIZATION;

ROLLBACK;
