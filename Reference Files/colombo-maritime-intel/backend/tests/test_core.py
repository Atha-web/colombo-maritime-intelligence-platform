import unittest
from datetime import datetime, timezone

from app.prediction import baseline_eta, haversine_nm
from app.providers import is_commercial_vessel, normalize_vesselfinder_record


class VesselClassificationTests(unittest.TestCase):
    def test_container_ship_is_commercial(self):
        self.assertTrue(is_commercial_vessel("Container ship", 70))

    def test_yacht_is_not_commercial(self):
        self.assertFalse(is_commercial_vessel("Pleasure yacht"))

    def test_unknown_type_is_not_assumed_commercial(self):
        self.assertFalse(is_commercial_vessel("Unknown"))


class ProviderNormalizationTests(unittest.TestCase):
    def test_vesselfinder_record_normalizes_identifiers_and_position(self):
        item = normalize_vesselfinder_record({
            "AIS": {
                "IMO": 9876543, "MMSI": 123456789, "NAME": "TEST CONTAINER",
                "TYPE": 70, "LATITUDE": "6.95", "LONGITUDE": "79.85",
                "SPEED": "12.3", "TIMESTAMP": "2026-11-18 12:00:00 UTC",
            }
        })
        self.assertEqual(item["imo"], "9876543")
        self.assertEqual(item["mmsi"], "123456789")
        self.assertTrue(item["is_commercial"])
        self.assertAlmostEqual(item["latitude"], 6.95)
        self.assertEqual(item["observed_at"].tzinfo, timezone.utc)


class EtaBaselineTests(unittest.TestCase):
    def test_colombo_reference_distance_is_near_zero(self):
        self.assertLess(haversine_nm(6.9514, 79.8478, 6.9514, 79.8478), 0.001)

    def test_eta_requires_usable_speed(self):
        result = baseline_eta(7.0, 80.0, 0.0)
        self.assertFalse(result["available"])

    def test_eta_provides_disclaimer(self):
        result = baseline_eta(8.0, 82.0, 12.0)
        self.assertTrue(result["available"])
        self.assertIn("not account", result["disclaimer"])
        datetime.fromisoformat(result["predicted_arrival_utc"])


if __name__ == "__main__":
    unittest.main()
