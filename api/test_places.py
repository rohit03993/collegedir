import unittest

from api.places import resolve_place, resolve_stream


PLACES = {
    "states": ["Delhi", "Uttar Pradesh"],
    "cities": {
        "Delhi": ["New Delhi"],
        "Uttar Pradesh": ["Lucknow", "Noida"],
    },
    "streams": ["Engineering", "Management"],
}


class PlaceChoiceTest(unittest.TestCase):
    def test_state_and_city_use_the_catalogue_spelling(self):
        self.assertEqual(
            resolve_place(PLACES, "uttar pradesh", "lucknow", "", ""),
            ("Uttar Pradesh", "Lucknow"),
        )

    def test_unknown_state_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_place(PLACES, "UP", "Lucknow", "", "")

    def test_city_from_another_state_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_place(PLACES, "Delhi", "Lucknow", "Delhi", "New Delhi")

    def test_existing_city_can_stay_until_it_is_changed(self):
        self.assertEqual(
            resolve_place(PLACES, "Delhi", "Old Delhi", "Delhi", "Old Delhi"),
            ("Delhi", "Old Delhi"),
        )

    def test_stream_uses_the_existing_name(self):
        self.assertEqual(resolve_stream(PLACES["streams"], "engineering", ""), "Engineering")


if __name__ == "__main__":
    unittest.main()
