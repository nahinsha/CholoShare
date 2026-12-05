from pathlib import Path

import environ
from django.conf import settings
from django.db import migrations


INTEGRITY_SQL = r"""
ALTER TABLE emergency_completion_proposal
  ADD CONSTRAINT fk_ecp_membership
  FOREIGN KEY (pool_id, ride_request_id)
  REFERENCES pool_membership (pool_id, ride_request_id) ON DELETE RESTRICT;
ALTER TABLE emergency_completion_proposal
  ADD CONSTRAINT fk_ecp_pool_driver
  FOREIGN KEY (pool_id, driver_id)
  REFERENCES pool (id, driver_id) ON DELETE RESTRICT;

DO $$
DECLARE item record; definition text;
BEGIN
  FOR item IN
    SELECT con.oid, ns.nspname, tbl.relname, con.conname
      FROM pg_constraint con
      JOIN pg_class tbl ON tbl.oid = con.conrelid
      JOIN pg_namespace ns ON ns.oid = tbl.relnamespace
     WHERE con.contype = 'f' AND ns.nspname = 'public'
       AND tbl.relname IN ('emergency_completion_proposal', 'emergency_completion_proposal_action')
  LOOP
    definition := pg_get_constraintdef(item.oid);
    definition := regexp_replace(definition, ' ON DELETE (NO ACTION|CASCADE|SET NULL|SET DEFAULT|RESTRICT)', '', 'i');
    IF definition ~* ' DEFERRABLE' THEN
      definition := regexp_replace(definition, ' DEFERRABLE', ' ON DELETE RESTRICT DEFERRABLE', 'i');
    ELSE
      definition := definition || ' ON DELETE RESTRICT';
    END IF;
    EXECUTE format('ALTER TABLE %I.%I DROP CONSTRAINT %I', item.nspname, item.relname, item.conname);
    EXECUTE format('ALTER TABLE %I.%I ADD CONSTRAINT %I %s', item.nspname, item.relname, item.conname, definition);
  END LOOP;
END $$;

CREATE OR REPLACE FUNCTION stage2_ecp_projection_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'emergency completion proposal history is preserved';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'PENDING' OR NEW.closed_at IS NOT NULL OR NEW.closed_by_type IS NOT NULL
       OR NEW.closed_by_user_id IS NOT NULL OR NEW.close_reason_code IS NOT NULL THEN
      RAISE EXCEPTION 'proposal must begin pending';
    END IF;
    RETURN NEW;
  END IF;

  IF ROW(NEW.pool_id, NEW.ride_request_id, NEW.driver_id, NEW.proposed_at)
     IS DISTINCT FROM ROW(OLD.pool_id, OLD.ride_request_id, OLD.driver_id, OLD.proposed_at) THEN
    RAISE EXCEPTION 'proposal identity is immutable';
  END IF;
  IF OLD.status <> 'PENDING' THEN
    RAISE EXCEPTION 'closed proposal projection is immutable';
  END IF;
  IF NEW.status NOT IN ('CONFIRMED', 'WITHDRAWN', 'SYSTEM_CLOSED') THEN
    RAISE EXCEPTION 'pending proposal may only transition to a terminal status';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_ecp_projection_guard
  BEFORE INSERT OR UPDATE ON emergency_completion_proposal
  FOR EACH ROW EXECUTE FUNCTION stage2_ecp_projection_guard();

CREATE OR REPLACE FUNCTION stage2_ecpa_actor_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p emergency_completion_proposal%ROWTYPE; ride_passenger bigint; user_role varchar(10);
BEGIN
  IF TG_OP <> 'INSERT' THEN
    RAISE EXCEPTION 'proposal action history is append-only';
  END IF;
  SELECT * INTO p FROM emergency_completion_proposal WHERE id = NEW.proposal_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'proposal does not exist'; END IF;

  IF NEW.action_type IN ('PROPOSED', 'DRIVER_WITHDREW') THEN
    IF NEW.actor_type <> 'DRIVER' OR NEW.actor_user_id IS DISTINCT FROM p.driver_id THEN
      RAISE EXCEPTION 'driver action actor must be the proposal driver';
    END IF;
  ELSIF NEW.action_type = 'PASSENGER_CONFIRMED' THEN
    SELECT passenger_id INTO ride_passenger FROM ride_request WHERE id = p.ride_request_id;
    IF NEW.actor_type <> 'PASSENGER' OR NEW.actor_user_id IS DISTINCT FROM ride_passenger THEN
      RAISE EXCEPTION 'confirmation actor must be the ride passenger';
    END IF;
  ELSIF NEW.action_type = 'SYSTEM_CLOSED' THEN
    IF NEW.actor_type <> 'SYSTEM' OR NEW.actor_user_id IS NOT NULL
       OR NEW.reason_code <> 'RIDE_STATE_CHANGED' THEN
      RAISE EXCEPTION 'system closure actor or reason is invalid';
    END IF;
  END IF;

  IF NEW.actor_user_id IS NOT NULL THEN
    SELECT role INTO user_role FROM user_account WHERE id = NEW.actor_user_id;
    IF user_role IS DISTINCT FROM NEW.actor_type THEN
      RAISE EXCEPTION 'proposal action actor role mismatch';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_ecpa_actor_guard
  BEFORE INSERT OR UPDATE OR DELETE ON emergency_completion_proposal_action
  FOR EACH ROW EXECUTE FUNCTION stage2_ecpa_actor_guard();

CREATE OR REPLACE FUNCTION stage2_ecpa_no_truncate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'emergency completion proposal actions are append-only';
END $$;
CREATE TRIGGER trg_ecpa_no_truncate
  BEFORE TRUNCATE ON emergency_completion_proposal_action
  FOR EACH STATEMENT EXECUTE FUNCTION stage2_ecpa_no_truncate();
CREATE TRIGGER trg_ecp_no_truncate
  BEFORE TRUNCATE ON emergency_completion_proposal
  FOR EACH STATEMENT EXECUTE FUNCTION stage2_ecpa_no_truncate();

CREATE OR REPLACE FUNCTION stage2_ecp_consistency_check(target_proposal_id bigint) RETURNS void LANGUAGE plpgsql AS $$
DECLARE p emergency_completion_proposal%ROWTYPE; initial_count bigint; terminal_count bigint;
        initial_actor bigint; initial_sequence bigint; terminal_type varchar(20); terminal_actor_type varchar(9);
        terminal_actor bigint; terminal_reason varchar(32); terminal_created timestamptz;
        ride_status varchar(15); membership_closed timestamptz;
BEGIN
  SELECT * INTO p FROM emergency_completion_proposal WHERE id = target_proposal_id;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT COUNT(*) FILTER (WHERE action_type = 'PROPOSED'),
         COUNT(*) FILTER (WHERE action_type IN ('PASSENGER_CONFIRMED','DRIVER_WITHDREW','SYSTEM_CLOSED'))
    INTO initial_count, terminal_count
    FROM emergency_completion_proposal_action WHERE proposal_id = p.id;
  IF initial_count <> 1 THEN RAISE EXCEPTION 'proposal must have exactly one PROPOSED action'; END IF;
  SELECT actor_user_id, action_sequence INTO initial_actor, initial_sequence
    FROM emergency_completion_proposal_action
   WHERE proposal_id = p.id AND action_type = 'PROPOSED';
  IF initial_actor IS DISTINCT FROM p.driver_id OR initial_sequence <> 1 THEN
    RAISE EXCEPTION 'PROPOSED action does not match proposal driver or order';
  END IF;

  SELECT r.status, m.closed_at INTO ride_status, membership_closed
    FROM ride_request r JOIN pool_membership m
      ON m.ride_request_id = r.id AND m.pool_id = p.pool_id
   WHERE r.id = p.ride_request_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'proposal ride membership is missing'; END IF;

  IF p.status = 'PENDING' THEN
    IF terminal_count <> 0 OR p.closed_at IS NOT NULL OR p.closed_by_type IS NOT NULL
       OR p.closed_by_user_id IS NOT NULL OR p.close_reason_code IS NOT NULL
       OR ride_status <> 'INTERRUPTED' OR membership_closed IS NOT NULL THEN
      RAISE EXCEPTION 'pending proposal projection, history, or ride state is inconsistent';
    END IF;
    RETURN;
  END IF;
  IF terminal_count <> 1 THEN RAISE EXCEPTION 'closed proposal must have exactly one terminal action'; END IF;
  SELECT action_type, actor_type, actor_user_id, reason_code, created_at
    INTO terminal_type, terminal_actor_type, terminal_actor, terminal_reason, terminal_created
    FROM emergency_completion_proposal_action
   WHERE proposal_id = p.id
     AND action_type IN ('PASSENGER_CONFIRMED','DRIVER_WITHDREW','SYSTEM_CLOSED');

  IF p.closed_at IS DISTINCT FROM terminal_created THEN
    RAISE EXCEPTION 'proposal projection close time differs from terminal action';
  END IF;
  IF p.status = 'CONFIRMED' THEN
    IF terminal_type <> 'PASSENGER_CONFIRMED' OR p.closed_by_type <> 'PASSENGER'
       OR terminal_actor_type <> 'PASSENGER' OR p.closed_by_user_id IS DISTINCT FROM terminal_actor
       OR p.close_reason_code IS NOT NULL OR terminal_reason IS NOT NULL
       OR ride_status <> 'COMPLETED' OR membership_closed IS NULL THEN
      RAISE EXCEPTION 'confirmed proposal projection or ride state is inconsistent';
    END IF;
  ELSIF p.status = 'WITHDRAWN' THEN
    IF terminal_type <> 'DRIVER_WITHDREW' OR p.closed_by_type <> 'DRIVER'
       OR terminal_actor_type <> 'DRIVER' OR p.closed_by_user_id IS DISTINCT FROM terminal_actor
       OR p.close_reason_code IS NOT NULL OR terminal_reason IS NOT NULL THEN
      RAISE EXCEPTION 'withdrawn proposal projection is inconsistent';
    END IF;
  ELSIF p.status = 'SYSTEM_CLOSED' THEN
    IF terminal_type <> 'SYSTEM_CLOSED' OR p.closed_by_type <> 'SYSTEM'
       OR terminal_actor_type <> 'SYSTEM' OR terminal_actor IS NOT NULL
       OR p.closed_by_user_id IS NOT NULL OR p.close_reason_code <> 'RIDE_STATE_CHANGED'
       OR terminal_reason <> 'RIDE_STATE_CHANGED' OR ride_status = 'INTERRUPTED' THEN
      RAISE EXCEPTION 'system-closed proposal projection or ride state is inconsistent';
    END IF;
  END IF;
END $$;

CREATE OR REPLACE FUNCTION stage2_ecp_deferred_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_TABLE_NAME = 'emergency_completion_proposal' THEN
    PERFORM stage2_ecp_consistency_check(COALESCE(NEW.id, OLD.id));
  ELSE
    PERFORM stage2_ecp_consistency_check(COALESCE(NEW.proposal_id, OLD.proposal_id));
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_ecp_consistency
  AFTER INSERT OR UPDATE ON emergency_completion_proposal
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION stage2_ecp_deferred_check();
CREATE CONSTRAINT TRIGGER trg_ecpa_consistency
  AFTER INSERT ON emergency_completion_proposal_action
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION stage2_ecp_deferred_check();

CREATE OR REPLACE FUNCTION stage2_ecp_close_on_ride_state_change() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p record; next_sequence bigint; close_time timestamptz := statement_timestamp();
BEGIN
  IF OLD.status = 'INTERRUPTED' AND NEW.status <> 'INTERRUPTED' THEN
    FOR p IN SELECT id FROM emergency_completion_proposal
              WHERE ride_request_id = NEW.id AND status = 'PENDING'
              ORDER BY id FOR UPDATE
    LOOP
      UPDATE emergency_completion_proposal
         SET status = 'SYSTEM_CLOSED', closed_at = close_time,
             closed_by_type = 'SYSTEM', closed_by_user_id = NULL,
             close_reason_code = 'RIDE_STATE_CHANGED'
       WHERE id = p.id;
      SELECT COALESCE(MAX(action_sequence), 0) + 1 INTO next_sequence
        FROM emergency_completion_proposal_action WHERE proposal_id = p.id;
      INSERT INTO emergency_completion_proposal_action
        (proposal_id, action_sequence, action_type, actor_type, actor_user_id, reason_code, created_at)
      VALUES (p.id, next_sequence, 'SYSTEM_CLOSED', 'SYSTEM', NULL, 'RIDE_STATE_CHANGED', close_time);
    END LOOP;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_ecp_close_on_ride_state_change
  AFTER UPDATE OF status ON ride_request
  FOR EACH ROW EXECUTE FUNCTION stage2_ecp_close_on_ride_state_change();
"""


def grant_runtime_access(apps, schema_editor):
    env = environ.Env()
    env.read_env(Path(settings.PROJECT_ROOT) / '.env')
    app_role = schema_editor.connection.ops.quote_name(env('DB_APP_USER'))
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f'GRANT SELECT, INSERT, UPDATE ON TABLE emergency_completion_proposal TO {app_role}'
        )
        cursor.execute(
            f'REVOKE DELETE, TRUNCATE ON TABLE emergency_completion_proposal FROM {app_role}'
        )
        cursor.execute(
            f'GRANT SELECT, INSERT ON TABLE emergency_completion_proposal_action TO {app_role}'
        )
        cursor.execute(
            f'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE emergency_completion_proposal_action FROM {app_role}'
        )
        cursor.execute(
            f'GRANT USAGE, SELECT ON SEQUENCE emergency_completion_proposal_id_seq, '
            f'emergency_completion_proposal_action_id_seq TO {app_role}'
        )


def revoke_runtime_access(apps, schema_editor):
    env = environ.Env()
    env.read_env(Path(settings.PROJECT_ROOT) / '.env')
    app_role = schema_editor.connection.ops.quote_name(env('DB_APP_USER'))
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f'REVOKE ALL ON TABLE emergency_completion_proposal, '
            f'emergency_completion_proposal_action FROM {app_role}'
        )
        cursor.execute(
            f'REVOKE ALL ON SEQUENCE emergency_completion_proposal_id_seq, '
            f'emergency_completion_proposal_action_id_seq FROM {app_role}'
        )


class Migration(migrations.Migration):
    dependencies = [
        ('rides', '0002_remove_ridestatushistory_ck_h3_reason_and_more'),
        ('safety', '0002_emergency_completion_proposals'),
    ]

    operations = [
        migrations.RunSQL(
            INTEGRITY_SQL,
            reverse_sql=r"""
              DROP TRIGGER IF EXISTS trg_ecp_close_on_ride_state_change ON ride_request;
              DROP TRIGGER IF EXISTS trg_ecpa_consistency ON emergency_completion_proposal_action;
              DROP TRIGGER IF EXISTS trg_ecp_consistency ON emergency_completion_proposal;
              DROP TRIGGER IF EXISTS trg_ecp_no_truncate ON emergency_completion_proposal;
              DROP TRIGGER IF EXISTS trg_ecpa_no_truncate ON emergency_completion_proposal_action;
              DROP TRIGGER IF EXISTS trg_ecpa_actor_guard ON emergency_completion_proposal_action;
              DROP TRIGGER IF EXISTS trg_ecp_projection_guard ON emergency_completion_proposal;
              DROP FUNCTION IF EXISTS stage2_ecp_close_on_ride_state_change();
              DROP FUNCTION IF EXISTS stage2_ecp_deferred_check();
              DROP FUNCTION IF EXISTS stage2_ecp_consistency_check(bigint);
              DROP FUNCTION IF EXISTS stage2_ecpa_no_truncate();
              DROP FUNCTION IF EXISTS stage2_ecpa_actor_guard();
              DROP FUNCTION IF EXISTS stage2_ecp_projection_guard();
              ALTER TABLE emergency_completion_proposal DROP CONSTRAINT IF EXISTS fk_ecp_pool_driver;
              ALTER TABLE emergency_completion_proposal DROP CONSTRAINT IF EXISTS fk_ecp_membership;
            """,
        ),
        migrations.RunPython(grant_runtime_access, revoke_runtime_access),
    ]
