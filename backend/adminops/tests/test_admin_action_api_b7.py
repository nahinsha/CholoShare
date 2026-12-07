from django.db import connection, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import DriverProfile, UserAccount
from adminops.models import AdminAuditLog
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from safety.models import ComplaintNote, DriverComplaint, EmergencyReport
from vehicles.models import Vehicle


class AdminActionApiB7Tests(TestCase):
    def setUp(self):
        self.admin = self.make_user(1, UserAccount.Role.ADMIN)
        self.driver = self.make_user(3, UserAccount.Role.DRIVER)
        self.passenger = self.make_user(4, UserAccount.Role.PASSENGER)
        self.vehicle = Vehicle.objects.create(
            driver=self.driver, vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Admin action B7 vehicle', ac_type=Vehicle.ACType.AC, capacity=3,
        )
        DriverProfile.objects.create(user=self.driver, is_online=True)
        with transaction.atomic():
            self.pool = Pool.objects.create(
                vehicle_id=self.vehicle.pk, driver_id=self.driver.pk,
                status=Pool.Status.OPEN, capacity_snapshot=3, seats_taken=1,
            )
            self.ride = RideRequest.objects.create(
                passenger=self.passenger, status=RideRequest.Status.REQUESTED, seats=1,
                pickup_zone=1, destination_zone=2,
                pickup_lat='23.780000', pickup_lng='90.410000',
                dest_lat='23.790000', dest_lng='90.420000',
                pickup_address='Fixture pickup', destination_address='Fixture destination',
                distance_m=2000, vehicle_preference='PRIVATE_CAR', ac_preference='AC',
                pool_preference='ANY', payment_method='CASH',
            )
            RideStatusHistory.objects.create(
                ride_request=self.ride, from_status=None, to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.PASSENGER, changed_by=self.passenger,
            )
            self.ride.status = RideRequest.Status.MATCHED
            self.ride.save(update_fields=['status'])
            RideStatusHistory.objects.create(
                ride_request=self.ride, pool=self.pool, from_status=RideRequest.Status.REQUESTED,
                to_status=RideRequest.Status.MATCHED, actor_type=RideStatusHistory.ActorType.SYSTEM,
            )
            self.membership = PoolMembership.objects.create(
                pool=self.pool, ride_request=self.ride, seats=1,
                subtotal_poisha=6000, discount_poisha=0, final_poisha=6000,
            )
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')
        self.complaint = DriverComplaint.objects.create(
            ride_request_id=self.ride.pk, pool_id=self.pool.pk, driver_id=self.driver.pk,
            complainant_id=self.passenger.pk, category=DriverComplaint.Category.OTHER,
            description='Admin action B7 complaint fixture',
        )
        self.emergency = EmergencyReport.objects.create(
            pool_id=self.pool.pk, reported_by_id=self.driver.pk,
            category=EmergencyReport.Category.OTHER_EMERGENCY,
            description='Admin action B7 emergency fixture',
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    @staticmethod
    def make_user(suffix, role):
        if role == UserAccount.Role.ADMIN:
            return UserAccount.objects.create_superuser(
                phone=f'+880170008{suffix:04d}', full_name=f'Admin action {suffix}',
                password='local-admin-action-password-72!',
            )
        return UserAccount.objects.create_user(
            phone=f'+880170007{suffix:04d}', full_name=f'Admin action {role} {suffix}',
            password='local-admin-action-password-72!', role=role,
            gender=UserAccount.Gender.FEMALE, phone_verified_at=timezone.now(),
        )

    def test_user_suspend_and_reactivate_routes_record_distinct_audits(self):
        target = self.make_user(10, UserAccount.Role.PASSENGER)
        suspended = self.client.post(
            f'/api/v1/admin/users/{target.pk}/suspend/', {'reason': 'B7 suspend'}, format='json',
        )
        reactivated = self.client.post(
            f'/api/v1/admin/users/{target.pk}/reactivate/', {'reason': 'B7 restore'}, format='json',
        )

        self.assertEqual(suspended.status_code, 200, suspended.data)
        self.assertTrue(suspended.data['data']['is_suspended'])
        self.assertEqual(reactivated.status_code, 200, reactivated.data)
        self.assertFalse(reactivated.data['data']['is_suspended'])
        target.refresh_from_db()
        self.assertIsNone(target.suspended_at)
        self.assertEqual(list(AdminAuditLog.objects.filter(target_id=target.pk).order_by('pk').values_list('action', flat=True)), [
            AdminAuditLog.Action.USER_SUSPEND, AdminAuditLog.Action.USER_REACTIVATE,
        ])

    def test_vehicle_suspend_and_reactivate_routes_record_audits(self):
        suspended = self.client.post(
            f'/api/v1/admin/vehicles/{self.vehicle.pk}/suspend/', {'reason': 'B7 vehicle review'}, format='json',
        )
        reactivated = self.client.post(
            f'/api/v1/admin/vehicles/{self.vehicle.pk}/reactivate/', {'reason': 'B7 vehicle cleared'}, format='json',
        )

        self.assertEqual(suspended.status_code, 200, suspended.data)
        self.assertEqual(reactivated.status_code, 200, reactivated.data)
        self.vehicle.refresh_from_db()
        self.pool.refresh_from_db()
        self.assertEqual(self.vehicle.status, Vehicle.Status.ACTIVE)
        self.assertEqual(self.pool.status, Pool.Status.UNASSIGNED)
        self.assertEqual(list(AdminAuditLog.objects.filter(target_id=self.vehicle.pk).order_by('pk').values_list('action', flat=True)), [
            AdminAuditLog.Action.VEHICLE_SUSPEND, AdminAuditLog.Action.VEHICLE_REACTIVATE,
        ])

    def test_force_unassign_and_admin_cancel_routes_update_history_and_audit(self):
        unassigned = self.client.post(
            f'/api/v1/admin/pools/{self.pool.pk}/force-unassign/',
            {'reason': 'B7 force unassign'}, format='json',
        )

        self.assertEqual(unassigned.status_code, 200, unassigned.data)
        self.pool.refresh_from_db()
        self.ride.refresh_from_db()
        self.membership.refresh_from_db()
        self.assertEqual(self.pool.status, Pool.Status.UNASSIGNED)
        self.assertEqual(self.pool.seats_taken, 0)
        self.assertEqual(self.ride.status, RideRequest.Status.REQUESTED)
        self.assertIsNotNone(self.membership.closed_at)
        self.assertEqual(
            RideStatusHistory.objects.filter(
                ride_request=self.ride, to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.ADMIN, changed_by=self.admin,
            ).count(), 1,
        )
        cancelled = self.client.post(
            f'/api/v1/admin/rides/{self.ride.pk}/cancel/',
            {'reason': 'B7 admin cancel'}, format='json',
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.data)
        self.assertEqual(cancelled.data['data']['amount_due_poisha'], 0)
        self.ride.refresh_from_db()
        self.assertEqual(self.ride.status, RideRequest.Status.CANCELLED)
        self.assertTrue(AdminAuditLog.objects.filter(
            action=AdminAuditLog.Action.POOL_FORCE_UNASSIGN, target_id=self.pool.pk,
        ).exists())
        self.assertTrue(AdminAuditLog.objects.filter(
            action=AdminAuditLog.Action.RIDE_CANCEL, target_id=self.ride.pk,
        ).exists())

    def test_complaint_decision_and_emergency_resolution_routes_write_typed_audits(self):
        decision = self.client.post(
            f'/api/v1/admin/complaints/{self.complaint.pk}/decision/',
            {
                'decision': DriverComplaint.Decision.WARNING,
                'reason': 'B7 decision audit reason',
                'decision_note': 'B7 internal decision note',
                'admin_message': 'B7 warning message',
            }, format='json',
        )
        resolved = self.client.post(
            f'/api/v1/admin/emergencies/{self.emergency.pk}/resolve/',
            {'reason': 'B7 emergency resolution'}, format='json',
        )

        self.assertEqual(decision.status_code, 200, decision.data)
        self.assertEqual(resolved.status_code, 200, resolved.data)
        self.complaint.refresh_from_db()
        self.emergency.refresh_from_db()
        self.assertEqual(self.complaint.decision, DriverComplaint.Decision.WARNING)
        self.assertEqual(self.complaint.admin_message, 'B7 warning message')
        self.assertIsNotNone(self.emergency.resolved_at)
        self.assertEqual(self.emergency.resolved_by_id, self.admin.pk)
        self.assertTrue(AdminAuditLog.objects.filter(
            action=AdminAuditLog.Action.COMPLAINT_DECISION, target_id=self.complaint.pk,
            reason='B7 decision audit reason',
        ).exists())
        self.assertTrue(AdminAuditLog.objects.filter(
            action=AdminAuditLog.Action.EMERGENCY_RESOLVE, target_id=self.emergency.pk,
            emergency_report__isnull=True, complaint__isnull=True,
        ).exists())

    def test_audit_log_route_returns_safe_action_projection(self):
        target = self.make_user(11, UserAccount.Role.PASSENGER)
        action = self.client.post(
            f'/api/v1/admin/users/{target.pk}/suspend/', {'reason': 'B7 audit projection'}, format='json',
        )
        response = self.client.get('/api/v1/admin/audit-logs/')

        self.assertEqual(action.status_code, 200, action.data)
        self.assertEqual(response.status_code, 200, response.data)
        row = next(item for item in response.data['data'] if item['target_id'] == str(target.pk))
        self.assertEqual(row['action'], AdminAuditLog.Action.USER_SUSPEND)
        self.assertEqual(row['target_type'], AdminAuditLog.TargetType.USER)
        self.assertEqual(row['reason'], 'B7 audit projection')
        self.assertNotIn('metadata', row)
        self.assertNotIn('phone', row)

    def test_admin_complaint_queue_and_vehicle_list_are_admin_only_and_safe(self):
        ComplaintNote.objects.create(
            complaint=self.complaint, admin=self.admin,
            note='B7 internal queue note',
        )

        queue = self.client.get('/api/v1/admin/complaints/?limit=50')
        vehicles = self.client.get('/api/v1/admin/vehicles/?limit=50')

        self.assertEqual(queue.status_code, 200, queue.data)
        complaint = next(row for row in queue.data['data'] if row['id'] == str(self.complaint.pk))
        self.assertEqual(complaint['description'], self.complaint.description)
        self.assertEqual(complaint['complainant_name'], self.passenger.full_name)
        self.assertEqual(complaint['driver_name'], self.driver.full_name)
        self.assertEqual(complaint['notes'][0]['note'], 'B7 internal queue note')
        self.assertNotIn('phone', complaint)
        self.assertNotIn('gender', complaint)
        self.assertNotIn('internal_notes', complaint)

        self.assertEqual(vehicles.status_code, 200, vehicles.data)
        vehicle = next(row for row in vehicles.data['data'] if row['id'] == str(self.vehicle.pk))
        self.assertEqual(vehicle['driver_name'], self.driver.full_name)
        self.assertEqual(vehicle['status'], self.vehicle.status)
        self.assertNotIn('phone', vehicle)
        self.assertNotIn('gender', vehicle)
        self.assertNotIn('latitude', vehicle)

        self.client.force_authenticate(self.passenger)
        self.assertEqual(self.client.get('/api/v1/admin/complaints/').status_code, 403)
        self.assertEqual(self.client.get('/api/v1/admin/vehicles/').status_code, 403)
