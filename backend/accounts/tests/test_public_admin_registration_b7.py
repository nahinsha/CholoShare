from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import OtpChallenge, UserAccount


class PublicAdminRegistrationB7Tests(TestCase):
    def test_admin_role_registration_is_rejected_without_account_or_challenge(self):
        phone = '+8801700065001'
        response = APIClient().post(
            '/api/v1/auth/register/',
            {
                'full_name': 'Forbidden Public Admin',
                'phone_number': phone,
                'password': 'Registration-B7-Password-82!',
                'gender': UserAccount.Gender.FEMALE,
                'role': UserAccount.Role.ADMIN,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(UserAccount.objects.filter(phone=phone).count(), 0)
        self.assertEqual(OtpChallenge.objects.filter(user__phone=phone).count(), 0)
        self.assertIn('role', response.data['error']['fields'])
