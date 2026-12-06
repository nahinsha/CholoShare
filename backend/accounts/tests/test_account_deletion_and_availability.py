from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from unittest.mock import patch

from accounts.models import DriverProfile, UserAccount
from accounts.services import start_deletion_grace_if_resolved_locked
from notifications.models import Notification
from api.tokens import issue_session
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from vehicles.models import Vehicle


class AccountDeletionAndAvailabilityTests(TestCase):
    password = 'local-stage2-test-Password-82!'

    def setUp(self):
        self.driver = self.user(1, UserAccount.Role.DRIVER)
        DriverProfile.objects.create(user=self.driver)
        self.vehicle = Vehicle.objects.create(
            driver=self.driver,
            vehicle_type='PRIVATE_CAR',
            model_name='Stage 2 test vehicle',
            ac_type='AC',
            capacity=3,
        )
        self.driver_client = self.client_for(self.driver)

    def user(self, suffix, role, *, verified=True):
        return UserAccount.objects.create_user(
            phone=f'+88018000{suffix:04d}',
            full_name=f'Stage 2 {role} {suffix}',
            password=self.password,
            role=role,
            gender=UserAccount.Gender.FEMALE,
            phone_verified_at=timezone.now() if verified else None,
        )

    @staticmethod
    def client_for(user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def ride(self, passenger, *, status=RideRequest.Status.REQUESTED):
        ride = RideRequest.objects.create(
            passenger=passenger,
            status=RideRequest.Status.REQUESTED,
            seats=1,
            pickup_lat='23.780000',
            pickup_lng='90.410000',
            dest_lat='23.790000',
            dest_lng='90.420000',
            pickup_address='Pickup',
            destination_address='Destination',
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
        if status != RideRequest.Status.REQUESTED:
            ride.status = status
            ride.save(update_fields=['status'])
        return ride

    def pool_with_ride(self, passenger, *, pool_status=Pool.Status.OPEN, ride_status=RideRequest.Status.MATCHED):
        ride = self.ride(passenger)
        pool = Pool.objects.create(
            vehicle_id=self.vehicle.pk,
            driver_id=self.driver.pk,
            status=pool_status,
            capacity_snapshot=3,
            seats_taken=1,
        )
        transitions = [
            RideRequest.Status.MATCHED,
            RideRequest.Status.ACCEPTED,
            RideRequest.Status.DRIVER_ARRIVED,
            RideRequest.Status.STARTED,
        ]
        previous = RideRequest.Status.REQUESTED
        if ride_status == RideRequest.Status.REQUESTED:
            raise AssertionError('pool members must have a matched or later ride status')
        for target in transitions[:transitions.index(ride_status) + 1]:
            driver_transition = target != RideRequest.Status.MATCHED
            ride.status = target
            ride.save(update_fields=['status'])
            RideStatusHistory.objects.create(
                ride_request=ride,
                pool=pool,
                from_status=previous,
                to_status=target,
                actor_type=(
                    RideStatusHistory.ActorType.DRIVER
                    if driver_transition else RideStatusHistory.ActorType.SYSTEM
                ),
                changed_by=self.driver if driver_transition else None,
            )
            previous = target
        membership = PoolMembership.objects.create(
            pool=pool,
            ride_request=ride,
            seats=1,
            subtotal_poisha=6000,
            discount_poisha=0,
            final_poisha=6000,
        )
        return pool, ride, membership

    def add_pool_member(self, pool, passenger):
        ride = self.ride(passenger)
        RideStatusHistory.objects.create(
            ride_request=ride,
            pool=pool,
            from_status=RideRequest.Status.REQUESTED,
            to_status=RideRequest.Status.MATCHED,
            actor_type=RideStatusHistory.ActorType.SYSTEM,
        )
        ride.status = RideRequest.Status.MATCHED
        ride.save(update_fields=['status'])
        membership = PoolMembership.objects.create(
            pool=pool,
            ride_request=ride,
            seats=1,
            subtotal_poisha=6000,
            discount_poisha=0,
            final_poisha=6000,
        )
        pool.seats_taken += 1
        pool.save(update_fields=['seats_taken'])
        return ride, membership

    def test_passenger_deletion_cancels_pre_start_ride_and_starts_grace(self):
        passenger = self.user(2, UserAccount.Role.PASSENGER)
        ride = self.ride(passenger)
        client = self.client_for(passenger)

        response = client.post('/api/v1/account/deletion-request/', {}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        passenger.refresh_from_db()
        ride.refresh_from_db()
        self.assertEqual(passenger.status, UserAccount.Status.DELETION_PENDING)
        self.assertIsNotNone(passenger.grace_started_at)
        self.assertEqual(passenger.token_version, 1)
        self.assertEqual(ride.status, RideRequest.Status.CANCELLED)
        self.assertEqual(ride.ended_at, passenger.deletion_requested_at)
        history = RideStatusHistory.objects.get(ride_request=ride, to_status=RideRequest.Status.CANCELLED)
        self.assertEqual(history.actor_type, RideStatusHistory.ActorType.PASSENGER)
        self.assertEqual(history.changed_by_id, passenger.pk)
        self.assertEqual(history.reason, 'account deletion requested')

    def test_passenger_deletion_releases_pool_seats_and_preserves_other_member(self):
        passenger = self.user(3, UserAccount.Role.PASSENGER)
        other = self.user(4, UserAccount.Role.PASSENGER)
        pool, _, _ = self.pool_with_ride(other)
        own_ride = self.ride(passenger)
        RideStatusHistory.objects.create(
            ride_request=own_ride,
            pool=pool,
            from_status=RideRequest.Status.REQUESTED,
            to_status=RideRequest.Status.MATCHED,
            actor_type=RideStatusHistory.ActorType.SYSTEM,
            changed_by=None,
        )
        own_ride.status = RideRequest.Status.MATCHED
        own_ride.save(update_fields=['status'])
        own_membership = PoolMembership.objects.create(
            pool=pool,
            ride_request=own_ride,
            seats=1,
            subtotal_poisha=6000,
            discount_poisha=1200,
            final_poisha=4800,
        )
        pool.seats_taken = 2
        pool.save(update_fields=['seats_taken'])

        response = self.client_for(passenger).post(
            '/api/v1/account/deletion-request/', {}, format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        own_ride.refresh_from_db()
        own_membership.refresh_from_db()
        pool.refresh_from_db()
        other_membership = PoolMembership.objects.get(ride_request__passenger=other)
        self.assertEqual(own_ride.status, RideRequest.Status.CANCELLED)
        self.assertEqual(own_membership.close_reason, PoolMembership.CloseReason.CANCELLED)
        self.assertEqual(pool.status, Pool.Status.OPEN)
        self.assertEqual(pool.seats_taken, 1)
        self.assertEqual(other_membership.discount_poisha, 0)
        self.assertEqual(other_membership.final_poisha, 6000)

    def test_deletion_replay_returns_current_result_without_incrementing_token_version(self):
        passenger = self.user(5, UserAccount.Role.PASSENGER)
        client = self.client_for(passenger)
        first = client.post('/api/v1/account/deletion-request/', {}, format='json')
        pending = UserAccount.objects.get(pk=passenger.pk)
        replay_client = self.client_for(pending)

        replay = replay_client.post('/api/v1/account/deletion-request/', {}, format='json')

        self.assertEqual(first.status_code, 200)
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertEqual(first.data, replay.data)
        pending.refresh_from_db()
        self.assertEqual(pending.token_version, 1)

    def test_deletion_invalidates_the_existing_access_token(self):
        passenger = self.user(12, UserAccount.Role.PASSENGER)
        access, _ = issue_session(passenger)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')

        deletion = client.post('/api/v1/account/deletion-request/', {}, format='json')
        after_invalidation = client.get('/api/v1/auth/me/')

        self.assertEqual(deletion.status_code, 200, deletion.data)
        self.assertEqual(after_invalidation.status_code, 401)

    def test_deletion_rejects_suspended_user(self):
        passenger = self.user(6, UserAccount.Role.PASSENGER)
        passenger.suspended_at = timezone.now()
        passenger.save(update_fields=['suspended_at'])

        response = self.client_for(passenger).post(
            '/api/v1/account/deletion-request/', {}, format='json',
        )

        self.assertEqual(response.status_code, 403)
        passenger.refresh_from_db()
        self.assertEqual(passenger.status, UserAccount.Status.ACTIVE)
        self.assertEqual(passenger.token_version, 0)

    def test_driver_deletion_unassigns_pre_start_pool_and_goes_offline(self):
        self.driver_profile = DriverProfile.objects.get(user=self.driver)
        self.driver_profile.is_online = True
        self.driver_profile.save(update_fields=['is_online'])
        passenger = self.user(7, UserAccount.Role.PASSENGER)
        pool, ride, membership = self.pool_with_ride(passenger)
        second_passenger = self.user(14, UserAccount.Role.PASSENGER)
        second_ride, _ = self.add_pool_member(pool, second_passenger)

        response = self.driver_client.post('/api/v1/account/deletion-request/', {}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.driver.refresh_from_db()
        self.driver_profile.refresh_from_db()
        pool.refresh_from_db()
        ride.refresh_from_db()
        membership.refresh_from_db()
        self.assertEqual(self.driver.status, UserAccount.Status.DELETION_PENDING)
        self.assertEqual(self.driver.token_version, 1)
        self.assertIsNotNone(self.driver.grace_started_at)
        self.assertFalse(self.driver_profile.is_online)
        self.assertEqual(pool.status, Pool.Status.UNASSIGNED)
        self.assertEqual(pool.closed_reason, 'driver account deletion requested')
        self.assertEqual(pool.seats_taken, 0)
        self.assertEqual(ride.status, RideRequest.Status.REQUESTED)
        self.assertEqual(ride.queued_at, pool.closed_at)
        self.assertEqual(membership.close_reason, PoolMembership.CloseReason.UNASSIGNED)
        history = RideStatusHistory.objects.get(
            ride_request=ride,
            from_status=RideRequest.Status.MATCHED,
            to_status=RideRequest.Status.REQUESTED,
        )
        self.assertEqual(history.actor_type, RideStatusHistory.ActorType.DRIVER)
        self.assertEqual(history.changed_by_id, self.driver.pk)
        self.assertEqual(history.reason, 'driver account deletion requested')
        unavailable = Notification.objects.get(
            recipient=passenger,
            type=Notification.Type.PASSENGER_DRIVER_UNAVAILABLE,
            ride_request=ride,
        )
        self.assertIsNone(unavailable.pool_id)
        self.assertEqual(Notification.objects.filter(
            recipient=second_passenger,
            type=Notification.Type.PASSENGER_DRIVER_UNAVAILABLE,
            ride_request=second_ride,
        ).count(), 1)

    def test_deletion_during_started_trip_defers_grace_until_completion(self):
        passenger = self.user(8, UserAccount.Role.PASSENGER)
        pool, ride, _ = self.pool_with_ride(
            passenger,
            pool_status=Pool.Status.STARTED,
            ride_status=RideRequest.Status.STARTED,
        )
        passenger_response = self.client_for(passenger).post(
            '/api/v1/account/deletion-request/', {}, format='json',
        )
        driver_response = self.driver_client.post(
            '/api/v1/account/deletion-request/', {}, format='json',
        )
        self.assertEqual(passenger_response.status_code, 200, passenger_response.data)
        self.assertIsNone(passenger_response.data['data']['grace_started_at'])
        self.assertEqual(driver_response.status_code, 200, driver_response.data)
        self.assertIsNone(driver_response.data['data']['grace_started_at'])

        driver = UserAccount.objects.get(pk=self.driver.pk)
        completion = self.client_for(driver).post(
            f'/api/v1/rides/{ride.pk}/complete/', {}, format='json',
        )

        self.assertEqual(completion.status_code, 200, completion.data)
        passenger.refresh_from_db()
        driver.refresh_from_db()
        self.assertIsNotNone(passenger.grace_started_at)
        self.assertIsNotNone(driver.grace_started_at)

    def test_completion_and_grace_updates_roll_back_together(self):
        passenger = self.user(13, UserAccount.Role.PASSENGER)
        pool, ride, membership = self.pool_with_ride(
            passenger,
            pool_status=Pool.Status.STARTED,
            ride_status=RideRequest.Status.STARTED,
        )
        passenger_response = self.client_for(passenger).post(
            '/api/v1/account/deletion-request/', {}, format='json',
        )
        driver_response = self.driver_client.post(
            '/api/v1/account/deletion-request/', {}, format='json',
        )
        self.assertEqual(passenger_response.status_code, 200, passenger_response.data)
        self.assertEqual(driver_response.status_code, 200, driver_response.data)

        from accounts.services import start_deletion_grace_if_resolved_locked as start_grace

        def fail_for_passenger(user, *, now):
            if user.pk == passenger.pk:
                raise RuntimeError('simulated grace persistence failure')
            return start_grace(user, now=now)

        client = APIClient(raise_request_exception=False)
        client.force_authenticate(user=UserAccount.objects.get(pk=self.driver.pk))
        with patch('rides.api.start_deletion_grace_if_resolved_locked', side_effect=fail_for_passenger):
            response = client.post(f'/api/v1/rides/{ride.pk}/complete/', {}, format='json')

        self.assertEqual(response.status_code, 500)
        ride.refresh_from_db()
        pool.refresh_from_db()
        membership.refresh_from_db()
        passenger.refresh_from_db()
        self.driver.refresh_from_db()
        self.assertEqual(ride.status, RideRequest.Status.STARTED)
        self.assertEqual(pool.status, Pool.Status.STARTED)
        self.assertIsNone(membership.closed_at)
        self.assertIsNone(passenger.grace_started_at)
        self.assertIsNone(self.driver.grace_started_at)

    def test_grace_helper_keeps_interrupted_work_open(self):
        passenger = self.user(11, UserAccount.Role.PASSENGER)
        pool, ride, _ = self.pool_with_ride(
            passenger,
            pool_status=Pool.Status.STARTED,
            ride_status=RideRequest.Status.STARTED,
        )
        interrupted_at = timezone.now()
        RideStatusHistory.objects.create(
            ride_request=ride,
            pool=pool,
            from_status=RideRequest.Status.STARTED,
            to_status=RideRequest.Status.INTERRUPTED,
            actor_type=RideStatusHistory.ActorType.DRIVER,
            changed_by=self.driver,
            reason='Stage 2 test interruption',
        )
        ride.status = RideRequest.Status.INTERRUPTED
        ride.interrupted_at = interrupted_at
        ride.save(update_fields=['status', 'interrupted_at'])
        pool.status = Pool.Status.INTERRUPTED
        pool.save(update_fields=['status'])
        passenger.status = UserAccount.Status.DELETION_PENDING
        passenger.deletion_requested_at = timezone.now()
        passenger.grace_started_at = None
        passenger.save(update_fields=['status', 'deletion_requested_at', 'grace_started_at'])

        from django.db import transaction
        with transaction.atomic():
            locked_passenger = UserAccount.objects.select_for_update(no_key=True, of=('self',)).get(pk=passenger.pk)
            changed = start_deletion_grace_if_resolved_locked(locked_passenger, now=timezone.now())

        passenger.refresh_from_db()
        self.assertFalse(changed)
        self.assertIsNone(passenger.grace_started_at)

    def test_online_requires_valid_coordinates_and_eligible_vehicle(self):
        invalid = self.driver_client.post(
            '/api/v1/driver/availability/online/',
            {'latitude': 91, 'longitude': 90},
            format='json',
        )
        self.assertEqual(invalid.status_code, 400)
        profile = DriverProfile.objects.get(user=self.driver)
        self.assertFalse(profile.is_online)

        self.vehicle.status = Vehicle.Status.SUSPENDED
        self.vehicle.save(update_fields=['status'])
        response = self.driver_client.post(
            '/api/v1/driver/availability/online/',
            {'latitude': 23.7806, 'longitude': 90.4070},
            format='json',
        )
        self.assertEqual(response.status_code, 409)
        profile.refresh_from_db()
        self.assertFalse(profile.is_online)

    def test_online_sets_availability_without_persisting_coordinate(self):
        response = self.driver_client.post(
            '/api/v1/driver/availability/online/',
            {'latitude': 23.7806, 'longitude': 90.4070},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data, {'data': {'availability': 'ONLINE'}, 'meta': {}})
        profile = DriverProfile.objects.get(user=self.driver)
        self.assertTrue(profile.is_online)
        self.assertIsNotNone(profile.online_changed_at)
        self.assertNotIn('latitude', response.data['data'])
        self.assertNotIn('longitude', response.data['data'])

    def test_offline_requires_reason_and_rejects_non_open_pool(self):
        empty_reason = self.driver_client.post(
            '/api/v1/driver/availability/offline/', {'reason': '  '}, format='json',
        )
        self.assertEqual(empty_reason.status_code, 400)

        passenger = self.user(9, UserAccount.Role.PASSENGER)
        pool, ride, membership = self.pool_with_ride(
            passenger,
            pool_status=Pool.Status.ACCEPTED,
            ride_status=RideRequest.Status.ACCEPTED,
        )
        profile = DriverProfile.objects.get(user=self.driver)
        profile.is_online = True
        profile.save(update_fields=['is_online'])

        response = self.driver_client.post(
            '/api/v1/driver/availability/offline/',
            {'reason': 'Driver going offline'},
            format='json',
        )

        self.assertEqual(response.status_code, 409)
        pool.refresh_from_db()
        ride.refresh_from_db()
        membership.refresh_from_db()
        profile.refresh_from_db()
        self.assertEqual(pool.status, Pool.Status.ACCEPTED)
        self.assertEqual(ride.status, RideRequest.Status.ACCEPTED)
        self.assertIsNone(membership.closed_at)
        self.assertTrue(profile.is_online)

    def test_offline_unassigns_open_pool_and_replay_has_no_second_effect(self):
        passenger = self.user(10, UserAccount.Role.PASSENGER)
        pool, ride, membership = self.pool_with_ride(passenger)
        second_passenger = self.user(15, UserAccount.Role.PASSENGER)
        second_ride, _ = self.add_pool_member(pool, second_passenger)
        profile = DriverProfile.objects.get(user=self.driver)
        profile.is_online = True
        profile.save(update_fields=['is_online'])

        first = self.driver_client.post(
            '/api/v1/driver/availability/offline/',
            {'reason': 'Driver going offline'},
            format='json',
        )
        replay = self.driver_client.post(
            '/api/v1/driver/availability/offline/',
            {'reason': 'Driver going offline'},
            format='json',
        )

        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(first.data['data']['availability'], 'OFFLINE')
        self.assertEqual(first.data['data']['unassigned_pool_id'], str(pool.pk))
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertIsNone(replay.data['data']['unassigned_pool_id'])
        self.assertEqual(RideStatusHistory.objects.filter(
            ride_request=ride,
            to_status=RideRequest.Status.REQUESTED,
            reason='Driver going offline',
        ).count(), 1)
        self.assertEqual(Notification.objects.filter(
            recipient=passenger,
            type=Notification.Type.PASSENGER_DRIVER_UNAVAILABLE,
            ride_request=ride,
        ).count(), 1)
        self.assertEqual(Notification.objects.filter(
            recipient=second_passenger,
            type=Notification.Type.PASSENGER_DRIVER_UNAVAILABLE,
            ride_request=second_ride,
        ).count(), 1)
        membership.refresh_from_db()
        self.assertEqual(membership.close_reason, PoolMembership.CloseReason.UNASSIGNED)
