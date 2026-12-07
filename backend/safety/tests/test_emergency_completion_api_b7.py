from django.db import connection, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import DriverProfile, UserAccount
from notifications.models import Notification
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from safety.models import DriverComplaint, EmergencyCompletionProposal, EmergencyCompletionProposalAction
from vehicles.models import Vehicle


class EmergencyCompletionApiB7Tests(TestCase):
    def setUp(self):
        self.driver = self.user(1, UserAccount.Role.DRIVER)
        self.passenger = self.user(2, UserAccount.Role.PASSENGER)
        self.outsider = self.user(3, UserAccount.Role.PASSENGER)
        self.vehicle = Vehicle.objects.create(
            driver=self.driver, vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Emergency API B7 vehicle', ac_type=Vehicle.ACType.AC, capacity=3,
        )
        DriverProfile.objects.create(user=self.driver, is_online=True)
        with transaction.atomic():
            self.ride = RideRequest.objects.create(
                passenger=self.passenger, status=RideRequest.Status.REQUESTED, seats=1,
                pickup_zone=1, destination_zone=2,
                pickup_lat='23.780000', pickup_lng='90.410000',
                dest_lat='23.790000', dest_lng='90.420000',
                pickup_address='Emergency pickup', destination_address='Emergency destination',
                distance_m=2000, vehicle_preference='PRIVATE_CAR', ac_preference='AC',
                pool_preference='ANY', payment_method='CASH',
            )
            RideStatusHistory.objects.create(
                ride_request=self.ride, from_status=None, to_status=RideRequest.Status.REQUESTED,
                actor_type=RideStatusHistory.ActorType.PASSENGER, changed_by=self.passenger,
            )
            self.pool = Pool.objects.create(
                vehicle_id=self.vehicle.pk, driver_id=self.driver.pk,
                status=Pool.Status.OPEN, capacity_snapshot=3, seats_taken=1,
            )
            self.membership = PoolMembership.objects.create(
                pool=self.pool, ride_request=self.ride, seats=1,
                subtotal_poisha=6000, discount_poisha=0, final_poisha=6000,
            )
            previous = RideRequest.Status.REQUESTED
            for ride_status, pool_status in (
                (RideRequest.Status.MATCHED, Pool.Status.OPEN),
                (RideRequest.Status.ACCEPTED, Pool.Status.ACCEPTED),
                (RideRequest.Status.DRIVER_ARRIVED, Pool.Status.DRIVER_ARRIVED),
                (RideRequest.Status.STARTED, Pool.Status.STARTED),
            ):
                self.ride.status = ride_status
                self.ride.save(update_fields=['status'])
                RideStatusHistory.objects.create(
                    ride_request=self.ride, pool=self.pool, from_status=previous,
                    to_status=ride_status,
                    actor_type=(
                        RideStatusHistory.ActorType.SYSTEM
                        if ride_status == RideRequest.Status.MATCHED
                        else RideStatusHistory.ActorType.DRIVER
                    ),
                    changed_by=(None if ride_status == RideRequest.Status.MATCHED else self.driver),
                )
                self.pool.status = pool_status
                self.pool.save(update_fields=['status'])
                previous = ride_status
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')
        self.driver_client = self.client_for(self.driver, raise_request_exception=False)
        self.passenger_client = self.client_for(self.passenger)

    @staticmethod
    def user(suffix, role):
        return UserAccount.objects.create_user(
            phone=f'+880170004{suffix:04d}', full_name=f'Emergency API B7 {role} {suffix}',
            password='local-emergency-B7-password-82!', role=role,
            gender=UserAccount.Gender.FEMALE, phone_verified_at=timezone.now(),
        )

    @staticmethod
    def client_for(user, *, raise_request_exception=True):
        client = APIClient(raise_request_exception=raise_request_exception)
        client.force_authenticate(user=user)
        return client

    def report_emergency(self):
        return self.driver_client.post(
            '/api/v1/emergencies/',
            {
                'ride_id': str(self.ride.pk),
                'category': 'OTHER_EMERGENCY',
                'description': 'B7 emergency API fixture',
            }, format='json',
        )

    def test_emergency_report_proposal_and_passenger_confirmation_use_api_workflow(self):
        report_response = self.report_emergency()
        self.assertEqual(report_response.status_code, 201, report_response.data)
        report_id = report_response.data['data']['id']
        self.ride.refresh_from_db()
        self.pool.refresh_from_db()
        self.assertEqual(self.ride.status, RideRequest.Status.INTERRUPTED)
        self.assertEqual(self.pool.status, Pool.Status.INTERRUPTED)
        self.assertTrue(Notification.objects.filter(
            recipient=self.passenger, type=Notification.Type.TRIP_INTERRUPTED,
            ride_request=self.ride, pool=self.pool,
        ).exists())

        proposal_response = self.driver_client.post(
            f'/api/v1/emergencies/{report_id}/completion-proposals/',
            {'ride_id': str(self.ride.pk)}, format='json',
        )
        self.assertEqual(proposal_response.status_code, 201, proposal_response.data)
        proposal_id = proposal_response.data['data']['id']
        passenger_detail = self.passenger_client.get(f'/api/v1/rides/{self.ride.pk}/')
        self.assertEqual(passenger_detail.status_code, 200, passenger_detail.data)
        self.assertEqual(
            passenger_detail.data['data']['pending_completion_proposal_id'], proposal_id,
        )
        self.assertEqual(
            passenger_detail.data['data']['complaint_pool_ids'], [str(self.pool.pk)],
        )

        denied = self.client_for(self.outsider).post(
            f'/api/v1/emergency-completion-proposals/{proposal_id}/confirm/', {}, format='json',
        )
        self.assertEqual(denied.status_code, 404, denied.data)
        self.assertEqual(
            self.passenger_client.post(
                f'/api/v1/emergency-completion-proposals/{proposal_id}/confirm/', {}, format='json',
            ).status_code,
            200,
        )
        proposal = EmergencyCompletionProposal.objects.get(pk=proposal_id)
        self.ride.refresh_from_db()
        self.membership.refresh_from_db()
        self.assertEqual(proposal.status, EmergencyCompletionProposal.Status.CONFIRMED)
        self.assertEqual(self.ride.status, RideRequest.Status.COMPLETED)
        self.assertIsNotNone(self.membership.closed_at)
        self.assertEqual(
            list(proposal.actions.order_by('action_sequence').values_list('action_type', flat=True)),
            [EmergencyCompletionProposalAction.ActionType.PROPOSED,
             EmergencyCompletionProposalAction.ActionType.PASSENGER_CONFIRMED],
        )

    def test_passenger_complaint_submission_uses_own_ride_and_historical_pool(self):
        response = self.passenger_client.post(
            '/api/v1/complaints/',
            {
                'ride_id': str(self.ride.pk),
                'pool_id': str(self.pool.pk),
                'category': DriverComplaint.Category.UNSAFE_DRIVING,
                'description': 'Unsafe driving reported through the Passenger workflow.',
            }, format='json',
        )

        self.assertEqual(response.status_code, 201, response.data)
        complaint = DriverComplaint.objects.get(pk=response.data['data']['id'])
        self.assertEqual(complaint.ride_request_id, self.ride.pk)
        self.assertEqual(complaint.pool_id, self.pool.pk)
        self.assertEqual(complaint.driver_id, self.driver.pk)
        self.assertEqual(complaint.complainant_id, self.passenger.pk)

    def test_non_driver_cannot_report_emergency_and_report_requires_started_workflow(self):
        response = self.passenger_client.post(
            '/api/v1/emergencies/',
            {'ride_id': str(self.ride.pk), 'category': 'OTHER_EMERGENCY'}, format='json',
        )
        self.assertEqual(response.status_code, 403, response.data)
        self.assertFalse(Notification.objects.filter(type=Notification.Type.TRIP_INTERRUPTED).exists())

    def test_proposal_api_authorizes_participants_and_passenger_confirmation_completes(self):
        stamp = timezone.now()
        with transaction.atomic():
            self.ride.status = RideRequest.Status.INTERRUPTED
            self.ride.interrupted_at = stamp
            self.ride.save(update_fields=['status', 'interrupted_at'])
            RideStatusHistory.objects.create(
                ride_request=self.ride, pool=self.pool,
                from_status=RideRequest.Status.STARTED,
                to_status=RideRequest.Status.INTERRUPTED,
                actor_type=RideStatusHistory.ActorType.DRIVER,
                changed_by=self.driver, reason='B7 emergency interruption',
            )
            self.pool.status = Pool.Status.INTERRUPTED
            self.pool.save(update_fields=['status'])
            from safety.models import EmergencyReport, EmergencyReportRide
            report = EmergencyReport.objects.create(
                pool_id=self.pool.pk, reported_by_id=self.driver.pk,
                category='OTHER_EMERGENCY', description='B7 proposal API fixture',
            )
            EmergencyReportRide.objects.create(
                emergency_report_id=report.pk, pool_id=self.pool.pk,
                ride_request_id=self.ride.pk,
            )
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')

        proposal_response = self.driver_client.post(
            f'/api/v1/emergencies/{report.pk}/completion-proposals/',
            {'ride_id': str(self.ride.pk)}, format='json',
        )
        self.assertEqual(proposal_response.status_code, 201, proposal_response.data)
        proposal_id = proposal_response.data['data']['id']
        outsider_response = self.client_for(self.outsider).post(
            f'/api/v1/emergency-completion-proposals/{proposal_id}/confirm/', {}, format='json',
        )
        self.assertEqual(outsider_response.status_code, 404, outsider_response.data)
        confirmed = self.passenger_client.post(
            f'/api/v1/emergency-completion-proposals/{proposal_id}/confirm/', {}, format='json',
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.data)
        proposal = EmergencyCompletionProposal.objects.get(pk=proposal_id)
        self.ride.refresh_from_db()
        self.assertEqual(proposal.status, EmergencyCompletionProposal.Status.CONFIRMED)
        self.assertEqual(self.ride.status, RideRequest.Status.COMPLETED)
