import unittest
from unittest.mock import patch

from v2 import keepalive


class KeepaliveSafetyTests(unittest.TestCase):
    def test_unknown_usage_requests_stopcharging(self):
        info = {"Status": "Running", "EipAddress": {}}
        calls = []
        with patch.object(keepalive, "describe_instance", return_value=info), \
             patch.object(keepalive, "ecs", side_effect=lambda c,a,**kw: calls.append((a,kw))), \
             patch.object(keepalive, "wait_for_status", return_value={"Status":"Stopped","StoppedMode":"StopCharging"}):
            self.assertTrue(keepalive.stop_charging(object(), "cn-hongkong", "i-test"))
        self.assertEqual(calls[0][0], "StopInstances")
        self.assertEqual(calls[0][1]["StoppedMode"], "StopCharging")

    def test_no_fallback_to_ordinary_stop(self):
        info = {"Status": "Running"}
        with patch.object(keepalive, "describe_instance", return_value=info), \
             patch.object(keepalive, "ecs", side_effect=RuntimeError("unsupported")) as api:
            with self.assertRaises(RuntimeError):
                keepalive.stop_charging(object(), "cn-hongkong", "i-test")
        self.assertEqual(api.call_count, 1)
        self.assertEqual(api.call_args.kwargs["StoppedMode"], "StopCharging")

    def test_missing_instance_is_not_recreated(self):
        with patch.object(keepalive, "describe_instance", return_value=None), \
             patch.object(keepalive, "ecs") as api:
            self.assertFalse(keepalive.stop_charging(object(), "cn-hongkong", "i-gone"))
        api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
