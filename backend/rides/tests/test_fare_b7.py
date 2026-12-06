from django.test import SimpleTestCase

from rides.matching import fare_poisha


class FareB7Tests(SimpleTestCase):
    def test_source_examples_use_integer_poisha_and_pool_discount(self):
        self.assertEqual(fare_poisha(2000, 1), (6000, 0, 6000))
        self.assertEqual(fare_poisha(2000, 2), (6000, 1200, 4800))
        self.assertEqual(fare_poisha(4000, 2), (9000, 1800, 7200))

    def test_distance_component_rounds_half_up_without_float_currency(self):
        self.assertEqual(fare_poisha(1, 1), (3002, 0, 3002))
        self.assertEqual(fare_poisha(333, 1), (3500, 0, 3500))

    def test_invalid_fare_inputs_are_rejected(self):
        for distance_m, active_members in ((0, 1), (-1, 1), (True, 1), (1000, 0), (1000, True)):
            with self.subTest(distance_m=distance_m, active_members=active_members):
                with self.assertRaises(ValueError):
                    fare_poisha(distance_m, active_members)
