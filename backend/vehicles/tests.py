from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import UserAccount
from vehicles.models import Vehicle


class VehicleRegistrationTests(TestCase):
    def setUp(self):
        self.driver = UserAccount.objects.create_user(
            phone='+8801700000001',
            full_name='Vehicle Test Driver',
            password='test-password',
            role=UserAccount.Role.DRIVER,
            gender=UserAccount.Gender.MALE,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.driver)

    def test_driver_can_register_private_car_with_model_name(self):
        response = self.client.post(
            '/api/v1/vehicles/',
            {
                'vehicle_type': Vehicle.VehicleType.PRIVATE_CAR,
                'model_name': 'Toyota Axio',
                'capacity': 4,
                'ac_type': Vehicle.ACType.AC,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['data']['model_name'], 'Toyota Axio')
        self.assertTrue(
            Vehicle.objects.filter(driver=self.driver, model_name='Toyota Axio').exists()
        )

    def test_driver_can_save_updated_vehicle_model_name(self):
        vehicle = Vehicle.objects.create(
            driver=self.driver,
            vehicle_type=Vehicle.VehicleType.PRIVATE_CAR,
            model_name='Toyota Corolla',
            capacity=4,
            ac_type=Vehicle.ACType.AC,
        )

        response = self.client.patch(
            '/api/v1/vehicles/me/',
            {
                'model_name': 'Toyota Axio',
                'vehicle_type': Vehicle.VehicleType.PRIVATE_CAR,
                'capacity': 4,
                'ac_type': Vehicle.ACType.AC,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['data']['model_name'], 'Toyota Axio')
        vehicle.refresh_from_db()
        self.assertEqual(vehicle.model_name, 'Toyota Axio')

    def test_driver_can_register_without_a_model_name(self):
        response = self.client.post(
            '/api/v1/vehicles/',
            {
                'vehicle_type': Vehicle.VehicleType.PRIVATE_CAR,
                'capacity': 4,
                'ac_type': Vehicle.ACType.AC,
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['data']['model_name'], '')
