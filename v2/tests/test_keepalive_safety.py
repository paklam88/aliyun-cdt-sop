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
        self.assertEqual(calls[0][1]["InstanceId.1"], "i-test")
        self.assertNotIn("InstanceIds", calls[0][1])

    def test_start_uses_indexed_rpc_parameter(self):
        with patch.object(keepalive, "describe_instance", return_value={"Status": "Stopped"}), \
             patch.object(keepalive, "ecs") as api, \
             patch.object(keepalive, "wait_for_status", return_value={
                 "Status": "Running", "EipAddress": {"IpAddress": "203.0.113.8"}
             }):
            self.assertTrue(keepalive.start_instance(object(), "cn-hongkong", "i-test"))
        self.assertEqual(api.call_args.args[1], "StartInstances")
        self.assertEqual(api.call_args.kwargs["InstanceId.1"], "i-test")
        self.assertNotIn("InstanceIds", api.call_args.kwargs)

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

    def test_recreation_is_dry_run_without_cloud_writes(self):
        state = {
            "zone": "cn-hongkong-b",
            "instance_type": "ecs.test",
            "image": "m-test",
            "disk": "cloud_essd/1GiB/PL0",
            "sg_id": "sg-test",
            "keypair": "key-test",
            "vswitch_cn-hongkong-b": "vsw-test",
        }
        acc = {"key": "main"}
        with patch.object(keepalive, "load_state", return_value=state), \
             patch("provision.ensure_instance") as create, \
             patch("provision.ensure_eip") as bind:
            self.assertFalse(keepalive.recreate_missing_instance(
                acc, object(), "cn-hongkong", dry_run=True
            ))
        create.assert_not_called()
        bind.assert_not_called()

    def test_opt_in_recreation_reuses_saved_resources_and_rebinds_eip(self):
        state = {
            "zone": "cn-hongkong-b",
            "instance_type": "ecs.test",
            "image": "m-test",
            "disk": "cloud_essd/1GiB/PL0",
            "sg_id": "sg-test",
            "keypair": "key-test",
            "vswitch_cn-hongkong-b": "vsw-test",
        }
        acc = {"key": "main"}
        with patch.object(keepalive, "load_state", return_value=state), \
             patch("provision.ensure_instance", return_value="i-new") as create, \
             patch("provision.ensure_eip", return_value=("eip-test", "203.0.113.5")) as bind:
            self.assertTrue(keepalive.recreate_missing_instance(
                acc, object(), "cn-hongkong", dry_run=False
            ))
        create.assert_called_once()
        bind.assert_called_once()

    def test_auto_recreate_rejects_explicit_multi_instance_config(self):
        acc = {"key": "main", "instances": [{"instance_id": "i-one"}]}
        with self.assertRaises(RuntimeError):
            keepalive.recreate_missing_instance(acc, object(), "cn-hongkong")

    def test_opt_in_retries_missing_eip_binding(self):
        info = {"Status": "Running", "EipAddress": {}}
        state = {"eip_id": "eip-test"}
        with patch.object(keepalive, "describe_instance", side_effect=[info, info]), \
             patch.object(keepalive, "load_state", return_value=state), \
             patch("provision.ensure_eip") as bind:
            self.assertTrue(keepalive.start_instance(
                object(), "cn-hongkong", "i-test", acc={"key": "main"},
                defaults={"auto_recreate_missing": True},
            ))
        bind.assert_called_once()


if __name__ == "__main__":
    unittest.main()
