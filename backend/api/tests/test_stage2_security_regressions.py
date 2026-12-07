from contextlib import nullcontext
from queue import Queue
from threading import Barrier, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import UserAccount
from adminops.models import SecurityEvent
from adminops.api import AdminUsersView
from api.permissions import FULL, TRIP_RESOLUTION
from api.tokens import issue_session, rotate_refresh
from rides.api import RideFareView, RideMarkPaidView, RidePaymentMethodView
from rides.models import Pool, RideRequest


class Stage2SessionAndRequestRegressionTests(TestCase):
    def setUp(self):
        self.user = UserAccount.objects.create_user(
            phone='+8801700000001',
            full_name='Unverified Passenger',
            password='regression-test-password-12!',
            role=UserAccount.Role.PASSENGER,
            gender=UserAccount.Gender.FEMALE,
        )

    def test_unverified_passenger_cannot_login_or_receive_refresh_cookie(self):
        response = APIClient().post(
            '/api/v1/auth/login/',
            {'phone_number': self.user.phone, 'password': 'regression-test-password-12!'},
            format='json',
        )
        self.assertNotEqual(response.status_code, 200)
        self.assertNotIn('cholo_refresh', response.cookies)

    def test_unverified_passenger_access_jwt_is_rejected(self):
        refresh = RefreshToken.for_user(self.user)
        refresh['token_version'] = self.user.token_version
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

        response = client.get('/api/v1/auth/me/')

        self.assertEqual(response.status_code, 401)

    def test_safe_get_bootstraps_csrf_cookie_without_adding_a_route(self):
        client = APIClient(enforce_csrf_checks=True)

        response = client.get('/api/v1/auth/login/', secure=True)

        self.assertEqual(response.status_code, 405)
        self.assertIn('csrftoken', response.cookies)
        self.assertEqual(bool(response.cookies['csrftoken']['secure']), settings.CSRF_COOKIE_SECURE)

    def test_development_http_logout_accepts_the_bootstrapped_csrf_cookie(self):
        client = APIClient(enforce_csrf_checks=True)
        client.get('/api/v1/auth/login/')
        csrf = client.cookies['csrftoken'].value

        response = client.generic(
            'POST', '/api/v1/auth/logout/', data=b'',
            content_type='application/json', secure=False,
            HTTP_X_CSRFTOKEN=csrf,
        )

        self.assertEqual(response.status_code, 204, response.content)

    def test_logout_revokes_only_the_current_device_session(self):
        self.user.phone_verified_at = timezone.now()
        self.user.save(update_fields=['phone_verified_at'])
        token_version = self.user.token_version
        access, refresh = issue_session(self.user)
        other_access, other_refresh = issue_session(self.user)
        client = APIClient(enforce_csrf_checks=True)
        client.get('/api/v1/auth/login/')
        csrf = client.cookies['csrftoken'].value
        client.cookies[settings.REFRESH_COOKIE_NAME] = refresh
        client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {access}',
            HTTP_X_CSRFTOKEN=csrf,
        )

        rotation_response = client.generic(
            'POST', '/api/v1/auth/refresh/', data=b'',
            content_type='application/json', HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(rotation_response.status_code, 200, rotation_response.content)
        rotated_access = rotation_response.json()['data']['access_token']
        rotated_refresh = client.cookies[settings.REFRESH_COOKIE_NAME].value
        original_access_client = APIClient()
        original_access_client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')
        original_access_response = original_access_client.get('/api/v1/auth/me/')
        client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {rotated_access}',
            HTTP_X_CSRFTOKEN=csrf,
        )
        # A logout request can race with refresh rotation and still carry the
        # just-revoked cookie. Its signed session ID must revoke the family.
        client.cookies[settings.REFRESH_COOKIE_NAME] = refresh

        logout_response = client.generic(
            'POST', '/api/v1/auth/logout/', data=b'',
            content_type='application/json', HTTP_X_CSRFTOKEN=csrf,
        )
        protected_response = client.get('/api/v1/auth/me/')
        original_after_logout = original_access_client.get('/api/v1/auth/me/')
        client.cookies[settings.REFRESH_COOKIE_NAME] = rotated_refresh
        refresh_response = client.generic(
            'POST', '/api/v1/auth/refresh/', data=b'',
            content_type='application/json', HTTP_X_CSRFTOKEN=csrf,
        )

        other_client = APIClient(enforce_csrf_checks=True)
        other_client.get('/api/v1/auth/login/')
        other_csrf = other_client.cookies['csrftoken'].value
        other_client.cookies[settings.REFRESH_COOKIE_NAME] = other_refresh
        other_client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {other_access}',
            HTTP_X_CSRFTOKEN=other_csrf,
        )
        other_protected_response = other_client.get('/api/v1/auth/me/')
        other_refresh_response = other_client.generic(
            'POST', '/api/v1/auth/refresh/', data=b'',
            content_type='application/json', HTTP_X_CSRFTOKEN=other_csrf,
        )

        self.assertEqual(original_access_response.status_code, 200, original_access_response.content)
        self.assertEqual(logout_response.status_code, 204, logout_response.content)
        self.assertEqual(protected_response.status_code, 401)
        self.assertEqual(original_after_logout.status_code, 401)
        self.assertEqual(refresh_response.status_code, 401, refresh_response.content)
        self.assertEqual(other_protected_response.status_code, 200, other_protected_response.content)
        self.assertEqual(other_refresh_response.status_code, 200, other_refresh_response.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.token_version, token_version)

    def test_production_cookie_settings_remain_secure(self):
        with override_settings(CSRF_COOKIE_SECURE=True, REFRESH_COOKIE_SECURE=True):
            client = APIClient(enforce_csrf_checks=True)
            csrf_response = client.get('/api/v1/auth/login/', secure=True)
            self.assertTrue(csrf_response.cookies['csrftoken']['secure'])

    def test_cross_origin_frontend_proxy_requires_explicit_csrf_trust(self):
        client = APIClient(enforce_csrf_checks=True)
        client.get('/admin/login/')
        csrf = client.cookies['csrftoken'].value
        request = {
            'phone_number': self.user.phone,
            'password': 'wrong-password-is-not-the-csrf-test',
        }

        with override_settings(CSRF_TRUSTED_ORIGINS=[]):
            untrusted = client.post(
                '/api/v1/auth/login/', request, format='json',
                HTTP_ORIGIN='http://127.0.0.1:5174', HTTP_X_CSRFTOKEN=csrf,
            )
        with override_settings(CSRF_TRUSTED_ORIGINS=['http://127.0.0.1:5174']):
            trusted = client.post(
                '/api/v1/auth/login/', request, format='json',
                HTTP_ORIGIN='http://127.0.0.1:5174', HTTP_X_CSRFTOKEN=csrf,
            )

        self.assertEqual(untrusted.status_code, 403)
        self.assertIn('CSRF', untrusted.content.decode())
        self.assertEqual(trusted.status_code, 403)
        self.assertIn('Phone number or password is incorrect.', trusted.content.decode())

    def test_refresh_and_logout_reject_non_empty_bodies(self):
        client = APIClient()

        refresh_response = client.post('/api/v1/auth/refresh/', {'unexpected': True}, format='json')
        logout_response = client.post('/api/v1/auth/logout/', {'unexpected': True}, format='json')
        empty_array_refresh = client.post('/api/v1/auth/refresh/', [], format='json')

        self.assertEqual(refresh_response.status_code, 400)
        self.assertEqual(logout_response.status_code, 400)
        self.assertEqual(empty_array_refresh.status_code, 400)

    def test_denied_authenticated_admin_route_records_security_event(self):
        client = APIClient()
        client.force_authenticate(user=self.user)

        response = client.get('/api/v1/admin/users/')

        self.assertEqual(response.status_code, 403)
        event = SecurityEvent.objects.get(
            ip='127.0.0.1', endpoint='/api/v1/admin/users/',
        )
        self.assertEqual(event.event_type, SecurityEvent.EventType.ADMIN_ENDPOINT_DENIED)
        self.assertEqual(event.user_id, self.user.pk)
        self.assertEqual(event.admin_denied_count, 1)

    def test_admin_user_list_requires_exactly_one_context_filter(self):
        admin = UserAccount.objects.create_superuser(
            phone='+8801700000003', full_name='Review Admin', password='local-admin-pass-123!',
        )
        client = APIClient()
        client.force_authenticate(user=admin)

        missing = client.get('/api/v1/admin/users/')
        both = client.get('/api/v1/admin/users/?ride_id=12&pool_id=4')

        self.assertEqual(missing.status_code, 400)
        self.assertEqual(both.status_code, 400)

    @patch('adminops.api.cursor_page', return_value=([SimpleNamespace(
        pk=20, full_name='Direct Passenger', role='PASSENGER', status='ACTIVE',
        suspended_at=None,
    )], None))
    @patch('adminops.api.UserAccount.objects.filter')
    @patch('adminops.api.Pool.objects.filter')
    @patch('adminops.api.PoolMembership.objects.filter')
    @patch('adminops.api.RideRequest.objects.filter')
    def test_admin_ride_filter_limits_collection_to_direct_participants(
        self, ride_filter, membership_filter, pool_filter, users_filter, page,
    ):
        admin = UserAccount.objects.create_superuser(
            phone='+8801700000004', full_name='Review Admin 2', password='local-admin-pass-123!',
        )
        ride_filter.return_value.only.return_value.first.return_value = SimpleNamespace(
            pk=12, passenger_id=20,
        )
        first_membership_query = MagicMock()
        first_membership_query.values_list.return_value = [4]
        passenger_query = MagicMock()
        passenger_query.values_list.return_value = [20, 21]
        membership_filter.side_effect = [first_membership_query, passenger_query]
        pool_filter.return_value.values_list.return_value = [30]
        users_filter.return_value = object()
        request = APIRequestFactory().get('/api/v1/admin/users/?ride_id=12')
        force_authenticate(request, user=admin)

        response = AdminUsersView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        query = users_filter.call_args.args[0]
        self.assertEqual(query.connector, 'OR')
        self.assertEqual(query.children, [('pk', 20), ('pk__in', [20, 21]), ('pk__in', [30])])
        page.assert_called_once()


class Stage2RestrictedRideRegressionTests(TestCase):
    def setUp(self):
        self.passenger = SimpleNamespace(
            pk=7, role=UserAccount.Role.PASSENGER, status=UserAccount.Status.ACTIVE,
            is_authenticated=True,
        )
        self.driver = SimpleNamespace(
            pk=9, role=UserAccount.Role.DRIVER, status=UserAccount.Status.ACTIVE,
            is_authenticated=True,
        )
        self.factory = APIRequestFactory()

    @patch('api.permissions.access_mode', return_value=TRIP_RESOLUTION)
    @patch('rides.api.access_mode', return_value=TRIP_RESOLUTION)
    @patch('rides.api.can_resolve_ride', return_value=False)
    @patch('rides.api.transaction.atomic', return_value=nullcontext())
    @patch('rides.api.RideRequest.objects.select_for_update')
    @patch('rides.api.PoolMembership.objects.filter')
    def test_restricted_passenger_cannot_change_payment_for_non_qualifying_ride(
        self, membership_filter, ride_lock, _atomic, _can_resolve, _ride_mode, _permission_mode,
    ):
        ride = SimpleNamespace(
            pk=21, status=RideRequest.Status.STARTED, passenger_id=self.passenger.pk,
            payment_method='CASH',
        )
        ride_lock.return_value.get.return_value = ride
        membership_filter.return_value.order_by.return_value.first.return_value = None
        request = self.factory.patch(
            '/api/v1/rides/21/payment-method/', {'payment_method': 'BKASH'}, format='json',
        )
        force_authenticate(request, user=self.passenger)

        response = RidePaymentMethodView.as_view()(request, ride_id=21)

        self.assertEqual(response.status_code, 404)

    @patch('api.permissions.access_mode', return_value=TRIP_RESOLUTION)
    @patch('rides.api.access_mode', return_value=TRIP_RESOLUTION)
    @patch('rides.api.can_resolve_ride', return_value=False)
    @patch('rides.api.RideRequest.objects.filter')
    @patch('rides.api.PoolMembership.objects.filter')
    def test_restricted_passenger_cannot_read_non_qualifying_historical_fare(
        self, membership_filter, ride_filter, _can_resolve, _ride_mode, _permission_mode,
    ):
        ride = SimpleNamespace(pk=22, passenger_id=self.passenger.pk, status='COMPLETED')
        ride_filter.return_value.first.return_value = ride
        membership_filter.return_value.order_by.return_value.first.return_value = SimpleNamespace(
            pool=SimpleNamespace(driver_id=self.driver.pk),
        )
        request = self.factory.get('/api/v1/rides/22/fare/')
        force_authenticate(request, user=self.passenger)

        response = RideFareView.as_view()(request, ride_id=22)

        self.assertEqual(response.status_code, 404)

    @patch('api.permissions.access_mode', return_value=TRIP_RESOLUTION)
    @patch('rides.api.access_mode', return_value=TRIP_RESOLUTION)
    @patch('rides.api.transaction.atomic', return_value=nullcontext())
    @patch('rides.api.RideRequest.objects.select_for_update')
    @patch('rides.api.PoolMembership.objects.select_for_update')
    def test_restricted_driver_cannot_mark_paid_outside_resolving_pool(
        self, membership_lock, ride_lock, _atomic, _ride_mode, _permission_mode,
    ):
        ride = SimpleNamespace(pk=23, status=RideRequest.Status.COMPLETED)
        membership = SimpleNamespace(
            pool=SimpleNamespace(driver_id=self.driver.pk, status=Pool.Status.OPEN),
            payment_status='UNPAID',
        )
        ride_lock.return_value.filter.return_value.first.return_value = ride
        membership_lock.return_value.select_related.return_value.filter.return_value.order_by.return_value.first.return_value = membership
        request = self.factory.post('/api/v1/rides/23/mark-paid/', data={}, format='json')
        force_authenticate(request, user=self.driver)

        response = RideMarkPaidView.as_view()(request, ride_id=23)

        self.assertEqual(response.status_code, 404)


class Stage2RefreshRotationConcurrencyTests(TransactionTestCase):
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

    def test_one_refresh_token_cannot_be_rotated_twice_concurrently(self):
        user = UserAccount.objects.create_user(
            phone='+8801700000002',
            full_name='Verified Passenger',
            password='regression-test-password-12!',
            role=UserAccount.Role.PASSENGER,
            gender=UserAccount.Gender.FEMALE,
            phone_verified_at=timezone.now(),
        )
        _, raw_refresh = issue_session(user)
        barrier = Barrier(2)
        results = Queue()

        def rotate():
            from django.db import close_old_connections
            from rest_framework.exceptions import AuthenticationFailed

            close_old_connections()
            barrier.wait()
            try:
                result = rotate_refresh(raw_refresh)
                results.put(('success', result[1]))
            except AuthenticationFailed:
                results.put(('rejected', None))
            except Exception as exc:  # surfaced as a test assertion, not swallowed
                results.put(('error', repr(exc)))
            finally:
                close_old_connections()

        workers = [Thread(target=rotate) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=20)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        outcomes = [results.get_nowait() for _ in workers]
        self.assertEqual(sum(result[0] == 'success' for result in outcomes), 1, outcomes)
        self.assertEqual(sum(result[0] == 'rejected' for result in outcomes), 1, outcomes)
