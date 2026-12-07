from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from shapely.geometry import LineString

from accounts.models import DriverProfile, UserAccount
from rides.matching import _create_pool_for_ride, find_compatible
from rides.models import Pool, PoolMembership, RideRequest, RideStatusHistory
from rides.phase2 import plan_pool_route, routes_compatible
from vehicles.models import Vehicle


def _projected_compatibility(candidate_line, member_line):
    candidate = SimpleNamespace(
        pickup_lat=0,
        route_geometry={'type': 'LineString', 'coordinates': [[0, 0], [0.01, 0]]},
    )
    member = SimpleNamespace(
        route_geometry={'type': 'LineString', 'coordinates': [[0, 0.001], [0.01, 0.001]]},
    )
    pool = SimpleNamespace(route_geometry={'type': 'LineString', 'coordinates': []})
    with patch('rides.phase2._project_line', side_effect=[candidate_line, member_line]):
        return routes_compatible(candidate, [member], pool)


def _plan_with_member_distance(member_distance, pooled_distance):
    member = SimpleNamespace(
        pk=11,
        pickup_lat=0.0,
        pickup_lng=0.0,
        dest_lat=0.0,
        dest_lng=0.02,
        distance_m=member_distance,
    )
    candidate = SimpleNamespace(
        pk=12,
        pickup_lat=0.003,
        pickup_lng=0.006,
        dest_lat=0.006,
        dest_lng=0.014,
    )
    pool = SimpleNamespace(route_stops=[
        {'kind': 'PICKUP', 'ride_id': '11', 'latitude': member.pickup_lat, 'longitude': member.pickup_lng},
        {'kind': 'DROPOFF', 'ride_id': '11', 'latitude': member.dest_lat, 'longitude': member.dest_lng},
    ])

    def mock_route(points):
        start = points.index((member.pickup_lat, member.pickup_lng))
        end = points.index((member.dest_lat, member.dest_lng))
        span = end - start
        quotient, remainder = divmod(pooled_distance, span)
        leg_distances = [100] * (len(points) - 1)
        for index in range(start, end):
            leg_distances[index] = quotient + (1 if index - start < remainder else 0)
        return {
            'distance_m': sum(leg_distances),
            'duration_s': len(leg_distances) * 60,
            'geometry': {'type': 'LineString', 'coordinates': [[lng, lat] for lat, lng in points]},
            'legs': [{'distance': value, 'duration': 60} for value in leg_distances],
        }

    with patch('rides.phase2.route', side_effect=mock_route):
        return plan_pool_route(candidate, [member], pool)


class Phase2RouteCompatibilityTests(SimpleTestCase):
    def test_250_metre_buffer_boundary_is_inclusive(self):
        candidate = LineString([(0, 0), (1000, 0)])
        at_boundary = LineString([(0, 250), (1000, 250)])
        outside_boundary = LineString([(0, 250.01), (1000, 250.01)])

        self.assertTrue(_projected_compatibility(candidate, at_boundary))
        self.assertFalse(_projected_compatibility(candidate, outside_boundary))

    def test_overlap_threshold_accepts_60_percent_and_rejects_less(self):
        candidate = LineString([(0, 0), (1000, 0)])
        exactly_sixty_percent = LineString([
            (0, 250), (600, 250), (600, 2000), (1600, 2000),
        ])
        below_sixty_percent = LineString([
            (0, 250), (599, 250), (599, 2000), (1599, 2000),
        ])

        self.assertTrue(_projected_compatibility(candidate, exactly_sixty_percent))
        self.assertFalse(_projected_compatibility(candidate, below_sixty_percent))

    def test_detour_must_stay_within_both_twenty_percent_and_three_kilometres(self):
        self.assertIsNotNone(_plan_with_member_distance(10_000, 12_000))
        self.assertIsNone(_plan_with_member_distance(10_000, 12_001))
        self.assertIsNotNone(_plan_with_member_distance(20_000, 23_000))
        self.assertIsNone(_plan_with_member_distance(20_000, 23_001))

    def test_planner_tries_an_alternative_stop_order_after_detour_rejection(self):
        member = SimpleNamespace(
            pk=11, pickup_lat=0.0, pickup_lng=0.0, dest_lat=0.0, dest_lng=0.02,
            distance_m=5_000,
        )
        candidate = SimpleNamespace(
            pk=12, pickup_lat=0.003, pickup_lng=0.006, dest_lat=0.006, dest_lng=0.014,
        )
        pool = SimpleNamespace(route_stops=[
            {'kind': 'PICKUP', 'ride_id': '11', 'latitude': 0.0, 'longitude': 0.0},
            {'kind': 'DROPOFF', 'ride_id': '11', 'latitude': 0.0, 'longitude': 0.02},
        ])
        calls = []

        def mock_route(points):
            calls.append(points)
            start = points.index((0.0, 0.0))
            end = points.index((0.0, 0.02))
            target = 9_000 if len(calls) == 1 else 5_000
            quotient, remainder = divmod(target, end - start)
            legs = [100] * (len(points) - 1)
            for index in range(start, end):
                legs[index] = quotient + (1 if index - start < remainder else 0)
            return {
                'distance_m': sum(legs),
                'duration_s': len(legs) * 60,
                'geometry': {'type': 'LineString', 'coordinates': [[lng, lat] for lat, lng in points]},
                'legs': [{'distance': value, 'duration': 60} for value in legs],
            }

        with patch('rides.phase2.route', side_effect=mock_route):
            result = plan_pool_route(candidate, [member], pool)

        self.assertIsNotNone(result)
        self.assertGreaterEqual(len(calls), 2)


@override_settings(CHOLOSHARE_MATCHING_PHASE='PHASE2')
class Phase2PoolMatchingTests(TestCase):
    @staticmethod
    def _user(suffix, role):
        return UserAccount.objects.create_user(
            phone=f'+880170008{suffix:04d}',
            full_name=f'Phase 2 matching {role} {suffix}',
            password='phase2-matching-test-Password-82!',
            role=role,
            gender=UserAccount.Gender.FEMALE,
            phone_verified_at=timezone.now(),
        )

    @staticmethod
    def _waiting_ride(passenger, suffix, *, pickup_zone, destination_zone):
        stamp = timezone.now()
        ride = RideRequest.objects.create(
            passenger=passenger,
            status=RideRequest.Status.REQUESTED,
            seats=1,
            pickup_zone=pickup_zone,
            destination_zone=destination_zone,
            pickup_lat='23.780000',
            pickup_lng='90.410000',
            dest_lat='23.790000',
            dest_lng='90.420000',
            pickup_address=f'Phase 2 pickup {suffix}',
            destination_address=f'Phase 2 destination {suffix}',
            distance_m=2_000,
            route_geometry={'type': 'LineString', 'coordinates': [[90.41, 23.78], [90.42, 23.79]]},
            vehicle_preference='PRIVATE_CAR',
            ac_preference='AC',
            pool_preference='ANY',
            payment_method='CASH',
            requested_at=stamp,
            queued_at=stamp,
        )
        RideStatusHistory.objects.create(
            ride_request=ride,
            from_status=None,
            to_status=RideRequest.Status.REQUESTED,
            actor_type=RideStatusHistory.ActorType.PASSENGER,
            changed_by=passenger,
        )
        return ride

    def test_phase2_candidates_ignore_phase1_zone_filter_but_phase1_keeps_it(self):
        driver = self._user(1, UserAccount.Role.DRIVER)
        first_passenger = self._user(2, UserAccount.Role.PASSENGER)
        second_passenger = self._user(3, UserAccount.Role.PASSENGER)
        vehicle = Vehicle.objects.create(
            driver=driver,
            vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Phase 2 matching vehicle',
            ac_type=Vehicle.ACType.AC,
            capacity=3,
        )
        DriverProfile.objects.create(user=driver, is_online=True)
        existing = self._waiting_ride(
            first_passenger, 1, pickup_zone=2, destination_zone=0,
        )
        candidate = self._waiting_ride(
            second_passenger, 2, pickup_zone=0, destination_zone=2,
        )
        pool = Pool.objects.create(
            vehicle_id=vehicle.pk,
            driver_id=driver.pk,
            status=Pool.Status.OPEN,
            capacity_snapshot=3,
            seats_taken=1,
        )
        existing.status = RideRequest.Status.MATCHED
        existing.save(update_fields=['status'])
        RideStatusHistory.objects.create(
            ride_request=existing,
            pool=pool,
            from_status=RideRequest.Status.REQUESTED,
            to_status=RideRequest.Status.MATCHED,
            actor_type=RideStatusHistory.ActorType.SYSTEM,
            changed_by_id=None,
        )
        PoolMembership.objects.create(
            pool=pool,
            ride_request=existing,
            seats=1,
            subtotal_poisha=6_000,
            discount_poisha=0,
            final_poisha=6_000,
        )

        with patch('rides.matching.routes_compatible', return_value=True) as compatible:
            self.assertEqual(find_compatible(candidate), [pool.pk])
            compatible.assert_called_once()

        with override_settings(CHOLOSHARE_MATCHING_PHASE='PHASE1'):
            self.assertEqual(find_compatible(candidate), [])
            candidate.pickup_zone = 2
            candidate.destination_zone = 0
            self.assertEqual(find_compatible(candidate), [pool.pk])

    def test_closest_fresh_driver_snapshot_is_consumed_on_assignment(self):
        passenger = self._user(10, UserAccount.Role.PASSENGER)
        ride = self._waiting_ride(passenger, 10, pickup_zone=None, destination_zone=None)
        near_driver = self._user(11, UserAccount.Role.DRIVER)
        far_driver = self._user(12, UserAccount.Role.DRIVER)
        near_vehicle = Vehicle.objects.create(
            driver=near_driver, vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Nearest snapshot vehicle', ac_type=Vehicle.ACType.AC, capacity=3,
        )
        Vehicle.objects.create(
            driver=far_driver, vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Far snapshot vehicle', ac_type=Vehicle.ACType.AC, capacity=3,
        )
        near_profile = DriverProfile.objects.create(
            user=near_driver, is_online=True,
            online_snapshot_lat='23.780000', online_snapshot_lng='90.411000',
            online_snapshot_at=timezone.now(),
        )
        far_profile = DriverProfile.objects.create(
            user=far_driver, is_online=True,
            online_snapshot_lat='23.780000', online_snapshot_lng='90.430000',
            online_snapshot_at=timezone.now(),
        )

        with patch('rides.matching.timezone.now', return_value=timezone.now()):
            self.assertTrue(_create_pool_for_ride(ride.pk))

        pool = Pool.objects.get(pk=PoolMembership.objects.get(ride_request=ride).pool_id)
        self.assertEqual(pool.driver_id, near_driver.pk)
        near_profile.refresh_from_db()
        far_profile.refresh_from_db()
        self.assertIsNone(near_profile.online_snapshot_lat)
        self.assertIsNone(near_profile.online_snapshot_lng)
        self.assertIsNone(near_profile.online_snapshot_at)
        self.assertIsNotNone(far_profile.online_snapshot_at)
        self.assertTrue(Vehicle.objects.filter(pk=near_vehicle.pk).exists())

    def test_stale_driver_snapshot_is_skipped(self):
        passenger = self._user(20, UserAccount.Role.PASSENGER)
        ride = self._waiting_ride(passenger, 20, pickup_zone=None, destination_zone=None)
        stale_driver = self._user(21, UserAccount.Role.DRIVER)
        fresh_driver = self._user(22, UserAccount.Role.DRIVER)
        Vehicle.objects.create(
            driver=stale_driver, vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Stale snapshot vehicle', ac_type=Vehicle.ACType.AC, capacity=3,
        )
        Vehicle.objects.create(
            driver=fresh_driver, vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Fresh snapshot vehicle', ac_type=Vehicle.ACType.AC, capacity=3,
        )
        now = timezone.now()
        stale_profile = DriverProfile.objects.create(
            user=stale_driver, is_online=True,
            online_snapshot_lat='23.780000', online_snapshot_lng='90.411000',
            online_snapshot_at=now - timedelta(minutes=3),
        )
        DriverProfile.objects.create(
            user=fresh_driver, is_online=True,
            online_snapshot_lat='23.780000', online_snapshot_lng='90.412000',
            online_snapshot_at=now,
        )

        with patch('rides.matching.timezone.now', return_value=now):
            self.assertTrue(_create_pool_for_ride(ride.pk))

        pool = Pool.objects.get(pk=PoolMembership.objects.get(ride_request=ride).pool_id)
        self.assertEqual(pool.driver_id, fresh_driver.pk)
        stale_profile.refresh_from_db()
        self.assertEqual(str(stale_profile.online_snapshot_lat), '23.780000')
