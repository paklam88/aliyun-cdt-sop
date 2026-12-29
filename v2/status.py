#!/usr/bin/env python3
"""Read-only V2 status: CDT quota pools, managed ECS state and decisions."""
import json

from aliyun_common import load_config, make_client
from v2.cdt_usage import safe_threshold, scope_for_region
from v2.keepalive import describe_instance, query_usage_by_scope, target_instances


def main():
    defaults, accounts = load_config()
    cdt_api_region = defaults.get("cdt_api_region_id") or "cn-hongkong"
    report = {"cdt_api_region_id": cdt_api_region, "accounts": []}

    for key, acc in accounts.items():
        if not acc.get("access_key_id"):
            continue
        client, default_region = make_client(acc, defaults)
        item = {"account_alias": key, "instances": []}
        try:
            usage = query_usage_by_scope(client, cdt_api_region)
            item["cdt_usage_gb"] = usage
        except Exception as exc:
            item["cdt_error"] = str(exc)
            report["accounts"].append(item)
            continue

        try:
            targets = target_instances(acc, client, default_region)
        except Exception as exc:
            item["instance_error"] = str(exc)
            report["accounts"].append(item)
            continue

        for target in targets:
            region = target.get("region_id") or default_region
            scope = scope_for_region(region)
            threshold = safe_threshold(
                target.get("traffic_threshold_gb")
                if target.get("traffic_threshold_gb") is not None
                else defaults.get("traffic_threshold_gb"),
                scope,
            )
            info = describe_instance(client, region, target["instance_id"])
            used = usage[scope]
            item["instances"].append({
                "instance_id": target["instance_id"],
                "region_id": region,
                "quota_scope": scope,
                "usage_gb": round(used, 3),
                "threshold_gb": threshold,
                "percent_of_threshold": round(used / threshold * 100, 1),
                "status": info.get("Status") if info else "NotFound",
                "stopped_mode": info.get("StoppedMode") if info else None,
                "eip_bound": bool(info and info.get("EipAddress", {}).get("IpAddress")),
            })
        report["accounts"].append(item)

    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
