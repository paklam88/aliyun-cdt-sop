import unittest
from unittest.mock import patch

from v2 import keepalive


FREE = {"AllocationId": "eip-test", "Status": "Available", "IpAddress": "203.0.113.5"}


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
            "eip_id": "eip-test",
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
             patch.object(keepalive, "pinned_eip", return_value=FREE), \
             patch("provision.ensure_instance") as create, \
             patch.object(keepalive, "reuse_pinned_eip") as bind:
            self.assertFalse(keepalive.recreate_missing_instance(
                acc, object(), "cn-hongkong", dry_run=True
            ))
        create.assert_not_called()
        bind.assert_not_called()

    def test_opt_in_recreation_reuses_saved_resources_and_rebinds_eip(self):
        state = {
            "eip_id": "eip-test",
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
             patch.object(keepalive, "pinned_eip", return_value=FREE), \
             patch("provision.ensure_instance", return_value="i-new") as create, \
             patch.object(keepalive, "reuse_pinned_eip") as bind:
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
        state = {"eip_id": "eip-test", "instance_id": "i-test"}
        with patch.object(keepalive, "describe_instance", side_effect=[info, info]), \
             patch.object(keepalive, "load_state", return_value=state), \
             patch.object(keepalive, "reuse_pinned_eip") as bind:
            self.assertTrue(keepalive.start_instance(
                object(), "cn-hongkong", "i-test", acc={"key": "main"},
                defaults={"auto_recreate_missing": True},
            ))
        bind.assert_called_once()


    def test_no_purchase_or_detach_on_bad_state(self):
        for state, rows in [
            ({}, []), ({"eip_id": "eip-test"}, []),
            ({"eip_id": "eip-test"}, [FREE, FREE]),
            ({"eip_id": "eip-test"}, [dict(FREE, AllocationId="eip-other")]),
            ({"eip_id": "eip-test"}, [dict(FREE, Status="InUse", InstanceId="i-other")]),
        ]:
            result = {"EipAddresses": {"EipAddress": rows}}
            with patch.object(keepalive, "vpc", return_value=result) as api, patch("provision.ensure_eip") as legacy:
                with self.assertRaises(RuntimeError):
                    keepalive.reuse_pinned_eip(None, "cn-hongkong", state, "i-test")
                legacy.assert_not_called()
                for call in api.call_args_list:
                    self.assertEqual(call.args[1], "DescribeEipAddresses")

    def test_repeat_recovery_binds_only_once(self):
        row = FREE.copy()
        writes = []

        def rpc(client, action, **kwargs):
            self.assertEqual(kwargs["AllocationId"], "eip-test")
            if action == "DescribeEipAddresses":
                return {"EipAddresses": {"EipAddress": [row]}}
            writes.append(action)
            row.update(Status="InUse", InstanceId=kwargs["InstanceId"])

        with patch.object(keepalive, "vpc", side_effect=rpc), patch.object(
            keepalive, "describe_instance", return_value={"Status": "Running"}
        ):
            for _ in range(10):
                keepalive.reuse_pinned_eip(None, "cn-hongkong", {"eip_id": "eip-test"}, "i-test")
        self.assertEqual(writes, ["AssociateEipAddress"])


if __name__ == "__main__":
    unittest.main()
