"""Read-only catalog checks and rollback-only Stage 1 constraint smoke tests."""

import os
import base64
from datetime import timedelta
from pathlib import Path
from xml.etree import ElementTree

import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.conf import settings  # noqa: E402
from django.db import DatabaseError, IntegrityError, connection, transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

from accounts.models import OtpChallenge, RateLimitCounter, UserAccount  # noqa: E402
from adminops.models import AdminAuditLog, SecurityEvent  # noqa: E402
from notifications.models import Notification  # noqa: E402
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory  # noqa: E402
from safety.models import ComplaintNote, DriverComplaint, EmergencyReport, EmergencyReportRide  # noqa: E402
from vehicles.models import Vehicle  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ERD_NAMES = [
    '00_Complete_Relationship_Overview', '01_Accounts_Authentication',
    '02_Vehicles_And_Pools', '03_Rides_And_Membership', '04_Safety_Emergency',
    '05_Complaints', '06_Notifications_And_Governance',
]


STAGE1_TABLES = {
    'user_account', 'driver_profile', 'gender_change_history', 'otp_challenge',
    'login_ip_state', 'rate_limit_counter', 'vehicle', 'ride_request', 'pool',
    'pool_membership', 'ride_status_history', 'emergency_report',
    'emergency_report_ride', 'driver_complaint', 'complaint_note', 'notification',
    'admin_audit_log', 'security_event',
}
PHASE2_TABLES = {'service_area', 'ride_location_sample'}
DELETE_ALLOWED = {
    'security_event', 'notification', 'otp_challenge', 'login_ip_state',
    'rate_limit_counter', 'gender_change_history', 'ride_location_sample',
}
APPEND_ONLY = {
    'admin_audit_log', 'ride_status_history', 'emergency_completion_proposal_action',
    'ride_location_sample',
}
TRIGGERS = {
    'trg_t1_user', 'trg_t1_vehicle', 'trg_t1_ride', 'trg_t1_pool', 'trg_t1_membership',
    'trg_t2_ride', 'trg_t2_pool', 'trg_t2_membership', 'trg_t2_complaint',
    'trg_t3_pool', 'trg_t3_membership', 'trg_t4_history_pairing',
    'trg_t5_audit_update_delete', 'trg_t5_history_update_delete',
    'trg_t5_audit_truncate', 'trg_t5_history_truncate', 'trg_t6_security_event',
    'trg_t7_notification_delete', 'trg_t8_fare_guard', 'trg_t9_paid_guard',
    'trg_t10_driver_profile', 'trg_t10_vehicle', 'trg_t10_ride', 'trg_t10_pool',
    'trg_t10_emergency', 'trg_t10_complaint', 'trg_t10_note', 'trg_t10_audit',
    'trg_t11_ride_preference', 'trg_t11_membership', 'trg_t12_emergency_link',
    'trg_t13_membership_close', 'trg_t14_notification_owner',
}
REQUIRED_CHECKS = {
    'ck_u1_status_deletion', 'ck_u2_anonymized_phone', 'ck_u3_admin_state',
    'ck_u4_staff_role', 'ck_u5_gender_required', 'ck_u6_login_lock', 'ck_v1_capacity',
    'ck_v2_ac_consistency', 'ck_r1_ac_consistency', 'ck_r2_location_presence',
    'ck_r4_zones', 'ck_r5_ended_at', 'ck_r6_completion_flag', 'ck_p1_terminal_closure',
    'ck_p2_closer_reason', 'ck_p3_actor_consistency', 'ck_m1_fare_arithmetic',
    'ck_m2_discount', 'ck_m3_payment_consistency', 'ck_h1_actor', 'ck_h2_transition',
    'ck_h3_reason', 'ck_c1_decision_state', 'ck_c2_note_nonblank',
    'ck_audit_action_target', 'ck_audit_incident_refs', 'ck_s2_event_counts',
    'ck_audit_no_incident_ref',
    'ck_service_area_singleton', 'ck_service_area_version',
    'ck_location_lat', 'ck_location_lng', 'ck_location_accuracy', 'ck_location_sequence',
}


class VerificationRollback(Exception):
    pass


def expect_database_rejection(label, operation):
    try:
        with transaction.atomic():
            operation()
    except DatabaseError:
        return
    raise AssertionError(f'{label}: invalid database operation was accepted')


def verify_catalog():
    assert settings.AUTH_USER_MODEL == 'accounts.UserAccount'
    with connection.cursor() as cursor:
        cursor.execute('SELECT current_user')
        runtime_role = cursor.fetchone()[0]
        assert runtime_role == connection.settings_dict['USER'], 'connected role differs from configured runtime role'

        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        tables = {row[0] for row in cursor.fetchall()}
        assert STAGE1_TABLES <= tables, f'missing Stage 1 tables: {sorted(STAGE1_TABLES - tables)}'
        assert PHASE2_TABLES <= tables, f'missing Phase 2 tables: {sorted(PHASE2_TABLES - tables)}'
        assert 'auth_user' not in tables, 'legacy auth_user table exists despite custom user model'

        cursor.execute(
            """SELECT count(*), count(*) FILTER (WHERE confdeltype = 'r'),
                      count(*) FILTER (WHERE cardinality(conkey) > 1)
                 FROM pg_constraint con
                 JOIN pg_class rel ON rel.oid = con.conrelid
                 JOIN pg_namespace ns ON ns.oid = rel.relnamespace
                WHERE con.contype = 'f' AND ns.nspname = 'public' AND rel.relname = ANY(%s)""",
            (list(STAGE1_TABLES),),
        )
        fk_count, restrict_count, composite_count = cursor.fetchone()
        assert fk_count == 31, f'expected 31 Stage 1 FKs, found {fk_count}'
        assert restrict_count == 31, f'expected all 31 Stage 1 FKs to use ON DELETE RESTRICT, found {restrict_count}'
        assert composite_count == 9, f'expected 9 composite FKs, found {composite_count}'

        cursor.execute(
            "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND tgname LIKE 'trg_t%'"
        )
        triggers = {row[0] for row in cursor.fetchall()}
        assert TRIGGERS <= triggers, f'missing triggers: {sorted(TRIGGERS - triggers)}'

        cursor.execute(
            "SELECT conname FROM pg_constraint WHERE connamespace = 'public'::regnamespace"
        )
        constraints = {row[0] for row in cursor.fetchall()}
        assert REQUIRED_CHECKS <= constraints, f'missing checks: {sorted(REQUIRED_CHECKS - constraints)}'
        assert {
            'fk_pool_vehicle_driver', 'fk_membership_pool_paid_driver',
            'fk_emergency_pool_reporter', 'fk_emergency_ride_report_pool',
            'fk_emergency_ride_membership', 'fk_complaint_pool_ride',
            'fk_complaint_pool_driver', 'fk_complaint_ride_passenger',
            'fk_notification_membership',
        } <= constraints, 'one or more approved composite FK constraints are missing'

        for table in sorted(tables):
            expected = {'SELECT', 'INSERT', 'UPDATE'}
            if table in APPEND_ONLY:
                expected = {'SELECT', 'INSERT'}
            if table in DELETE_ALLOWED:
                expected.add('DELETE')
            for privilege in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE'):
                cursor.execute('SELECT has_table_privilege(current_user, %s, %s)', (f'public.{table}', privilege))
                granted = cursor.fetchone()[0]
                assert granted == (privilege in expected), f'{table}: {privilege} expected {privilege in expected}, got {granted}'

        cursor.execute(
            """SELECT count(*) FROM pg_sequences s
                 WHERE schemaname = 'public'
                   AND (NOT has_sequence_privilege(current_user, format('%I.%I', schemaname, sequencename), 'USAGE')
                        OR NOT has_sequence_privilege(current_user, format('%I.%I', schemaname, sequencename), 'SELECT'))"""
        )
        assert cursor.fetchone()[0] == 0, 'runtime role lacks expected sequence privileges'
    return runtime_role


def verify_erd_copies():
    source_dir = PROJECT_ROOT / '02_ERD_Diagrams'
    copy_dir = source_dir / 'reconciled'
    namespace = '{http://www.w3.org/2000/svg}'
    for name in ERD_NAMES:
        original = (source_dir / f'{name}.png').read_bytes()
        revised = copy_dir / f'{name}_reconciled.svg'
        root = ElementTree.parse(revised).getroot()
        image = root.find(f'{namespace}image')
        assert image is not None, f'{revised.name} does not embed its original diagram'
        data = image.attrib['href']
        assert data.startswith('data:image/png;base64,'), f'{revised.name} missing embedded PNG data'
        assert base64.b64decode(data.partition(',')[2]) == original, f'{name}.png differs from its embedded source'
    assert len(list(copy_dir.glob('*_reconciled.svg'))) == 7, 'expected exactly seven reconciled SVG copies'


def verify_incident_and_guard_constraints():
    stamp = timezone.now()
    try:
        with transaction.atomic():
            admin = UserAccount.objects.create_superuser(
                phone='+8801700000001', full_name='Schema Verification Admin', password='Local-only-test-Password-92!'
            )
            passenger = UserAccount.objects.create_user(
                phone='+8801700000002', full_name='Schema Verification Passenger', password='Local-only-test-Password-92!',
                role='PASSENGER', gender='FEMALE',
            )
            driver = UserAccount.objects.create_user(
                phone='+8801700000003', full_name='Schema Verification Driver', password='Local-only-test-Password-92!',
                role='DRIVER', gender='MALE',
            )
            male_passenger = UserAccount.objects.create_user(
                phone='+8801700000004', full_name='Schema Verification Male Passenger', password='Local-only-test-Password-92!',
                role='PASSENGER', gender='MALE',
            )
            vehicle = Vehicle.objects.create(
                driver=driver, vehicle_type='BIKE', model_name='Verification bike',
                ac_type='NOT_APPLICABLE', capacity=1,
            )
            ride = RideRequest.objects.create(
                passenger=passenger, status='REQUESTED', seats=1,
                pickup_lat='23.780000', pickup_lng='90.410000', dest_lat='23.781000', dest_lng='90.411000',
                distance_m=1000, vehicle_preference='BIKE', ac_preference='NOT_APPLICABLE',
                pool_preference='ANY', payment_method='CASH',
            )
            RideStatusHistory.objects.create(
                ride_request=ride, from_status=None, to_status='REQUESTED',
                actor_type='PASSENGER', changed_by=passenger,
            )
            pool = Pool.objects.create(
                vehicle_id=vehicle.id, driver_id=driver.id, status='OPEN', capacity_snapshot=1, seats_taken=1,
            )
            membership = PoolMembership.objects.create(
                pool=pool, ride_request=ride, seats=1, subtotal_poisha=3000,
                discount_poisha=0, final_poisha=3000,
            )
            complaint = DriverComplaint.objects.create(
                ride_request_id=ride.id, pool_id=pool.id, driver_id=driver.id,
                complainant_id=passenger.id, category='OTHER', status='OPEN',
            )
            emergency = EmergencyReport.objects.create(
                pool_id=pool.id, reported_by_id=driver.id, category='OTHER_EMERGENCY',
            )
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')

            failure = AdminAuditLog.objects.create(
                admin=admin, action='SENSITIVE_ACCESS', target_type='USER', target_id=passenger.id,
                reason='Pre-validation rejected input', metadata={'outcome': 'FAILED'},
            )
            complaint_access = AdminAuditLog.objects.create(
                admin=admin, action='SENSITIVE_ACCESS', target_type='USER', target_id=passenger.id,
                reason='Complaint investigation', metadata={'outcome': 'GRANTED'}, complaint=complaint,
            )
            emergency_access = AdminAuditLog.objects.create(
                admin=admin, action='SENSITIVE_ACCESS', target_type='USER', target_id=passenger.id,
                reason='Emergency investigation', metadata={'outcome': 'DENIED'}, emergency_report=emergency,
            )
            assert failure.complaint_id is None and failure.emergency_report_id is None
            assert bool(complaint_access.complaint_id) != bool(complaint_access.emergency_report_id)
            assert bool(emergency_access.complaint_id) != bool(emergency_access.emergency_report_id)

            notification = Notification.objects.create(
                recipient=driver, type='DRIVER_POOL_ASSIGNED', pool=pool,
            )

            expect_database_rejection('normal incident access without typed reference', lambda: AdminAuditLog.objects.create(
                admin=admin, action='SENSITIVE_ACCESS', target_type='USER', target_id=passenger.id,
                reason='Missing required reference', metadata={'outcome': 'DENIED'},
            ))
            expect_database_rejection('two incident references on one audit row', lambda: AdminAuditLog.objects.create(
                admin=admin, action='SENSITIVE_ACCESS', target_type='USER', target_id=passenger.id,
                reason='Ambiguous reference', metadata={'outcome': 'FAILED'}, complaint=complaint, emergency_report=emergency,
            ))
            expect_database_rejection('pre-validation null reference with non-FAILED outcome', lambda: AdminAuditLog.objects.create(
                admin=admin, action='SENSITIVE_ACCESS', target_type='USER', target_id=passenger.id,
                reason='Denied without existing incident', metadata={'outcome': 'DENIED'},
            ))
            expect_database_rejection('free-text incident_ref metadata', lambda: AdminAuditLog.objects.create(
                admin=admin, action='SENSITIVE_ACCESS', target_type='USER', target_id=passenger.id,
                reason='Pre-validation failure', metadata={'outcome': 'FAILED', 'incident_ref': 'complaint-12'},
            ))
            expect_database_rejection('whitespace-only audit reason', lambda: AdminAuditLog.objects.create(
                admin=admin, action='SENSITIVE_ACCESS', target_type='USER', target_id=passenger.id,
                reason='   ', metadata={'outcome': 'FAILED'},
            ))

            expect_database_rejection('audit row update', lambda: connection.cursor().execute(
                'UPDATE admin_audit_log SET reason = %s WHERE id = %s', ['edited', failure.id]
            ))
            expect_database_rejection('deleting referenced complaint', lambda: connection.cursor().execute(
                'DELETE FROM driver_complaint WHERE id = %s', [complaint.id]
            ))
            expect_database_rejection('driver profile with passenger role', lambda: connection.cursor().execute(
                'INSERT INTO driver_profile (user_id, is_online) VALUES (%s, FALSE)', [passenger.id]
            ))
            expect_database_rejection('female-only preference for male passenger', lambda: RideRequest.objects.create(
                passenger=male_passenger, status='REQUESTED', seats=1,
                pickup_lat='23.780000', pickup_lng='90.410000', dest_lat='23.781000', dest_lng='90.411000',
                distance_m=1000, vehicle_preference='BIKE', ac_preference='NOT_APPLICABLE',
                pool_preference='FEMALE_ONLY', payment_method='CASH',
            ))
            expect_database_rejection('paid before ride completion', lambda: PoolMembership.objects.filter(pk=membership.pk).update(
                payment_status='PAID', paid_at=stamp, paid_by_driver_id=driver.id,
            ))
            expect_database_rejection('emergency link for a non-interrupted ride', lambda: EmergencyReportRide.objects.create(
                emergency_report_id=emergency.id, pool_id=pool.id, ride_request_id=ride.id,
            ))
            expect_database_rejection('notification recipient does not own the pool', lambda: Notification.objects.create(
                recipient=passenger, type='DRIVER_POOL_ASSIGNED', pool=pool,
            ))
            SecurityEvent.objects.create(
                ip='192.0.2.8', endpoint='/admin/', method='GET',
                event_type='ADMIN_ENDPOINT_DENIED', user=admin, status_code=403,
                minute_bucket=stamp.replace(second=0, microsecond=0), attempt_count=1,
                unauthenticated_count=0, admin_denied_count=1, other_count=0,
            )
            expect_database_rejection('security event dimension update', lambda: connection.cursor().execute(
                'UPDATE security_event SET method = %s WHERE ip = %s', ['POST', '192.0.2.8']
            ))
            expect_database_rejection('recent notification deletion', lambda: connection.cursor().execute(
                'DELETE FROM notification WHERE id = %s', [notification.id]
            ))
            raise VerificationRollback()
    except VerificationRollback:
        pass


def main():
    verify_erd_copies()
    role = verify_catalog()
    verify_incident_and_guard_constraints()
    print(f'PASS: Django custom user is {settings.AUTH_USER_MODEL}; connected role is {role}.')
    print('PASS: all 18 Stage 1 tables, 31 RESTRICT foreign keys, and 9 composite foreign keys are present.')
    print('PASS: all named Stage 1 triggers and key CHECK constraints are present.')
    print('PASS: runtime table/sequence privileges match the approved grant matrix.')
    print('PASS: all seven reconciled SVGs embed their original PNG bytes unchanged.')
    print('PASS: typed Admin references, pre-validation NULL references, append-only, role, gender, payment, emergency, notification, and retention guards rejected/accepted expected cases; test rows rolled back.')


if __name__ == '__main__':
    main()
