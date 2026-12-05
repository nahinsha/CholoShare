from django.db import migrations


FORWARD_SQL = r"""
CREATE OR REPLACE FUNCTION stage1_t1_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE membership_row record;
BEGIN
  IF TG_TABLE_NAME = 'user_account' THEN
    IF NEW.role IS DISTINCT FROM OLD.role THEN RAISE EXCEPTION 'user role is immutable'; END IF;
  ELSIF TG_TABLE_NAME = 'vehicle' THEN
    IF NEW.driver_id IS DISTINCT FROM OLD.driver_id THEN RAISE EXCEPTION 'vehicle ownership is immutable'; END IF;
  ELSIF TG_TABLE_NAME = 'ride_request' THEN
    IF ROW(NEW.passenger_id, NEW.seats, NEW.pickup_zone, NEW.destination_zone,
           NEW.distance_m, NEW.vehicle_preference, NEW.ac_preference, NEW.pool_preference,
           NEW.share_phone, NEW.requested_at)
       IS DISTINCT FROM
       ROW(OLD.passenger_id, OLD.seats, OLD.pickup_zone, OLD.destination_zone,
           OLD.distance_m, OLD.vehicle_preference, OLD.ac_preference, OLD.pool_preference,
           OLD.share_phone, OLD.requested_at) THEN
      RAISE EXCEPTION 'ride request immutable fields cannot change';
    END IF;
    IF NEW.payment_method IS DISTINCT FROM OLD.payment_method THEN
      FOR membership_row IN
        SELECT payment_status
          FROM pool_membership
         WHERE ride_request_id = OLD.id
         ORDER BY id
         FOR UPDATE
      LOOP
        IF membership_row.payment_status = 'PAID' THEN
          RAISE EXCEPTION 'payment method cannot change after membership is paid';
        END IF;
      END LOOP;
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
"""


REVERSE_SQL = r"""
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
"""


class Migration(migrations.Migration):
    dependencies = [
        ('adminops', '0004_adminauditlog_ck_audit_no_incident_ref'),
        ('rides', '0002_remove_ridestatushistory_ck_h3_reason_and_more'),
    ]

    operations = [
        migrations.RunSQL(FORWARD_SQL, reverse_sql=REVERSE_SQL),
    ]
