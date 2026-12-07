import re
from contextlib import redirect_stderr
from datetime import timedelta
from io import StringIO

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import OtpChallenge, UserAccount
from accounts.otp_delivery import DevelopmentConsoleOtpSink


@override_settings(
    DEBUG=True,
    OTP_DELIVERY_MODE='SIMULATED',
    OTP_DELIVERY_BACKEND='accounts.otp_delivery.DevelopmentConsoleOtpSink',
    OTP_DEVELOPMENT_SINK_ENABLED=True,
    CACHES={
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'development-otp-flow-tests',
        },
    },
)
class DevelopmentOtpFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.phone = '+8801700098765'
        self.password = 'Development-OTP-Flow-Password-73!'

    def test_console_code_completes_verified_registration_and_allows_login(self):
        registration = self.client.post(
            '/api/v1/auth/register/',
            {
                'full_name': 'Development OTP User',
                'phone_number': self.phone,
                'password': self.password,
                'gender': UserAccount.Gender.FEMALE,
                'role': UserAccount.Role.PASSENGER,
            },
            format='json',
        )
        self.assertEqual(registration.status_code, 202, registration.data)

        # An unverified account cannot sign in, even though the password is correct.
        self.client.get('/admin/login/', secure=True)
        csrf_token = self.client.cookies['csrftoken'].value
        before_verification = self.client.post(
            '/api/v1/auth/login/',
            {'phone_number': self.phone, 'password': self.password},
            format='json', secure=True,
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(before_verification.status_code, 403)

        terminal = StringIO()
        with redirect_stderr(terminal):
            requested = self.client.post(
                '/api/v1/auth/otp/request/',
                {'phone_number': self.phone, 'purpose': OtpChallenge.Purpose.PHONE_VERIFICATION},
                format='json',
            )
        self.assertEqual(requested.status_code, 201, requested.data)
        self.assertEqual(requested.data['data']['delivery_mode'], OtpChallenge.DeliveryMode.SIMULATED)

        output = terminal.getvalue()
        match = re.search(
            rf'\[CHOLOSHARE DEVELOPMENT OTP\] purpose=PHONE_VERIFICATION '
            rf'phone={re.escape(self.phone)} code=(\S+)',
            output,
        )
        self.assertIsNotNone(match, output)
        code = match.group(1)

        verified = self.client.post(
            '/api/v1/auth/otp/verify/',
            {'operation_handle': requested.data['data']['operation_handle'], 'code': code},
            format='json',
        )
        self.assertEqual(verified.status_code, 200, verified.data)
        result = verified.data['data']
        self.assertIn('registration_token', result)
        self.assertEqual(
            OtpChallenge.objects.get(pk=result['challenge_id']).consumed_at is not None,
            True,
        )
        challenge = OtpChallenge.objects.get(pk=result['challenge_id'])
        self.assertEqual(challenge.expires_at - challenge.created_at, timedelta(minutes=5))
        self.assertEqual(challenge.wrong_attempts, 0)

        completed = self.client.post(
            '/api/v1/auth/registration/complete/',
            {'challenge_id': result['challenge_id']},
            format='json',
            HTTP_AUTHORIZATION=f"Bearer {result['registration_token']}",
        )
        self.assertEqual(completed.status_code, 200, completed.data)
        account = UserAccount.objects.get(phone=self.phone)
        self.assertIsNotNone(account.phone_verified_at)

        self.client.get('/admin/login/', secure=True)
        csrf_token = self.client.cookies['csrftoken'].value
        login = self.client.post(
            '/api/v1/auth/login/',
            {'phone_number': self.phone, 'password': self.password},
            format='json', secure=True,
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(login.status_code, 200, login.data)
        self.assertTrue(login.data['data'].get('access_token'))
        self.assertTrue(account.phone_verified_at)

    def test_five_incorrect_attempts_invalidate_the_simulated_challenge(self):
        UserAccount.objects.create_user(
            phone=self.phone, full_name='Development OTP User',
            password=self.password, role=UserAccount.Role.PASSENGER,
            gender=UserAccount.Gender.FEMALE,
        )
        terminal = StringIO()
        with redirect_stderr(terminal):
            requested = self.client.post(
                '/api/v1/auth/otp/request/',
                {'phone_number': self.phone, 'purpose': OtpChallenge.Purpose.PHONE_VERIFICATION},
                format='json',
            )
        self.assertEqual(requested.status_code, 201, requested.data)

        operation_handle = requested.data['data']['operation_handle']
        for _ in range(5):
            rejected = self.client.post(
                '/api/v1/auth/otp/verify/',
                {'operation_handle': operation_handle, 'code': 'incorrect-code'},
                format='json',
            )
            self.assertEqual(rejected.status_code, 400)

        challenge = OtpChallenge.objects.get(user__phone=self.phone)
        self.assertEqual(challenge.wrong_attempts, 5)
        self.assertIsNotNone(challenge.invalidated_at)
        valid_code = re.search(r'code=(\S+)', terminal.getvalue()).group(1)
        rejected = self.client.post(
            '/api/v1/auth/otp/verify/',
            {'operation_handle': operation_handle, 'code': valid_code},
            format='json',
        )
        self.assertEqual(rejected.status_code, 400)

    @override_settings(DEBUG=False, OTP_DEVELOPMENT_SINK_ENABLED=True)
    def test_console_sink_never_exposes_codes_outside_debug_mode(self):
        terminal = StringIO()
        with redirect_stderr(terminal), self.assertRaises(RuntimeError):
            DevelopmentConsoleOtpSink().deliver(
                phone=self.phone, code='must-not-appear', purpose='PHONE_VERIFICATION',
            )
        self.assertEqual(terminal.getvalue(), '')
