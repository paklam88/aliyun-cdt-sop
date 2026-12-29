import unittest

from v2.cdt_usage import (
    TrafficDataError, bytes_to_decimal_gb, parse_total_bytes,
    safe_threshold, usage_percent,
)


class CdtUsageTests(unittest.TestCase):
    def test_sums_traffic_details(self):
        response = {"TrafficDetails": [{"Traffic": 1_000_000_000}, {"Traffic": 2_500_000_000}]}
        self.assertEqual(parse_total_bytes(response), 3_500_000_000)
        self.assertEqual(bytes_to_decimal_gb(3_500_000_000), 3.5)

    def test_empty_details_is_zero_only_when_field_exists(self):
        self.assertEqual(parse_total_bytes({"TrafficDetails": []}), 0)
        with self.assertRaises(TrafficDataError):
            parse_total_bytes({})

    def test_rejects_missing_or_invalid_traffic(self):
        invalid = [
            {"TrafficDetails": [None]},
            {"TrafficDetails": [{}]},
            {"TrafficDetails": [{"Traffic": "10"}]},
            {"TrafficDetails": [{"Traffic": True}]},
            {"TrafficDetails": [{"Traffic": -1}]},
            {"TrafficDetails": [{"Traffic": 1.5}]},
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                with self.assertRaises(TrafficDataError):
                    parse_total_bytes(payload)

    def test_threshold_is_clamped(self):
        self.assertEqual(safe_threshold(None), 160.0)
        self.assertEqual(safe_threshold(180), 160.0)
        self.assertEqual(safe_threshold(120), 120.0)

    def test_threshold_rejects_bad_values(self):
        for value in ("not-a-number", 0, -1, float("inf")):
            with self.subTest(value=value):
                with self.assertRaises(TrafficDataError):
                    safe_threshold(value)

    def test_percentage(self):
        self.assertEqual(usage_percent(80, 160), 50.0)


if __name__ == "__main__":
    unittest.main()
