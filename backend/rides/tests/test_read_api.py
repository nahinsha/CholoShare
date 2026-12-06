from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import DriverProfile, UserAccount
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from vehicles.models import Vehicle


class RideAndPoolReadApiTests(TestCase):
    password = 'local-read-api-Test-Password-88!'

    def setUp(self):
        self.driver = self.user(1, UserAccount.Role.DRIVER, 'Driver One')
        DriverProfile.objects.create(user=self.driver, is_online=True)
        self.vehicle = Vehicle.objects.create(
            driver=self.driver,
            vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Blue Sedan',
            ac_type=Vehicle.ACType.AC,
            capacity=3,
        )
        self.passenger = self.user(2, UserAccount.Role.PASSENGER, 'Passenger One')
        self.other_passenger = self.user(3, UserAccount.Role.PASSENGER, 'Passenger Two')
        self.client = self.client_for(self.passenger)
        self.pool = self.create_pool(status=Pool.Status.ACCEPTED)
        self.ride, self.membership = self.add_member(
            self.pool, self.passenger, status=RideRequest.Status.ACCEPTED,
            share_phone=True,
        )
        self.other_ride, self.other_membership = self.add_member(
            self.pool, self.other_passenger, status=RideRequest.Status.ACCEPTED,
        )

    def user(self, suffix, role, name):
        return UserAccount.objects.create_user(
            phone=f'+88018001{suffix:04d}',
            full_name=name,
            password=self.password,
            role=role,
            gender=UserAccount.Gender.FEMALE,
            phone_verified_at=timezone.now(),
        )

    @staticmethod
    def client_for(user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def create_pool(self, *, status=Pool.Status.OPEN):
        return Pool.objects.create(
            vehicle_id=self.vehicle.pk,
            driver_id=self.driver.pk,
            status=status,
            capacity_snapshot=3,
            seats_taken=0,
        )

    def add_member(self, pool, passenger, *, status=RideRequest.Status.MATCHED, share_phone=False):
        ride = RideRequest.objects.create(
            passenger=passenger,
            status=RideRequest.Status.REQUESTED,
            seats=1,
            pickup_lat='23.780000',
            pickup_lng='90.410000',
            dest_lat='23.790000',
            dest_lng='90.420000',
            pickup_address='Pickup address',
            destination_address='Destination address',
            distance_m=2000,
            vehicle_preference='PRIVATE_CAR',
            ac_preference='AC',
            pool_preference='ANY',
            payment_method='CASH',
            share_phone=share_phone,
        )
        RideStatusHistory.objects.create(
            ride_request=ride,
            from_status=None,
            to_status=RideRequest.Status.REQUESTED,
            actor_type=RideStatusHistory.ActorType.PASSENGER,
            changed_by=passenger,
        )
        transitions = [
            RideRequest.Status.MATCHED,
            RideRequest.Status.ACCEPTED,
            RideRequest.Status.DRIVER_ARRIVED,
            RideRequest.Status.STARTED,
        ]
        previous = RideRequest.Status.REQUESTED
        for target in transitions[:transitions.index(status) + 1]:
            ride.status = target
            ride.save(update_fields=['status'])
            RideStatusHistory.objects.create(
                ride_request=ride,
                pool=pool,
                from_status=previous,
                to_status=target,
                actor_type=(
                    RideStatusHistory.ActorType.SYSTEM
                    if target == RideRequest.Status.MATCHED
                    else RideStatusHistory.ActorType.DRIVER
                ),
                changed_by=(None if target == RideRequest.Status.MATCHED else self.driver),
            )
            previous = target
        membership = PoolMembership.objects.create(
            pool=pool,
            ride_request=ride,
            seats=1,
            subtotal_poisha=6000,
            discount_poisha=1200,
            final_poisha=4800,
        )
        pool.seats_taken += 1
        pool.save(update_fields=['seats_taken'])
        return ride, membership

    def cancel_pool(self, pool, ride, membership):
        stamp = timezone.now()
        previous = ride.status
        ride.status = RideRequest.Status.CANCELLED
        ride.ended_at = stamp
        ride.save(update_fields=['status', 'ended_at'])
        RideStatusHistory.objects.create(
            ride_request=ride,
            pool=pool,
            from_status=previous,
            to_status=RideRequest.Status.CANCELLED,
            actor_type=RideStatusHistory.ActorType.PASSENGER,
            changed_by=ride.passenger,
            reason='passenger cancellation',
        )
        membership.closed_at = stamp
        membership.close_reason = PoolMembership.CloseReason.CANCELLED
        membership.save(update_fields=['closed_at', 'close_reason'])
        if PoolMembership.objects.filter(pool=pool, closed_at__isnull=True).exists():
            pool.seats_taken -= membership.seats
            pool.save(update_fields=['seats_taken'])
        else:
            pool.status = Pool.Status.CANCELLED
            pool.closed_at = stamp
            pool.closed_by_type = Pool.CloserType.PASSENGER
            pool.closed_by_user_id = ride.passenger_id
            pool.seats_taken = 0
            pool.save(update_fields=[
                'status', 'closed_at', 'closed_by_type', 'closed_by_user_id', 'seats_taken',
            ])

    def test_ride_list_is_subject_scoped_and_uses_opaque_cursor(self):
        own = self.client.get('/api/v1/rides/')
        self.assertEqual(own.status_code, 200, own.data)
        self.assertEqual([row['id'] for row in own.data['data']], [str(self.ride.pk)])

        response = self.client_for(self.driver).get('/api/v1/rides/?limit=1')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data['data']), 1)
        self.assertIsNotNone(response.data['meta']['next_cursor'])
        self.assertNotIn('passenger_name', response.data['data'][0])
        self.assertNotIn('pickup', response.data['data'][0])

        second = self.client_for(self.driver).get(
            '/api/v1/rides/', {'cursor': response.data['meta']['next_cursor'], 'limit': 1},
        )
        self.assertEqual(second.status_code, 200, second.data)
        self.assertNotEqual(response.data['data'][0]['id'], second.data['data'][0]['id'])
        self.assertEqual(
            {response.data['data'][0]['id'], second.data['data'][0]['id']},
            {str(self.ride.pk), str(self.other_ride.pk)},
        )

        denied_filter = self.client.get('/api/v1/rides/?passenger_id=1')
        self.assertEqual(denied_filter.status_code, 400)

    def test_ride_detail_passenger_projection_limits_copassenger_fields(self):
        own = self.client.get(f'/api/v1/rides/{self.ride.pk}/')
        self.assertEqual(own.status_code, 200, own.data)
        self.assertEqual(own.data['data']['fare']['subtotal_poisha'], 6000)
        self.assertEqual(own.data['data']['fare']['discount_poisha'], 1200)
        self.assertEqual(own.data['data']['fare']['final_poisha'], 4800)
        self.assertEqual(own.data['data']['driver']['name'], self.driver.full_name)
        self.assertEqual(own.data['data']['driver']['vehicle']['name'], self.vehicle.model_name)
        self.assertEqual(own.data['data']['driver']['phone_number'], self.driver.phone)
        self.assertEqual(own.data['data']['pickup']['address'], 'Pickup address')
        self.assertEqual(own.data['data']['co_passengers'], [
            {'passenger_name': self.other_passenger.full_name, 'seats': 1},
        ])
        self.assertNotIn('gender', own.data['data']['driver'])

        co_passenger = self.client.get(f'/api/v1/rides/{self.other_ride.pk}/')
        self.assertEqual(co_passenger.status_code, 200, co_passenger.data)
        self.assertEqual(co_passenger.data['data'], {
            'passenger_name': self.other_passenger.full_name,
            'seats': 1,
        })

    def test_driver_ride_detail_exposes_only_allowed_member_fields(self):
        response = self.client_for(self.driver).get(f'/api/v1/rides/{self.ride.pk}/')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['data']['passenger_name'], self.passenger.full_name)
        self.assertEqual(response.data['data']['fare'], {
            'final_poisha': 4800,
            'payment_status': 'UNPAID',
        })
        self.assertEqual(response.data['data']['passenger_phone_number'], self.passenger.phone)
        self.assertIn('pickup', response.data['data'])
        self.assertNotIn('gender', response.data['data'])
        self.assertNotIn('discount_poisha', response.data['data']['fare'])

    def test_ride_detail_hides_unrelated_resources_and_terminal_locations(self):
        unrelated = self.user(4, UserAccount.Role.PASSENGER, 'Unrelated')
        missing = self.client_for(unrelated).get(f'/api/v1/rides/{self.ride.pk}/')
        self.assertEqual(missing.status_code, 404)

        self.cancel_pool(self.pool, self.ride, self.membership)
        terminal = self.client.get(f'/api/v1/rides/{self.ride.pk}/')
        self.assertEqual(terminal.status_code, 200, terminal.data)
        self.assertNotIn('pickup', terminal.data['data'])
        self.assertNotIn('destination', terminal.data['data'])
        self.assertEqual(terminal.data['data']['driver']['name'], self.driver.full_name)
        self.assertNotIn('phone_number', terminal.data['data']['driver'])
        self.assertEqual(terminal.data['data']['fare']['amount_due_poisha'], 0)
        self.assertNotIn('passenger_phone_number', terminal.data['data'])
        self.assertEqual(terminal.data['data']['co_passengers'], [])

    def test_assigned_pool_list_is_driver_scoped_and_online_only(self):
        driver_client = self.client_for(self.driver)
        response = driver_client.get('/api/v1/pools/assigned/')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['data'], [{
            'id': str(self.pool.pk),
            'status': Pool.Status.ACCEPTED,
            'created_at': response.data['data'][0]['created_at'],
        }])

        DriverProfile.objects.filter(user=self.driver).update(is_online=False)
        offline = driver_client.get('/api/v1/pools/assigned/')
        self.assertEqual(offline.status_code, 200, offline.data)
        self.assertEqual(offline.data['data'], [])

        other_driver = self.user(5, UserAccount.Role.DRIVER, 'Other Driver')
        self.assertEqual(self.client_for(other_driver).get('/api/v1/pools/assigned/').data['data'], [])

    def test_pool_detail_uses_passenger_projection_and_hides_foreign_pool(self):
        response = self.client.get(f'/api/v1/pools/{self.pool.pk}/')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['data']['own_seats'], 1)
        self.assertEqual(response.data['data']['own_fare']['discount_poisha'], 1200)
        self.assertEqual(response.data['data']['driver']['name'], self.driver.full_name)
        self.assertEqual(response.data['data']['driver']['vehicle']['capacity'], 3)
        self.assertEqual(response.data['data']['driver']['phone_number'], self.driver.phone)

        unrelated = self.user(6, UserAccount.Role.PASSENGER, 'Unrelated')
        hidden = self.client_for(unrelated).get(f'/api/v1/pools/{self.pool.pk}/')
        self.assertEqual(hidden.status_code, 404)
        other_driver = self.user(8, UserAccount.Role.DRIVER, 'Other Driver')
        hidden_driver = self.client_for(other_driver).get(f'/api/v1/pools/{self.pool.pk}/')
        self.assertEqual(hidden_driver.status_code, 404)

    def test_pool_member_projection_respects_each_viewers_allowlist(self):
        response = self.client.get(f'/api/v1/pools/{self.pool.pk}/members/')
        self.assertEqual(response.status_code, 200, response.data)
        own = next(item for item in response.data['data'] if item.get('ride_id') == str(self.ride.pk))
        copassenger = next(
            item for item in response.data['data']
            if item.get('passenger_name') == self.other_passenger.full_name
        )
        self.assertEqual(own['fare']['discount_poisha'], 1200)
        self.assertEqual(copassenger, {
            'passenger_name': self.other_passenger.full_name,
            'seats': 1,
        })

        driver = self.client_for(self.driver).get(f'/api/v1/pools/{self.pool.pk}/members/')
        self.assertEqual(driver.status_code, 200, driver.data)
        driver_item = next(item for item in driver.data['data'] if item['ride_id'] == str(self.ride.pk))
        self.assertEqual(driver_item['fare'], {
            'final_poisha': 4800,
            'payment_status': 'UNPAID',
        })
        self.assertEqual(driver_item['passenger_phone_number'], self.passenger.phone)
        self.assertIn('pickup', driver_item)
        self.assertNotIn('discount_poisha', driver_item['fare'])

    def test_pool_member_access_is_hidden_and_ended_members_are_not_returned(self):
        unrelated = self.user(7, UserAccount.Role.PASSENGER, 'Unrelated')
        hidden = self.client_for(unrelated).get(f'/api/v1/pools/{self.pool.pk}/members/')
        self.assertEqual(hidden.status_code, 404)
        other_driver = self.user(9, UserAccount.Role.DRIVER, 'Other Driver')
        hidden_driver = self.client_for(other_driver).get(f'/api/v1/pools/{self.pool.pk}/members/')
        self.assertEqual(hidden_driver.status_code, 404)

        self.cancel_pool(self.pool, self.ride, self.membership)
        self.cancel_pool(self.pool, self.other_ride, self.other_membership)
        driver = self.client_for(self.driver).get(f'/api/v1/pools/{self.pool.pk}/members/')
        self.assertEqual(driver.status_code, 200, driver.data)
        self.assertEqual(driver.data['data'], [])

    def test_restricted_driver_reads_only_qualifying_ride_and_cannot_poll_assignments(self):
        self.pool.status = Pool.Status.STARTED
        self.pool.save(update_fields=['status'])
        self.ride.status = RideRequest.Status.DRIVER_ARRIVED
        self.ride.save(update_fields=['status'])
        RideStatusHistory.objects.create(
            ride_request=self.ride,
            pool=self.pool,
            from_status=RideRequest.Status.ACCEPTED,
            to_status=RideRequest.Status.DRIVER_ARRIVED,
            actor_type=RideStatusHistory.ActorType.DRIVER,
            changed_by=self.driver,
        )
        self.ride.status = RideRequest.Status.STARTED
        self.ride.save(update_fields=['status'])
        RideStatusHistory.objects.create(
            ride_request=self.ride,
            pool=self.pool,
            from_status=RideRequest.Status.DRIVER_ARRIVED,
            to_status=RideRequest.Status.STARTED,
            actor_type=RideStatusHistory.ActorType.DRIVER,
            changed_by=self.driver,
        )
        self.driver.status = UserAccount.Status.DELETION_PENDING
        self.driver.deletion_requested_at = timezone.now()
        self.driver.grace_started_at = None
        self.driver.save(update_fields=['status', 'deletion_requested_at', 'grace_started_at'])

        client = self.client_for(self.driver)
        rides = client.get('/api/v1/rides/')
        self.assertEqual(rides.status_code, 200, rides.data)
        self.assertEqual([row['id'] for row in rides.data['data']], [str(self.ride.pk)])
        self.assertEqual(client.get('/api/v1/pools/assigned/').status_code, 403)
        self.assertEqual(client.get(f'/api/v1/pools/{self.pool.pk}/').status_code, 200)
