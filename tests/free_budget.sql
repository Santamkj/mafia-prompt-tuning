BEGIN;

DO $$
DECLARE
    start_day CONSTANT timestamptz := '2027-01-01 00:00:00+00';
    round_id CONSTANT uuid := '00000000-1111-0000-0000-000000000001';
    attempt uuid;
    minute_at timestamptz;
    i integer;
BEGIN
    IF mafia_queue.reserve_model_budget_at(round_id,round_id,'judge','fixture','cpu',2000,200,start_day) <> 'free_unverified'
       OR mafia_queue.reserve_runner_budget_at(round_id,round_id,60,start_day) <> 'free_unverified' THEN
        RAISE EXCEPTION 'Unset free usage policies must deny reservations';
    END IF;
    INSERT INTO mafia_queue.free_model (
        supplier,model,rpm,tpm,rpd,tpd,reset_zone,verified_until,hard_stop_verified,exclusive_project
    ) VALUES ('fixture','cpu',20,20000,1000,1000000,'UTC',start_day + interval '60 days',true,true);

    FOR i IN 1..12 LOOP
        attempt := lpad(i::text,32,'0')::uuid;
        minute_at := start_day + (greatest(i - 2, 0) * interval '65 seconds');
        IF mafia_queue.reserve_model_budget_at(attempt,round_id,'judge','fixture','cpu',2000,200,minute_at) <> 'reserved'
           THEN RAISE EXCEPTION 'Synthetic model reservation failed'; END IF;
        IF NOT mafia_queue.settle_model_budget(attempt,'used',1800) THEN
            RAISE EXCEPTION 'Synthetic reserved model usage could not settle';
        END IF;
        IF i = 2 AND mafia_queue.reserve_model_budget_at(round_id,round_id,'judge','fixture','cpu',
                2000,200,start_day + interval '2 seconds') <> 'minute_limit' THEN
            RAISE EXCEPTION 'The per-minute ceiling was not enforced';
        END IF;
    END LOOP;
    IF mafia_queue.reserve_model_budget_at(round_id,round_id,'judge','fixture','cpu',2000,200,
            start_day + interval '1 hour') <> 'daily_limit' THEN
        RAISE EXCEPTION 'The per-day ceiling was not enforced';
    END IF;
    IF mafia_queue.reserve_model_budget_at(round_id,round_id,'judge','fixture','cpu',2000,200,
            start_day + interval '1 day') <> 'reserved' THEN
        RAISE EXCEPTION 'The estimated daily usage did not reset';
    END IF;
    IF NOT mafia_queue.settle_model_budget(round_id,'payment_required') THEN
        RAISE EXCEPTION 'A provider payment requirement was not recorded';
    END IF;
    IF mafia_queue.reserve_model_budget_at(gen_random_uuid(),round_id,'judge','fixture','cpu',2000,200,
            start_day + interval '2 days') <> 'free_unverified' THEN
        RAISE EXCEPTION 'A provider requiring payment remained eligible';
    END IF;

    INSERT INTO mafia_queue.free_runner_policy (
        singleton,verified_at,verified_until,free_seconds_remaining,hard_stop_verified
    ) VALUES (true,start_day,start_day + interval '60 days',50000,true);
    FOR i IN 0..29 LOOP
        IF mafia_queue.reserve_runner_budget_at(gen_random_uuid(),round_id,720,
                start_day + i * interval '1 day') <> 'reserved' THEN
            RAISE EXCEPTION 'Synthetic runner reservation failed';
        END IF;
        IF i = 0 AND mafia_queue.reserve_runner_budget_at(gen_random_uuid(),round_id,60,start_day) <> 'daily_limit' THEN
            RAISE EXCEPTION 'The runner daily ceiling was not enforced';
        END IF;
    END LOOP;
    IF mafia_queue.reserve_runner_budget_at(gen_random_uuid(),round_id,60,
            start_day + interval '30 days') <> 'monthly_limit' THEN
        RAISE EXCEPTION 'The runner monthly ceiling was not enforced';
    END IF;
    IF mafia_queue.reserve_runner_budget_at(gen_random_uuid(),round_id,60,
            start_day + interval '1 month') <> 'reserved' THEN
        RAISE EXCEPTION 'The runner monthly limit did not reset';
    END IF;
END;
$$;

ROLLBACK;
