import json

from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import DriverProfile, UserAccount
from adminops.models import AdminAuditLog, SecurityEvent
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from safety.models import DriverComplaint, EmergencyReport, EmergencyReportRide
from vehicles.models import Vehicle


class AdminApiB7Tests(TransactionTestCase):
    reset_sequences = True

    def _fixture_teardown(self):
        guarded = [
            ('admin_audit_log', 'trg_t5_audit_truncate'),
            ('ride_status_history', 'trg_t5_history_truncate'),
            ('emergency_completion_proposal', 'trg_ecp_no_truncate'),
            ('emergency_completion_proposal_action', 'trg_ecpa_no_truncate'),
        ]
        with connection.cursor() as cursor:
            for table, trigger in guarded:
                cursor.execute(f'ALTER TABLE {table} DISABLE TRIGGER {trigger}')
        try:
            super()._fixture_teardown()
        finally:
            with connection.cursor() as cursor:
                for table, trigger in guarded:
                    cursor.execute(f'ALTER TABLE {table} ENABLE TRIGGER {trigger}')

    def setUp(self):
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_setting(%s)', ['server_version_num'])
            self.assertTrue(cursor.fetchone()[0].startswith('16'), 'Admin API tests require PostgreSQL 16')

        self.admin = self.make_admin(1)
        self.driver = self.make_user(1, UserAccount.Role.DRIVER, UserAccount.Gender.MALE)
        self.profile = DriverProfile.objects.create(user=self.driver, is_online=True)
        self.vehicle = Vehicle.objects.create(
            driver=self.driver,
            vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Admin API fixture vehicle',
            ac_type=Vehicle.ACType.AC,
            capacity=3,
        )
        self.passenger = self.make_user(2, UserAccount.Role.PASSENGER, UserAccount.Gender.FEMALE)
        self.other_passenger = self.make_user(3, UserAccount.Role.PASSENGER, UserAccount.Gender.MALE)
        with transaction.atomic():
            self.pool = Pool.objects.create(
                vehicle_id=self.vehicle.pk,
                driver_id=self.driver.pk,
                status=Pool.Status.OPEN,
                capacity_snapshot=self.vehicle.capacity,
                seats_taken=0,
            )
            self.ride, self.membership = self.make_pool_member(self.passenger, 1)
            self.other_ride, self.other_membership = self.make_pool_member(self.other_passenger, 2)
        self.transition_ride(self.ride, RideRequest.Status.ACCEPTED, Pool.Status.ACCEPTED)
        self.transition_ride(self.ride, RideRequest.Status.DRIVER_ARRIVED, Pool.Status.DRIVER_ARRIVED)
        self.transition_ride(self.ride, RideRequest.Status.STARTED, Pool.Status.STARTED)
        self.transition_ride(self.ride, RideRequest.Status.INTERRUPTED, Pool.Status.INTERRUPTED)
        self.complaint = DriverComplaint.objects.create(
            ride_request_id=self.ride.pk,
            pool_id=self.pool.pk,
            driver_id=self.driver.pk,
            complainant_id=self.passenger.pk,
            category=DriverComplaint.Category.OTHER,
            description='Admin API B7 complaint fixture',
        )
        self.emergency = EmergencyReport.objects.create(
            pool_id=self.pool.pk,
            reported_by_id=self.driver.pk,
            category=EmergencyReport.Category.OTHER_EMERGENCY,
            description='Admin API B7 emergency fixture',
        )
        EmergencyReportRide.objects.create(
            emergency_report_id=self.emergency.pk,
            pool_id=self.pool.pk,
            ride_request_id=self.ride.pk,
        )

    @staticmethod
    def api_client(user, *, raise_request_exception=True):
        client = APIClient(raise_request_exception=raise_request_exception)
        client.force_authenticate(user=user)
        return client

    @staticmethod
    def make_admin(suffix):
        return UserAccount.objects.create_superuser(
            phone=f'+8801700096{suffix:04d}',
            full_name=f'Admin API Test Admin {suffix}',
            password='local-only-admin-api-Password-82!',
        )

    @staticmethod
    def make_user(suffix, role, gender):
        return UserAccount.objects.create_user(
            phone=f'+8801700095{suffix:04d}',
            full_name=f'Admin API Test {role} {suffix}',
            password='local-only-admin-api-Password-82!',
            role=role,
            gender=gender,
            phone_verified_at=timezone.now(),
        )

    def make_pool_member(self, passenger, suffix):
        with transaction.atomic():
            ride = RideRequest.objects.create(
                passenger=passenger,
                status=RideRequest.Status.REQUESTED,
                seats=1,
                pickup_zone=0,
                destination_zone=1,
                pickup_lat='23.780123',
                pickup_lng='90.410456',
                dest_lat='23.790789',
                dest_lng='90.420987',
                pickup_address=f'Private pickup {suffix}',
                destination_address=f'Private destination {suffix}',
                distance_m=2000,
                vehicle_preference='PRIVATE_CAR',
                ac_preference='AC',
                pool_preference='ANY',
                payment_method='CASH',
            )
            RideStatusHistory.objects.create(
                ride_request=ride,
                from_status=None,
                to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.PASSENGER,
                changed_by=passenger,
            )

        with transaction.atomic():
            ride.status = RideRequest.Status.MATCHED
            ride.save(update_fields=['status'])
            RideStatusHistory.objects.create(
                ride_request=ride,
                pool=self.pool,
                from_status=RideRequest.Status.REQUESTED,
                to_status=RideRequest.Status.MATCHED,
                actor_type=RideStatusHistory.ActorType.SYSTEM,
                changed_by=None,
            )
            membership = PoolMembership.objects.create(
                pool=self.pool,
                ride_request=ride,
                seats=1,
                subtotal_poisha=6000,
                discount_poisha=1200,
                final_poisha=4800,
            )
            Pool.objects.filter(pk=self.pool.pk).update(seats_taken=suffix)
        return ride, membership

    def transition_ride(self, ride, status, pool_status):
        with transaction.atomic():
            previous = RideRequest.objects.get(pk=ride.pk).status
            interrupted_at = timezone.now() if status == RideRequest.Status.INTERRUPTED else None
            RideRequest.objects.filter(pk=ride.pk).update(
                status=status,
                interrupted_at=interrupted_at,
            )
            RideStatusHistory.objects.create(
                ride_request_id=ride.pk,
                pool_id=self.pool.pk,
                from_status=previous,
                to_status=status,
                actor_type=RideStatusHistory.ActorType.DRIVER,
                changed_by=self.driver,
                reason='Admin API B7 emergency fixture interruption' if interrupted_at else None,
            )
            Pool.objects.filter(pk=self.pool.pk).update(status=pool_status)
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')

    def sensitive_request(self, *, target, field, incident='complaint', reason='B7 investigation'):
        data = {
            'target_user_id': str(target.pk),
            'field': field,
            'reason': reason,
        }
        incident_field = 'complaint_id' if incident == 'complaint' else 'emergency_report_id'
        incident_object = self.complaint if incident == 'complaint' else self.emergency
        data[incident_field] = str(incident_object.pk)
        return data

    def test_non_admin_users_cannot_access_admin_endpoints(self):
        passenger_client = self.api_client(self.passenger)
        driver_client = self.api_client(self.driver)
        requests = [
            passenger_client.get(f'/api/v1/admin/rides/{self.ride.pk}/'),
            passenger_client.get(f'/api/v1/admin/pools/{self.pool.pk}/'),
            passenger_client.get('/api/v1/admin/audit-logs/'),
            driver_client.post(
                '/api/v1/admin/sensitive-access/',
                self.sensitive_request(target=self.passenger, field='phone'),
                format='json',
            ),
        ]

        self.assertEqual([response.status_code for response in requests], [403, 403, 403, 403])
        self.assertEqual(
            SecurityEvent.objects.filter(event_type=SecurityEvent.EventType.ADMIN_ENDPOINT_DENIED).count(),
            4,
        )
        self.assertFalse(AdminAuditLog.objects.filter(action=AdminAuditLog.Action.SENSITIVE_ACCESS).exists())

    def test_sensitive_access_grants_phone_and_gender_with_valid_context_and_audits(self):
        client = self.api_client(self.admin)

        phone_response = client.post(
            '/api/v1/admin/sensitive-access/',
            self.sensitive_request(target=self.driver, field='phone', incident='complaint'),
            format='json',
        )
        gender_response = client.post(
            '/api/v1/admin/sensitive-access/',
            self.sensitive_request(target=self.passenger, field='gender', incident='emergency'),
            format='json',
        )

        self.assertEqual(phone_response.status_code, 200, phone_response.data)
        self.assertEqual(phone_response.data['data'], {'phone': self.driver.phone})
        self.assertEqual(gender_response.status_code, 200, gender_response.data)
        self.assertEqual(gender_response.data['data'], {'gender': self.passenger.gender})
        self.assertEqual(
            set(phone_response.data['data']), {'phone'},
        )
        self.assertEqual(
            set(gender_response.data['data']), {'gender'},
        )

        phone_audit = AdminAuditLog.objects.get(
            action=AdminAuditLog.Action.SENSITIVE_ACCESS,
            target_id=self.driver.pk,
            metadata__outcome='GRANTED',
        )
        gender_audit = AdminAuditLog.objects.get(
            action=AdminAuditLog.Action.SENSITIVE_ACCESS,
            target_id=self.passenger.pk,
            metadata__outcome='GRANTED',
        )
        self.assertEqual(phone_audit.admin_id, self.admin.pk)
        self.assertEqual(phone_audit.complaint_id, self.complaint.pk)
        self.assertIsNone(phone_audit.emergency_report_id)
        self.assertEqual(phone_audit.reason, 'B7 investigation')
        self.assertEqual(gender_audit.admin_id, self.admin.pk)
        self.assertEqual(gender_audit.emergency_report_id, self.emergency.pk)
        self.assertIsNone(gender_audit.complaint_id)
        self.assertEqual(gender_audit.reason, 'B7 investigation')

    def test_sensitive_access_denies_nonparticipant_and_audits_incident_context(self):
        response = self.api_client(self.admin).post(
            '/api/v1/admin/sensitive-access/',
            self.sensitive_request(target=self.other_passenger, field='phone', incident='complaint'),
            format='json',
        )

        self.assertEqual(response.status_code, 404)
        self.assertNotIn(self.other_passenger.phone, json.dumps(response.data))
        audit = AdminAuditLog.objects.get(
            action=AdminAuditLog.Action.SENSITIVE_ACCESS,
            target_id=self.other_passenger.pk,
        )
        self.assertEqual(audit.admin_id, self.admin.pk)
        self.assertEqual(audit.metadata['outcome'], 'DENIED')
        self.assertEqual(audit.complaint_id, self.complaint.pk)
        self.assertIsNone(audit.emergency_report_id)
        self.assertEqual(audit.reason, 'B7 investigation')

    def test_sensitive_access_invalid_request_audits_failed_without_incident_refs(self):
        invalid_field = self.sensitive_request(target=self.passenger, field='password')
        both_incidents = self.sensitive_request(target=self.passenger, field='gender')
        both_incidents['emergency_report_id'] = str(self.emergency.pk)
        client = self.api_client(self.admin)

        invalid_response = client.post('/api/v1/admin/sensitive-access/', invalid_field, format='json')
        both_response = client.post('/api/v1/admin/sensitive-access/', both_incidents, format='json')

        self.assertEqual(invalid_response.status_code, 400)
        self.assertEqual(both_response.status_code, 400)
        failed = AdminAuditLog.objects.filter(
            action=AdminAuditLog.Action.SENSITIVE_ACCESS,
            admin=self.admin,
            metadata__outcome='FAILED',
        ).order_by('pk')
        self.assertEqual(failed.count(), 2)
        for audit in failed:
            self.assertIsNone(audit.complaint_id)
            self.assertIsNone(audit.emergency_report_id)
            self.assertTrue(audit.reason.strip())

    def test_admin_ride_and_pool_details_omit_phone_gender_and_exact_location(self):
        client = self.api_client(self.admin)

        ride_response = client.get(f'/api/v1/admin/rides/{self.ride.pk}/')
        pool_response = client.get(f'/api/v1/admin/pools/{self.pool.pk}/')

        self.assertEqual(ride_response.status_code, 200, ride_response.data)
        self.assertEqual(pool_response.status_code, 200, pool_response.data)
        for response in (ride_response, pool_response):
            payload = json.dumps(response.data)
            for private_value in (
                self.driver.phone,
                self.passenger.phone,
                self.other_passenger.phone,
                'FEMALE',
                'MALE',
                '23.780123',
                '90.410456',
                '23.790789',
                '90.420987',
                'Private pickup',
                'Private destination',
            ):
                self.assertNotIn(private_value, payload)
            for private_key in (
                'phone', 'phone_number', 'gender', 'pickup_lat', 'pickup_lng',
                'dest_lat', 'dest_lng', 'pickup_address', 'destination_address',
            ):
                self.assertNotIn(f'"{private_key}"', payload)
        self.assertEqual(ride_response.data['data']['passenger']['full_name'], self.passenger.full_name)
        self.assertEqual(pool_response.data['data']['driver']['full_name'], self.driver.full_name)

    def test_sensitive_access_audit_insert_failure_returns_no_value_and_commits_no_audit(self):
        class FailSensitiveAuditInsert:
            def __call__(self, execute, sql, params, many, context):
                if sql.lstrip().lower().startswith('insert into "admin_audit_log"'):
                    raise DatabaseError('forced sensitive-audit insert failure')
                return execute(sql, params, many, context)

        client = self.api_client(self.admin, raise_request_exception=False)
        before = AdminAuditLog.objects.filter(
            action=AdminAuditLog.Action.SENSITIVE_ACCESS,
        ).count()
        with connection.execute_wrapper(FailSensitiveAuditInsert()):
            response = client.post(
                '/api/v1/admin/sensitive-access/',
                self.sensitive_request(target=self.driver, field='phone'),
                format='json',
            )

        self.assertEqual(response.status_code, 500)
        self.assertNotIn(self.driver.phone, response.content.decode('utf-8'))
        self.assertEqual(
            AdminAuditLog.objects.filter(action=AdminAuditLog.Action.SENSITIVE_ACCESS).count(),
            before,
        )
