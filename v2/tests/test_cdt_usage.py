import unittest

from v2.cdt_usage import (
    TrafficDataError, bytes_to_decimal_gb, parse_scope_bytes,
    safe_threshold, scope_for_region, scope_usage_gb, usage_percent,
)


class CdtUsageTests(unittest.TestCase):
    def test_splits_mainland_and_overseas_quotas(self):
        response = {
            "TrafficDetails": [
                {"BusinessRegionId": "cn-guangzhou", "Traffic": 1_000_000_000},
                {"BusinessRegionId": "cn-hongkong", "Traffic": 2_000_000_000},
                {"BusinessRegionId": "ap-northeast-1", "Traffic": 500_000_000},
            ]
        }
        self.assertEqual(
            parse_scope_bytes(response),
            {"mainland": 1_000_000_000, "overseas": 2_500_000_000},
        )
        self.assertEqual(scope_usage_gb(response), {"mainland": 1.0, "overseas": 2.5})

    def test_region_scope(self):
        self.assertEqual(scope_for_region("cn-hangzhou"), "mainland")
        self.assertEqual(scope_for_region("cn-hongkong"), "overseas")
        self.assertEqual(scope_for_region("ap-southeast-1"), "overseas")
        with self.assertRaises(TrafficDataError):
            scope_for_region("")

    def test_rejects_missing_or_invalid_fields(self):
        invalid = [
            None,
            {},
            {"TrafficDetails": None},
            {"TrafficDetails": [None]},
            {"TrafficDetails": [{}]},
            {"TrafficDetails": [{"Traffic": 10}]},
            {"TrafficDetails": [{"BusinessRegionId": "cn-hangzhou", "Traffic": "10"}]},
            {"TrafficDetails": [{"BusinessRegionId": "cn-hangzhou", "Traffic": True}]},
            {"TrafficDetails": [{"BusinessRegionId": "cn-hangzhou", "Traffic": -1}]},
            {"TrafficDetails": [{"BusinessRegionId": "cn-hangzhou", "Traffic": 1.5}]},
            {"TrafficDetails": [{"BusinessRegionId": "", "Traffic": 10}]},
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                with self.assertRaises(TrafficDataError):
                    parse_scope_bytes(payload)

    def test_decimal_gb(self):
        self.assertEqual(bytes_to_decimal_gb(3_500_000_000), 3.5)

    def test_thresholds_are_scoped_and_clamped(self):
        self.assertEqual(safe_threshold(None, "mainland"), 16.0)
        self.assertEqual(safe_threshold(None, "overseas"), 180.0)
        self.assertEqual(safe_threshold(180, "overseas"), 180.0)
        self.assertEqual(safe_threshold(195, "overseas"), 195.0)
        self.assertEqual(safe_threshold(250, "overseas"), 200.0)
        self.assertEqual(safe_threshold(30, "mainland"), 20.0)
        self.assertEqual(safe_threshold(10, "mainland"), 10.0)

    def test_threshold_rejects_bad_values(self):
        for value in ("not-a-number", 0, -1, float("inf")):
            with self.subTest(value=value):
                with self.assertRaises(TrafficDataError):
                    safe_threshold(value, "overseas")

    def test_percentage(self):
        self.assertEqual(usage_percent(80, 160), 50.0)


if __name__ == "__main__":
    unittest.main()
