import unittest
from unittest.mock import patch

import provision


class ProvisionSafetyTests(unittest.TestCase):
    def test_vswitch_persists_under_account_key(self):
        state = {"vpc_id": "vpc-test"}
        client = object()
        with patch.object(provision, "vpc", return_value={
            "VSwitches": {"VSwitch": [{"VSwitchId": "vsw-test"}]}
        }), patch.object(provision, "wait"), patch.object(provision, "save_state") as save:
            result = provision.ensure_vswitch(
                client, "cn-hongkong", state, "account-main", "cn-hongkong-b"
            )
        self.assertEqual(result, "vsw-test")
        self.assertEqual(state["vswitch_cn-hongkong-b"], "vsw-test")
        save.assert_called_once_with("account-main", state)

    def test_security_group_has_no_public_ingress_by_default(self):
        state = {"vpc_id": "vpc-test"}
        calls = []

        def fake_ecs(client, action, **kwargs):
            calls.append(action)
            if action == "DescribeSecurityGroups":
                return {"SecurityGroups": {"SecurityGroup": []}}
            if action == "CreateSecurityGroup":
                return {"SecurityGroupId": "sg-test"}
            raise AssertionError(f"unexpected ECS action: {action}")

        with patch.object(provision, "ecs", side_effect=fake_ecs), \
             patch.object(provision, "save_state"):
            result = provision.ensure_sg(object(), "cn-hongkong", state, "account-main")
        self.assertEqual(result, "sg-test")
        self.assertNotIn("AuthorizeSecurityGroup", calls)

    def test_public_ssh_cidr_is_rejected(self):
        state = {"vpc_id": "vpc-test"}
        calls = []

        def fake_ecs(client, action, **kwargs):
            calls.append(action)
            if action == "DescribeSecurityGroups":
                return {"SecurityGroups": {"SecurityGroup": []}}
            if action == "CreateSecurityGroup":
                return {"SecurityGroupId": "sg-test"}
            raise AssertionError(f"unexpected ECS action: {action}")

        with patch.object(provision, "ecs", side_effect=fake_ecs), \
             patch.object(provision, "save_state"):
            with self.assertRaises(SystemExit):
                provision.ensure_sg(
                    object(), "cn-hongkong", state, "account-main", "0.0.0.0/0"
                )
        self.assertNotIn("AuthorizeSecurityGroup", calls)

    def test_unsupported_spot_stop_mode_does_not_fallback_to_terminate(self):
        state = {}
        calls = []

        def fake_ecs(client, action, **kwargs):
            calls.append((action, kwargs))
            raise RuntimeError("SpotInterruptionBehavior unsupported")

        with patch.object(provision, "instance_info", return_value=None), \
             patch.object(provision, "ecs", side_effect=fake_ecs), \
             patch.object(provision, "save_state"), \
             patch.object(provision, "ApiError", (RuntimeError,)), \
             patch.object(provision, "err_str", return_value="SpotInterruptionBehavior unsupported"):
            with self.assertRaises(RuntimeError):
                provision.ensure_instance(
                    object(), "cn-hongkong", state, "account-main",
                    "cn-hongkong-b", "ecs.test", "m-test",
                    "cloud_essd", 1, "PL0", "vsw-test", "sg-test", "key-test",
                )
        self.assertEqual([item[0] for item in calls], ["RunInstances"])
        self.assertNotEqual(calls[0][1]["SpotInterruptionBehavior"], "Terminate")

    def test_eip_rebinds_only_after_old_instance_is_absent(self):
        state = {"eip_id": "eip-test", "eip_ip": "203.0.113.5"}
        calls = []

        def fake_vpc(client, action, **kwargs):
            calls.append(action)
            if action == "DescribeEipAddresses":
                return {"EipAddresses": {"EipAddress": [{
                    "Status": "InUse", "InstanceId": "i-old",
                }]}}
            return {}

        with patch.object(provision, "vpc", side_effect=fake_vpc), \
             patch.object(provision, "instance_info", return_value=None), \
             patch.object(provision, "wait"):
            result = provision.ensure_eip(
                object(), "cn-hongkong", state, "account-main", "i-new"
            )
        self.assertEqual(result, ("eip-test", "203.0.113.5"))
        self.assertIn("UnassociateEipAddress", calls)
        self.assertIn("AssociateEipAddress", calls)

    def test_eip_is_not_stolen_from_existing_old_instance(self):
        state = {"eip_id": "eip-test", "eip_ip": "203.0.113.5"}
        calls = []

        def fake_vpc(client, action, **kwargs):
            calls.append(action)
            if action == "DescribeEipAddresses":
                return {"EipAddresses": {"EipAddress": [{
                    "Status": "InUse", "InstanceId": "i-old",
                }]}}
            return {}

        with patch.object(provision, "vpc", side_effect=fake_vpc), \
             patch.object(provision, "instance_info", return_value={"InstanceId": "i-old"}):
            with self.assertRaises(SystemExit):
                provision.ensure_eip(
                    object(), "cn-hongkong", state, "account-main", "i-new"
                )
        self.assertNotIn("UnassociateEipAddress", calls)


if __name__ == "__main__":
    unittest.main()
