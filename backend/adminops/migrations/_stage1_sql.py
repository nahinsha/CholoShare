STAGE1_SQL = r"""
ALTER TABLE pool
  ADD CONSTRAINT fk_pool_vehicle_driver
  FOREIGN KEY (vehicle_id, driver_id) REFERENCES vehicle (id, driver_id) ON DELETE RESTRICT;
ALTER TABLE pool_membership
  ADD CONSTRAINT fk_membership_pool_paid_driver
  FOREIGN KEY (pool_id, paid_by_driver_id) REFERENCES pool (id, driver_id) ON DELETE RESTRICT;
ALTER TABLE emergency_report
  ADD CONSTRAINT fk_emergency_pool_reporter
  FOREIGN KEY (pool_id, reported_by_id) REFERENCES pool (id, driver_id) ON DELETE RESTRICT;
ALTER TABLE emergency_report_ride
  ADD CONSTRAINT fk_emergency_ride_report_pool
  FOREIGN KEY (emergency_report_id, pool_id) REFERENCES emergency_report (id, pool_id) ON DELETE RESTRICT;
ALTER TABLE emergency_report_ride
  ADD CONSTRAINT fk_emergency_ride_membership
  FOREIGN KEY (pool_id, ride_request_id) REFERENCES pool_membership (pool_id, ride_request_id) ON DELETE RESTRICT;
ALTER TABLE driver_complaint
  ADD CONSTRAINT fk_complaint_pool_ride
  FOREIGN KEY (pool_id, ride_request_id) REFERENCES pool_membership (pool_id, ride_request_id) ON DELETE RESTRICT;
ALTER TABLE driver_complaint
  ADD CONSTRAINT fk_complaint_pool_driver
  FOREIGN KEY (pool_id, driver_id) REFERENCES pool (id, driver_id) ON DELETE RESTRICT;
ALTER TABLE driver_complaint
  ADD CONSTRAINT fk_complaint_ride_passenger
  FOREIGN KEY (ride_request_id, complainant_id) REFERENCES ride_request (id, passenger_id) ON DELETE RESTRICT;
ALTER TABLE notification
  ADD CONSTRAINT fk_notification_membership
  FOREIGN KEY (pool_id, ride_request_id) REFERENCES pool_membership (pool_id, ride_request_id) ON DELETE RESTRICT;

"""

RESTRICT_FK_SQL = r"""
DO $$
DECLARE item record; definition text;
BEGIN
  FOR item IN
    SELECT con.oid, ns.nspname, tbl.relname, con.conname
      FROM pg_constraint con
      JOIN pg_class tbl ON tbl.oid = con.conrelid
      JOIN pg_namespace ns ON ns.oid = tbl.relnamespace
     WHERE con.contype = 'f' AND ns.nspname = 'public'
       AND tbl.relname IN ('user_account', 'driver_profile', 'gender_change_history', 'otp_challenge',
         'vehicle', 'ride_request', 'pool', 'pool_membership', 'ride_status_history',
         'emergency_report', 'emergency_report_ride', 'driver_complaint', 'complaint_note',
         'notification', 'admin_audit_log', 'security_event')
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
"""

TRIGGER_SQL = r"""
CREATE OR REPLACE FUNCTION stage1_t1_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_TABLE_NAME = 'user_account' THEN
    IF NEW.role IS DISTINCT FROM OLD.role THEN RAISE EXCEPTION 'user role is immutable'; END IF;
  ELSIF TG_TABLE_NAME = 'vehicle' THEN
    IF NEW.driver_id IS DISTINCT FROM OLD.driver_id THEN RAISE EXCEPTION 'vehicle ownership is immutable'; END IF;
  ELSIF TG_TABLE_NAME = 'ride_request' THEN
    IF ROW(NEW.passenger_id, NEW.seats, NEW.pickup_zone, NEW.destination_zone,
           NEW.distance_m, NEW.vehicle_preference, NEW.ac_preference, NEW.pool_preference,
           NEW.payment_method, NEW.share_phone, NEW.requested_at)
       IS DISTINCT FROM
       ROW(OLD.passenger_id, OLD.seats, OLD.pickup_zone, OLD.destination_zone,
           OLD.distance_m, OLD.vehicle_preference, OLD.ac_preference, OLD.pool_preference,
           OLD.payment_method, OLD.share_phone, OLD.requested_at) THEN
      RAISE EXCEPTION 'ride request immutable fields cannot change';
    END IF;
    IF ROW(NEW.pickup_lat, NEW.pickup_lng, NEW.dest_lat, NEW.dest_lng,
           NEW.pickup_address, NEW.destination_address)
       IS DISTINCT FROM
       ROW(OLD.pickup_lat, OLD.pickup_lng, OLD.dest_lat, OLD.dest_lng,
           OLD.pickup_address, OLD.destination_address) THEN
      IF OLD.locations_cleared_at IS NOT NULL OR NEW.locations_cleared_at IS NULL
         OR NEW.ended_at IS NULL
         OR ROW(NEW.pickup_lat, NEW.pickup_lng, NEW.dest_lat, NEW.dest_lng,
                NEW.pickup_address, NEW.destination_address)
            IS DISTINCT FROM ROW(NULL, NULL, NULL, NULL, NULL, NULL) THEN
        RAISE EXCEPTION 'ride locations may only be cleared once after ride end';
      END IF;
    END IF;
    IF OLD.locations_cleared_at IS NOT NULL AND NEW.locations_cleared_at IS DISTINCT FROM OLD.locations_cleared_at THEN
      RAISE EXCEPTION 'location clear timestamp is immutable';
    END IF;
  ELSIF TG_TABLE_NAME = 'pool' THEN
    IF ROW(NEW.vehicle_id, NEW.driver_id, NEW.capacity_snapshot, NEW.female_only, NEW.created_at)
       IS DISTINCT FROM ROW(OLD.vehicle_id, OLD.driver_id, OLD.capacity_snapshot, OLD.female_only, OLD.created_at) THEN
      RAISE EXCEPTION 'pool ownership and creation fields are immutable';
    END IF;
  ELSIF TG_TABLE_NAME = 'pool_membership' THEN
    IF ROW(NEW.pool_id, NEW.ride_request_id, NEW.seats, NEW.joined_at)
       IS DISTINCT FROM ROW(OLD.pool_id, OLD.ride_request_id, OLD.seats, OLD.joined_at) THEN
      RAISE EXCEPTION 'membership identity fields are immutable';
    END IF;
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER trg_t1_user BEFORE UPDATE ON user_account FOR EACH ROW EXECUTE FUNCTION stage1_t1_immutable();
CREATE TRIGGER trg_t1_vehicle BEFORE UPDATE ON vehicle FOR EACH ROW EXECUTE FUNCTION stage1_t1_immutable();
CREATE TRIGGER trg_t1_ride BEFORE UPDATE ON ride_request FOR EACH ROW EXECUTE FUNCTION stage1_t1_immutable();
CREATE TRIGGER trg_t1_pool BEFORE UPDATE ON pool FOR EACH ROW EXECUTE FUNCTION stage1_t1_immutable();
CREATE TRIGGER trg_t1_membership BEFORE UPDATE ON pool_membership FOR EACH ROW EXECUTE FUNCTION stage1_t1_immutable();

CREATE OR REPLACE FUNCTION stage1_t2_terminal() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_TABLE_NAME = 'ride_request' THEN
    IF OLD.status IN ('COMPLETED', 'CANCELLED') AND NEW.status IS DISTINCT FROM OLD.status THEN
      RAISE EXCEPTION 'terminal ride status cannot change';
    END IF;
  ELSIF TG_TABLE_NAME = 'pool' THEN
    IF OLD.status IN ('UNASSIGNED', 'CANCELLED', 'COMPLETED') AND NEW.status IS DISTINCT FROM OLD.status THEN
      RAISE EXCEPTION 'terminal pool status cannot change';
    END IF;
  ELSIF TG_TABLE_NAME = 'pool_membership' THEN
    IF OLD.closed_at IS NOT NULL AND NEW.closed_at IS NULL THEN RAISE EXCEPTION 'closed membership cannot reopen'; END IF;
    IF OLD.payment_status = 'PAID' AND NEW.payment_status <> 'PAID' THEN RAISE EXCEPTION 'PAID membership cannot become UNPAID'; END IF;
  ELSIF TG_TABLE_NAME = 'driver_complaint' THEN
    IF OLD.status = 'RESOLVED' AND (
       ROW(NEW.status, NEW.decision, NEW.decided_at, NEW.decided_by_id, NEW.decision_note)
       IS DISTINCT FROM ROW(OLD.status, OLD.decision, OLD.decided_at, OLD.decided_by_id, OLD.decision_note)) THEN
      RAISE EXCEPTION 'resolved complaint decision is immutable';
    END IF;
    IF NOT ((OLD.status = 'OPEN' AND NEW.status IN ('OPEN', 'UNDER_REVIEW', 'RESOLVED'))
         OR (OLD.status = 'UNDER_REVIEW' AND NEW.status IN ('UNDER_REVIEW', 'RESOLVED'))
         OR (OLD.status = 'RESOLVED' AND NEW.status = 'RESOLVED')) THEN
      RAISE EXCEPTION 'invalid complaint status transition';
    END IF;
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER trg_t2_ride BEFORE UPDATE OF status ON ride_request FOR EACH ROW EXECUTE FUNCTION stage1_t2_terminal();
CREATE TRIGGER trg_t2_pool BEFORE UPDATE OF status ON pool FOR EACH ROW EXECUTE FUNCTION stage1_t2_terminal();
CREATE TRIGGER trg_t2_membership BEFORE UPDATE ON pool_membership FOR EACH ROW EXECUTE FUNCTION stage1_t2_terminal();
CREATE TRIGGER trg_t2_complaint BEFORE UPDATE OF status, decision, decided_at, decided_by_id, decision_note ON driver_complaint FOR EACH ROW EXECUTE FUNCTION stage1_t2_terminal();

CREATE OR REPLACE FUNCTION stage1_t3_check_pool(target_id bigint) RETURNS void LANGUAGE plpgsql AS $$
DECLARE p_status varchar(15); p_taken smallint; active_seats bigint; active_count bigint;
BEGIN
  SELECT status, seats_taken INTO p_status, p_taken FROM pool WHERE id = target_id;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT COALESCE(SUM(seats), 0), COUNT(*) INTO active_seats, active_count
    FROM pool_membership WHERE pool_id = target_id AND closed_at IS NULL;
  IF p_taken <> active_seats THEN RAISE EXCEPTION 'pool seats_taken must equal active membership seats'; END IF;
  IF p_status IN ('UNASSIGNED', 'CANCELLED', 'COMPLETED') AND active_count <> 0 THEN
    RAISE EXCEPTION 'terminal pool cannot have active memberships';
  END IF;
  IF p_status NOT IN ('UNASSIGNED', 'CANCELLED', 'COMPLETED') AND active_count = 0 THEN
    RAISE EXCEPTION 'non-terminal pool must have an active membership';
  END IF;
END $$;

CREATE OR REPLACE FUNCTION stage1_t3_pool_trigger() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM stage1_t3_check_pool(COALESCE(NEW.id, OLD.id));
  RETURN NULL;
END $$;
CREATE OR REPLACE FUNCTION stage1_t3_membership_trigger() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM stage1_t3_check_pool(COALESCE(NEW.pool_id, OLD.pool_id));
  IF TG_OP = 'UPDATE' AND OLD.pool_id IS DISTINCT FROM NEW.pool_id THEN
    PERFORM stage1_t3_check_pool(OLD.pool_id);
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_t3_pool AFTER INSERT OR UPDATE ON pool DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION stage1_t3_pool_trigger();
CREATE CONSTRAINT TRIGGER trg_t3_membership AFTER INSERT OR UPDATE OR DELETE ON pool_membership DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION stage1_t3_membership_trigger();

CREATE OR REPLACE FUNCTION stage1_t4_history_pairing() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE old_value varchar(15);
BEGIN
  IF TG_OP = 'INSERT' THEN old_value := NULL; ELSE
    IF NEW.status IS NOT DISTINCT FROM OLD.status THEN RETURN NULL; END IF;
    old_value := OLD.status;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM ride_status_history h
     WHERE h.ride_request_id = NEW.id AND h.from_status IS NOT DISTINCT FROM old_value
       AND h.to_status = NEW.status AND h.txid = txid_current()
  ) THEN RAISE EXCEPTION 'ride status change lacks same-transaction ride_status_history row'; END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_t4_history_pairing AFTER INSERT OR UPDATE ON ride_request DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION stage1_t4_history_pairing();

CREATE OR REPLACE FUNCTION stage1_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END $$;
CREATE TRIGGER trg_t5_audit_update_delete BEFORE UPDATE OR DELETE ON admin_audit_log FOR EACH ROW EXECUTE FUNCTION stage1_append_only();
CREATE TRIGGER trg_t5_history_update_delete BEFORE UPDATE OR DELETE ON ride_status_history FOR EACH ROW EXECUTE FUNCTION stage1_append_only();
CREATE TRIGGER trg_t5_audit_truncate BEFORE TRUNCATE ON admin_audit_log FOR EACH STATEMENT EXECUTE FUNCTION stage1_append_only();
CREATE TRIGGER trg_t5_history_truncate BEFORE TRUNCATE ON ride_status_history FOR EACH STATEMENT EXECUTE FUNCTION stage1_append_only();

CREATE OR REPLACE FUNCTION stage1_t6_security_event_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.last_seen_at > statement_timestamp() - interval '90 days' THEN
      RAISE EXCEPTION 'security_event rows are retained for 90 days after last_seen_at';
    END IF;
    RETURN OLD;
  END IF;
  IF ROW(NEW.ip, NEW.endpoint, NEW.method, NEW.event_type, NEW.user_id, NEW.status_code,
         NEW.minute_bucket, NEW.first_seen_at)
     IS DISTINCT FROM ROW(OLD.ip, OLD.endpoint, OLD.method, OLD.event_type, OLD.user_id, OLD.status_code,
         OLD.minute_bucket, OLD.first_seen_at) THEN
    RAISE EXCEPTION 'security_event identity and first-event fields are immutable';
  END IF;
  IF NEW.last_seen_at < OLD.last_seen_at THEN RAISE EXCEPTION 'last_seen_at cannot move backwards'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_t6_security_event BEFORE UPDATE OR DELETE ON security_event FOR EACH ROW EXECUTE FUNCTION stage1_t6_security_event_guard();

CREATE OR REPLACE FUNCTION stage1_t7_notification_retention() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.created_at > statement_timestamp() - interval '30 days' THEN
    RAISE EXCEPTION 'notification rows are retained for 30 days';
  END IF;
  RETURN OLD;
END $$;
CREATE TRIGGER trg_t7_notification_delete BEFORE DELETE ON notification FOR EACH ROW EXECUTE FUNCTION stage1_t7_notification_retention();

CREATE OR REPLACE FUNCTION stage1_t8_fare_update_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p_status varchar(15);
BEGIN
  IF ROW(NEW.subtotal_poisha, NEW.discount_poisha, NEW.final_poisha)
     IS DISTINCT FROM ROW(OLD.subtotal_poisha, OLD.discount_poisha, OLD.final_poisha) THEN
    SELECT status INTO p_status FROM pool WHERE id = NEW.pool_id;
    IF p_status <> 'OPEN' THEN RAISE EXCEPTION 'membership fare cannot change after pool leaves OPEN'; END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_t8_fare_guard BEFORE UPDATE ON pool_membership FOR EACH ROW EXECUTE FUNCTION stage1_t8_fare_update_guard();

CREATE OR REPLACE FUNCTION stage1_t9_paid_completed_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ride_status varchar(15);
BEGIN
  IF NEW.payment_status = 'PAID' THEN
    SELECT status INTO ride_status FROM ride_request WHERE id = NEW.ride_request_id;
    IF ride_status <> 'COMPLETED' THEN RAISE EXCEPTION 'PAID is allowed only after ride completion'; END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_t9_paid_guard BEFORE INSERT OR UPDATE OF payment_status ON pool_membership FOR EACH ROW EXECUTE FUNCTION stage1_t9_paid_completed_guard();

CREATE OR REPLACE FUNCTION stage1_t10_role_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE account_role varchar(10);
BEGIN
  IF TG_TABLE_NAME = 'driver_profile' THEN
    SELECT role INTO account_role FROM user_account WHERE id = NEW.user_id;
    IF account_role <> 'DRIVER' THEN RAISE EXCEPTION 'driver_profile.user must have DRIVER role'; END IF;
  ELSIF TG_TABLE_NAME = 'vehicle' THEN
    SELECT role INTO account_role FROM user_account WHERE id = NEW.driver_id;
    IF account_role <> 'DRIVER' THEN RAISE EXCEPTION 'vehicle.driver must have DRIVER role'; END IF;
  ELSIF TG_TABLE_NAME = 'ride_request' THEN
    SELECT role INTO account_role FROM user_account WHERE id = NEW.passenger_id;
    IF account_role <> 'PASSENGER' THEN RAISE EXCEPTION 'ride_request.passenger must have PASSENGER role'; END IF;
  ELSIF TG_TABLE_NAME = 'pool' THEN
    IF NEW.closed_by_user_id IS NOT NULL THEN
      SELECT role INTO account_role FROM user_account WHERE id = NEW.closed_by_user_id;
      IF account_role <> NEW.closed_by_type THEN RAISE EXCEPTION 'pool closer role must match closed_by_type'; END IF;
    END IF;
  ELSIF TG_TABLE_NAME = 'emergency_report' THEN
    IF NEW.resolved_by_id IS NOT NULL THEN
      SELECT role INTO account_role FROM user_account WHERE id = NEW.resolved_by_id;
      IF account_role <> 'ADMIN' THEN RAISE EXCEPTION 'emergency resolver must have ADMIN role'; END IF;
    END IF;
  ELSIF TG_TABLE_NAME = 'driver_complaint' THEN
    IF NEW.decided_by_id IS NOT NULL THEN
      SELECT role INTO account_role FROM user_account WHERE id = NEW.decided_by_id;
      IF account_role <> 'ADMIN' THEN RAISE EXCEPTION 'complaint decision maker must have ADMIN role'; END IF;
    END IF;
  ELSIF TG_TABLE_NAME = 'complaint_note' THEN
    SELECT role INTO account_role FROM user_account WHERE id = NEW.admin_id;
    IF account_role <> 'ADMIN' THEN RAISE EXCEPTION 'complaint note author must have ADMIN role'; END IF;
  ELSIF TG_TABLE_NAME = 'admin_audit_log' THEN
    SELECT role INTO account_role FROM user_account WHERE id = NEW.admin_id;
    IF account_role <> 'ADMIN' THEN RAISE EXCEPTION 'audit actor must have ADMIN role'; END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_t10_driver_profile BEFORE INSERT OR UPDATE ON driver_profile FOR EACH ROW EXECUTE FUNCTION stage1_t10_role_guard();
CREATE TRIGGER trg_t10_vehicle BEFORE INSERT OR UPDATE ON vehicle FOR EACH ROW EXECUTE FUNCTION stage1_t10_role_guard();
CREATE TRIGGER trg_t10_ride BEFORE INSERT OR UPDATE ON ride_request FOR EACH ROW EXECUTE FUNCTION stage1_t10_role_guard();
CREATE TRIGGER trg_t10_pool BEFORE INSERT OR UPDATE ON pool FOR EACH ROW EXECUTE FUNCTION stage1_t10_role_guard();
CREATE TRIGGER trg_t10_emergency BEFORE INSERT OR UPDATE ON emergency_report FOR EACH ROW EXECUTE FUNCTION stage1_t10_role_guard();
CREATE TRIGGER trg_t10_complaint BEFORE INSERT OR UPDATE ON driver_complaint FOR EACH ROW EXECUTE FUNCTION stage1_t10_role_guard();
CREATE TRIGGER trg_t10_note BEFORE INSERT OR UPDATE ON complaint_note FOR EACH ROW EXECUTE FUNCTION stage1_t10_role_guard();
CREATE TRIGGER trg_t10_audit BEFORE INSERT OR UPDATE ON admin_audit_log FOR EACH ROW EXECUTE FUNCTION stage1_t10_role_guard();

CREATE OR REPLACE FUNCTION stage1_t11_gender_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE passenger_gender varchar(6);
BEGIN
  IF TG_TABLE_NAME = 'ride_request' THEN
    IF NEW.pool_preference = 'FEMALE_ONLY' THEN
      SELECT gender INTO passenger_gender FROM user_account WHERE id = NEW.passenger_id;
      IF passenger_gender IS DISTINCT FROM 'FEMALE' THEN RAISE EXCEPTION 'FEMALE_ONLY preference requires a female passenger'; END IF;
    END IF;
  ELSE
    SELECT u.gender INTO passenger_gender FROM ride_request r JOIN user_account u ON u.id = r.passenger_id WHERE r.id = NEW.ride_request_id;
    IF EXISTS (SELECT 1 FROM pool p WHERE p.id = NEW.pool_id AND p.female_only) AND passenger_gender IS DISTINCT FROM 'FEMALE' THEN
      RAISE EXCEPTION 'female-only pool accepts only female passengers';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_t11_ride_preference BEFORE INSERT OR UPDATE OF pool_preference, passenger_id ON ride_request FOR EACH ROW EXECUTE FUNCTION stage1_t11_gender_guard();
CREATE TRIGGER trg_t11_membership BEFORE INSERT OR UPDATE OF pool_id, ride_request_id ON pool_membership FOR EACH ROW EXECUTE FUNCTION stage1_t11_gender_guard();

CREATE OR REPLACE FUNCTION stage1_t12_emergency_link_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pool_membership m JOIN ride_request r ON r.id = m.ride_request_id
     WHERE m.pool_id = NEW.pool_id AND m.ride_request_id = NEW.ride_request_id
       AND m.closed_at IS NULL AND r.status = 'INTERRUPTED'
  ) THEN RAISE EXCEPTION 'emergency link requires an interrupted active pool membership'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_t12_emergency_link BEFORE INSERT OR UPDATE ON emergency_report_ride FOR EACH ROW EXECUTE FUNCTION stage1_t12_emergency_link_guard();

CREATE OR REPLACE FUNCTION stage1_t13_membership_close_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ride_status varchar(15); pool_status varchar(15);
BEGIN
  IF NEW.closed_at IS NULL THEN RETURN NULL; END IF;
  SELECT status INTO ride_status FROM ride_request WHERE id = NEW.ride_request_id;
  SELECT status INTO pool_status FROM pool WHERE id = NEW.pool_id;
  IF NEW.close_reason = 'COMPLETED' AND ride_status <> 'COMPLETED' THEN RAISE EXCEPTION 'COMPLETED membership requires a COMPLETED ride'; END IF;
  IF NEW.close_reason = 'CANCELLED' AND ride_status <> 'CANCELLED' THEN RAISE EXCEPTION 'CANCELLED membership requires a CANCELLED ride'; END IF;
  IF NEW.close_reason = 'UNASSIGNED' AND pool_status <> 'UNASSIGNED' THEN RAISE EXCEPTION 'UNASSIGNED membership requires an UNASSIGNED pool'; END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_t13_membership_close AFTER INSERT OR UPDATE ON pool_membership DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION stage1_t13_membership_close_guard();

CREATE OR REPLACE FUNCTION stage1_t14_notification_owner() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE expected_user bigint;
BEGIN
  IF NEW.type IN ('DRIVER_NEW_PASSENGER', 'DRIVER_POOL_ASSIGNED') THEN
    SELECT driver_id INTO expected_user FROM pool WHERE id = NEW.pool_id;
    IF expected_user IS NULL OR NEW.recipient_id <> expected_user THEN RAISE EXCEPTION 'driver notification recipient must own the pool'; END IF;
  ELSIF NEW.type IN ('TRIP_INTERRUPTED', 'PASSENGER_DRIVER_UNAVAILABLE') THEN
    SELECT passenger_id INTO expected_user FROM ride_request WHERE id = NEW.ride_request_id;
    IF expected_user IS NULL OR NEW.recipient_id <> expected_user THEN RAISE EXCEPTION 'passenger notification recipient must own the ride'; END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER trg_t14_notification_owner BEFORE INSERT OR UPDATE ON notification FOR EACH ROW EXECUTE FUNCTION stage1_t14_notification_owner();
"""

T1_T2_T10_FUNCTIONS_SQL = r"""
CREATE OR REPLACE FUNCTION stage1_t1_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_TABLE_NAME = 'user_account' THEN
    IF NEW.role IS DISTINCT FROM OLD.role THEN RAISE EXCEPTION 'user role is immutable'; END IF;
  ELSIF TG_TABLE_NAME = 'vehicle' THEN
    IF NEW.driver_id IS DISTINCT FROM OLD.driver_id THEN RAISE EXCEPTION 'vehicle ownership is immutable'; END IF;
  ELSIF TG_TABLE_NAME = 'ride_request' THEN
    IF ROW(NEW.passenger_id, NEW.seats, NEW.pickup_zone, NEW.destination_zone,
           NEW.distance_m, NEW.vehicle_preference, NEW.ac_preference, NEW.pool_preference,
           NEW.payment_method, NEW.share_phone, NEW.requested_at)
       IS DISTINCT FROM
       ROW(OLD.passenger_id, OLD.seats, OLD.pickup_zone, OLD.destination_zone,
           OLD.distance_m, OLD.vehicle_preference, OLD.ac_preference, OLD.pool_preference,
           OLD.payment_method, OLD.share_phone, OLD.requested_at) THEN
      RAISE EXCEPTION 'ride request immutable fields cannot change';
    END IF;
    IF ROW(NEW.pickup_lat, NEW.pickup_lng, NEW.dest_lat, NEW.dest_lng,
           NEW.pickup_address, NEW.destination_address)
       IS DISTINCT FROM
       ROW(OLD.pickup_lat, OLD.pickup_lng, OLD.dest_lat, OLD.dest_lng,
           OLD.pickup_address, OLD.destination_address) THEN
      IF OLD.locations_cleared_at IS NOT NULL OR NEW.locations_cleared_at IS NULL
         OR NEW.ended_at IS NULL
         OR ROW(NEW.pickup_lat, NEW.pickup_lng, NEW.dest_lat, NEW.dest_lng,
                NEW.pickup_address, NEW.destination_address)
            IS DISTINCT FROM ROW(NULL, NULL, NULL, NULL, NULL, NULL) THEN
        RAISE EXCEPTION 'ride locations may only be cleared once after ride end';
      END IF;
    END IF;
    IF OLD.locations_cleared_at IS NOT NULL AND NEW.locations_cleared_at IS DISTINCT FROM OLD.locations_cleared_at THEN
      RAISE EXCEPTION 'location clear timestamp is immutable';
    END IF;
  ELSIF TG_TABLE_NAME = 'pool' THEN
    IF ROW(NEW.vehicle_id, NEW.driver_id, NEW.capacity_snapshot, NEW.female_only, NEW.created_at)
       IS DISTINCT FROM ROW(OLD.vehicle_id, OLD.driver_id, OLD.capacity_snapshot, OLD.female_only, OLD.created_at) THEN
      RAISE EXCEPTION 'pool ownership and creation fields are immutable';
    END IF;
  ELSIF TG_TABLE_NAME = 'pool_membership' THEN
    IF ROW(NEW.pool_id, NEW.ride_request_id, NEW.seats, NEW.joined_at)
       IS DISTINCT FROM ROW(OLD.pool_id, OLD.ride_request_id, OLD.seats, OLD.joined_at) THEN
      RAISE EXCEPTION 'membership identity fields are immutable';
    END IF;
  END IF;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION stage1_t2_terminal() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_TABLE_NAME = 'ride_request' THEN
    IF OLD.status IN ('COMPLETED', 'CANCELLED') AND NEW.status IS DISTINCT FROM OLD.status THEN
      RAISE EXCEPTION 'terminal ride status cannot change';
    END IF;
  ELSIF TG_TABLE_NAME = 'pool' THEN
    IF OLD.status IN ('UNASSIGNED', 'CANCELLED', 'COMPLETED') AND NEW.status IS DISTINCT FROM OLD.status THEN
      RAISE EXCEPTION 'terminal pool status cannot change';
    END IF;
  ELSIF TG_TABLE_NAME = 'pool_membership' THEN
    IF OLD.closed_at IS NOT NULL AND NEW.closed_at IS NULL THEN RAISE EXCEPTION 'closed membership cannot reopen'; END IF;
    IF OLD.payment_status = 'PAID' AND NEW.payment_status <> 'PAID' THEN RAISE EXCEPTION 'PAID membership cannot become UNPAID'; END IF;
  ELSIF TG_TABLE_NAME = 'driver_complaint' THEN
    IF OLD.status = 'RESOLVED' AND ROW(NEW.status, NEW.decision, NEW.decided_at, NEW.decided_by_id, NEW.decision_note)
       IS DISTINCT FROM ROW(OLD.status, OLD.decision, OLD.decided_at, OLD.decided_by_id, OLD.decision_note) THEN
      RAISE EXCEPTION 'resolved complaint decision is immutable';
    END IF;
    IF NOT ((OLD.status = 'OPEN' AND NEW.status IN ('OPEN', 'UNDER_REVIEW', 'RESOLVED'))
         OR (OLD.status = 'UNDER_REVIEW' AND NEW.status IN ('UNDER_REVIEW', 'RESOLVED'))
         OR (OLD.status = 'RESOLVED' AND NEW.status = 'RESOLVED')) THEN
      RAISE EXCEPTION 'invalid complaint status transition';
    END IF;
  END IF;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION stage1_t10_role_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE account_role varchar(10);
BEGIN
  IF TG_TABLE_NAME = 'driver_profile' THEN
    SELECT role INTO account_role FROM user_account WHERE id = NEW.user_id;
    IF account_role <> 'DRIVER' THEN RAISE EXCEPTION 'driver_profile.user must have DRIVER role'; END IF;
  ELSIF TG_TABLE_NAME = 'vehicle' THEN
    SELECT role INTO account_role FROM user_account WHERE id = NEW.driver_id;
    IF account_role <> 'DRIVER' THEN RAISE EXCEPTION 'vehicle.driver must have DRIVER role'; END IF;
  ELSIF TG_TABLE_NAME = 'ride_request' THEN
    SELECT role INTO account_role FROM user_account WHERE id = NEW.passenger_id;
    IF account_role <> 'PASSENGER' THEN RAISE EXCEPTION 'ride_request.passenger must have PASSENGER role'; END IF;
  ELSIF TG_TABLE_NAME = 'pool' THEN
    IF NEW.closed_by_user_id IS NOT NULL THEN
      SELECT role INTO account_role FROM user_account WHERE id = NEW.closed_by_user_id;
      IF account_role <> NEW.closed_by_type THEN RAISE EXCEPTION 'pool closer role must match closed_by_type'; END IF;
    END IF;
  ELSIF TG_TABLE_NAME = 'emergency_report' THEN
    IF NEW.resolved_by_id IS NOT NULL THEN
      SELECT role INTO account_role FROM user_account WHERE id = NEW.resolved_by_id;
      IF account_role <> 'ADMIN' THEN RAISE EXCEPTION 'emergency resolver must have ADMIN role'; END IF;
    END IF;
  ELSIF TG_TABLE_NAME = 'driver_complaint' THEN
    IF NEW.decided_by_id IS NOT NULL THEN
      SELECT role INTO account_role FROM user_account WHERE id = NEW.decided_by_id;
      IF account_role <> 'ADMIN' THEN RAISE EXCEPTION 'complaint decision maker must have ADMIN role'; END IF;
    END IF;
  ELSIF TG_TABLE_NAME = 'complaint_note' THEN
    SELECT role INTO account_role FROM user_account WHERE id = NEW.admin_id;
    IF account_role <> 'ADMIN' THEN RAISE EXCEPTION 'complaint note author must have ADMIN role'; END IF;
  ELSIF TG_TABLE_NAME = 'admin_audit_log' THEN
    SELECT role INTO account_role FROM user_account WHERE id = NEW.admin_id;
    IF account_role <> 'ADMIN' THEN RAISE EXCEPTION 'audit actor must have ADMIN role'; END IF;
  END IF;
  RETURN NEW;
END $$;
"""

REVERSE_SQL = r"""
DROP TRIGGER IF EXISTS trg_t14_notification_owner ON notification;
DROP TRIGGER IF EXISTS trg_t13_membership_close ON pool_membership;
DROP TRIGGER IF EXISTS trg_t12_emergency_link ON emergency_report_ride;
DROP TRIGGER IF EXISTS trg_t11_membership ON pool_membership;
DROP TRIGGER IF EXISTS trg_t11_ride_preference ON ride_request;
DROP TRIGGER IF EXISTS trg_t10_audit ON admin_audit_log;
DROP TRIGGER IF EXISTS trg_t10_note ON complaint_note;
DROP TRIGGER IF EXISTS trg_t10_complaint ON driver_complaint;
DROP TRIGGER IF EXISTS trg_t10_emergency ON emergency_report;
DROP TRIGGER IF EXISTS trg_t10_pool ON pool;
DROP TRIGGER IF EXISTS trg_t10_ride ON ride_request;
DROP TRIGGER IF EXISTS trg_t10_vehicle ON vehicle;
DROP TRIGGER IF EXISTS trg_t10_driver_profile ON driver_profile;
DROP TRIGGER IF EXISTS trg_t9_paid_guard ON pool_membership;
DROP TRIGGER IF EXISTS trg_t8_fare_guard ON pool_membership;
DROP TRIGGER IF EXISTS trg_t7_notification_delete ON notification;
DROP TRIGGER IF EXISTS trg_t6_security_event ON security_event;
DROP TRIGGER IF EXISTS trg_t5_history_truncate ON ride_status_history;
DROP TRIGGER IF EXISTS trg_t5_audit_truncate ON admin_audit_log;
DROP TRIGGER IF EXISTS trg_t5_history_update_delete ON ride_status_history;
DROP TRIGGER IF EXISTS trg_t5_audit_update_delete ON admin_audit_log;
DROP TRIGGER IF EXISTS trg_t4_history_pairing ON ride_request;
DROP TRIGGER IF EXISTS trg_t3_membership ON pool_membership;
DROP TRIGGER IF EXISTS trg_t3_pool ON pool;
DROP TRIGGER IF EXISTS trg_t2_complaint ON driver_complaint;
DROP TRIGGER IF EXISTS trg_t2_membership ON pool_membership;
DROP TRIGGER IF EXISTS trg_t2_pool ON pool;
DROP TRIGGER IF EXISTS trg_t2_ride ON ride_request;
DROP TRIGGER IF EXISTS trg_t1_membership ON pool_membership;
DROP TRIGGER IF EXISTS trg_t1_pool ON pool;
DROP TRIGGER IF EXISTS trg_t1_ride ON ride_request;
DROP TRIGGER IF EXISTS trg_t1_vehicle ON vehicle;
DROP TRIGGER IF EXISTS trg_t1_user ON user_account;
DROP FUNCTION IF EXISTS stage1_t14_notification_owner();
DROP FUNCTION IF EXISTS stage1_t13_membership_close_guard();
DROP FUNCTION IF EXISTS stage1_t12_emergency_link_guard();
DROP FUNCTION IF EXISTS stage1_t11_gender_guard();
DROP FUNCTION IF EXISTS stage1_t10_role_guard();
DROP FUNCTION IF EXISTS stage1_t9_paid_completed_guard();
DROP FUNCTION IF EXISTS stage1_t8_fare_update_guard();
DROP FUNCTION IF EXISTS stage1_t7_notification_retention();
DROP FUNCTION IF EXISTS stage1_t6_security_event_guard();
DROP FUNCTION IF EXISTS stage1_append_only();
DROP FUNCTION IF EXISTS stage1_t4_history_pairing();
DROP FUNCTION IF EXISTS stage1_t3_membership_trigger();
DROP FUNCTION IF EXISTS stage1_t3_pool_trigger();
DROP FUNCTION IF EXISTS stage1_t3_check_pool(bigint);
DROP FUNCTION IF EXISTS stage1_t2_terminal();
DROP FUNCTION IF EXISTS stage1_t1_immutable();
ALTER TABLE notification DROP CONSTRAINT IF EXISTS fk_notification_membership;
ALTER TABLE driver_complaint DROP CONSTRAINT IF EXISTS fk_complaint_ride_passenger;
ALTER TABLE driver_complaint DROP CONSTRAINT IF EXISTS fk_complaint_pool_driver;
ALTER TABLE driver_complaint DROP CONSTRAINT IF EXISTS fk_complaint_pool_ride;
ALTER TABLE emergency_report_ride DROP CONSTRAINT IF EXISTS fk_emergency_ride_membership;
ALTER TABLE emergency_report_ride DROP CONSTRAINT IF EXISTS fk_emergency_ride_report_pool;
ALTER TABLE emergency_report DROP CONSTRAINT IF EXISTS fk_emergency_pool_reporter;
ALTER TABLE pool_membership DROP CONSTRAINT IF EXISTS fk_membership_pool_paid_driver;
ALTER TABLE pool DROP CONSTRAINT IF EXISTS fk_pool_vehicle_driver;
ALTER TABLE emergency_report DROP CONSTRAINT IF EXISTS fk_emergency_id_pool;
ALTER TABLE ride_request DROP CONSTRAINT IF EXISTS fk_ride_id_passenger;
ALTER TABLE pool DROP CONSTRAINT IF EXISTS fk_pool_id_driver;
ALTER TABLE vehicle DROP CONSTRAINT IF EXISTS fk_vehicle_id_driver;
"""
