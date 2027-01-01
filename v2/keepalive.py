#!/usr/bin/env python3
"""Fail-safe CDT keepalive controller V2."""
import argparse
import fcntl
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aliyun_common import (  # noqa: E402
    STATE_DIR, call, ecs, load_config, load_state, make_client, save_state, vpc,
)
from v2.cdt_usage import (  # noqa: E402
    TrafficDataError, scope_for_region, safe_threshold,
    scope_usage_gb, usage_percent,
)

LOG = logging.getLogger("cdt-v2")
RECOVERY_VALID_READS = 3
CDT_RETRIES = 3
STOP_TIMEOUT_SECONDS = 120
POLL_SECONDS = 5


def acquire_lock():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    handle = (STATE_DIR / ".keepalive-v2.lock").open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except BlockingIOError:
        handle.close()
        return None


def query_usage_by_scope(client, cdt_api_region):
    last_error = None
    for attempt in range(CDT_RETRIES):
        try:
            response = call(
                client, "cdt.aliyuncs.com", "2021-08-13",
                "ListCdtInternetTraffic", RegionId=cdt_api_region,
            )
            return scope_usage_gb(response)
        except Exception as exc:
            last_error = exc
            if attempt + 1 < CDT_RETRIES:
                time.sleep(2 ** attempt)
    raise TrafficDataError(f"CDT usage unavailable after {CDT_RETRIES} attempts: {last_error}")


def target_instances(acc, client, region):
    configured = acc.get("instances") or []
    targets = []
    for item in configured:
        if isinstance(item, dict) and item.get("instance_id"):
            targets.append({
                "instance_id": item["instance_id"],
                "traffic_threshold_gb": item.get("traffic_threshold_gb"),
                "region_id": item.get("region_id") or region,
            })

    if not targets:
        state = load_state(acc)
        if state.get("instance_id"):
            targets = [{
                "instance_id": state["instance_id"],
                "traffic_threshold_gb": None,
                "region_id": region,
            }]

    if not targets:
        response = ecs(
            client, "DescribeInstances", RegionId=region,
            InstanceName="cdt-hk", PageSize=100,
        )
        instances = response.get("Instances", {}).get("Instance", [])
        targets = [
            {
                "instance_id": item["InstanceId"],
                "traffic_threshold_gb": None,
                "region_id": region,
            }
            for item in instances if item.get("InstanceName") == "cdt-hk"
        ]

    unique = {}
    for item in targets:
        unique[item["instance_id"]] = item
    return list(unique.values())


def describe_instance(client, region, instance_id):
    response = ecs(
        client, "DescribeInstances", RegionId=region,
        InstanceIds=[instance_id],
    )
    instances = response.get("Instances", {}).get("Instance", [])
    return instances[0] if instances else None


def wait_for_status(client, region, instance_id, wanted, timeout=STOP_TIMEOUT_SECONDS):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = describe_instance(client, region, instance_id)
        if last and last.get("Status") == wanted:
            return last
        time.sleep(POLL_SECONDS)
    status = last.get("Status") if last else "NotFound"
    raise TimeoutError(f"{instance_id} did not reach {wanted}; last status={status}")


def persist_guard(acc, **updates):
    state = load_state(acc)
    guard = state.setdefault("v2_guard", {})
    guard.update(updates)
    save_state(acc, state)
    return guard


def guard_state(acc):
    return load_state(acc).get("v2_guard", {})


def stop_charging(client, region, instance_id, dry_run=False, reason="threshold"):
    info = describe_instance(client, region, instance_id)
    if not info:
        LOG.error("%s: ECS instance not found; automatic recreation is disabled", instance_id)
        return False

    status = info.get("Status")
    if status == "Stopped":
        stopped_mode = info.get("StoppedMode")
        if stopped_mode == "StopCharging":
            LOG.info("%s: already stopped in StopCharging mode", instance_id)
            return True
        LOG.warning(
            "%s: already Stopped but StopCharging cannot be confirmed (StoppedMode=%r); "
            "leaving it stopped and requiring manual billing-mode verification",
            instance_id, stopped_mode,
        )
        return False

    if status != "Running":
        LOG.warning("%s: status=%s; no stop action issued", instance_id, status)
        return False

    LOG.warning("%s: requesting StopCharging; reason=%s", instance_id, reason)
    if dry_run:
        return True

    # Never fall back to ordinary StopInstances: it may continue charging compute.
    ecs(
        client, "StopInstances", RegionId=region,
        StoppedMode="StopCharging", **{"InstanceId.1": instance_id},
    )
    final_info = wait_for_status(client, region, instance_id, "Stopped")
    stopped_mode = final_info.get("StoppedMode")
    if stopped_mode == "StopCharging":
        LOG.info("%s: stopped; DescribeInstances confirms StopCharging", instance_id)
        return True
    LOG.error(
        "%s: status is Stopped but DescribeInstances did not confirm StopCharging "
        "(StoppedMode=%r); verify billing mode in the ECS console",
        instance_id, stopped_mode,
    )
    return False


def pinned_eip(client, region, state):
    allocation = state.get("eip_id")
    if not isinstance(allocation, str) or not allocation.startswith("eip-") or "," in allocation:
        raise RuntimeError("one saved eip_id required; automatic allocation disabled")
    result = vpc(client, "DescribeEipAddresses", RegionId=region, AllocationId=allocation)
    rows = result["EipAddresses"]["EipAddress"]
    if len(rows) != 1 or rows[0].get("AllocationId") != allocation:
        raise RuntimeError("saved EIP missing or ambiguous; refusing replacement")
    row = rows[0]
    if not row.get("IpAddress") or state.get("eip_ip") not in (None, "", row["IpAddress"]):
        raise RuntimeError("saved EIP address mismatch")
    return row


def reuse_pinned_eip(client, region, state, iid):
    row = pinned_eip(client, region, state)
    if row.get("Status") == "InUse" and row.get("InstanceId") == iid:
        return
    if row.get("Status") != "Available" or row.get("InstanceId"):
        raise RuntimeError("pinned EIP unavailable; will not detach or replace it")
    info = describe_instance(client, region, iid)
    if not info or (info.get("EipAddress") or {}).get("IpAddress"):
        raise RuntimeError("target ECS missing or already has an EIP")
    vpc(client, "AssociateEipAddress", RegionId=region, AllocationId=row["AllocationId"],
        InstanceId=iid, InstanceType="EcsInstance")
    for _ in range(12):
        row = pinned_eip(client, region, state)
        if row.get("Status") == "InUse" and row.get("InstanceId") == iid:
            return
        time.sleep(POLL_SECONDS)
    raise RuntimeError("pinned EIP association not confirmed")


def recreate_missing_instance(acc, client, region, dry_run=False):
    if acc.get("instances"):
        raise RuntimeError(
            "auto_recreate_missing currently supports the single state-managed cdt-hk instance only; "
            "explicit multi-instance config requires manual provisioning"
        )
    state = load_state(acc)
    required = ("zone", "instance_type", "image", "disk", "sg_id", "keypair")
    missing = [name for name in required if not state.get(name)]
    if missing:
        raise RuntimeError("cannot recreate ECS; state is missing: " + ", ".join(missing))

    row = pinned_eip(client, region, state)
    if row.get("Status") != "Available" or row.get("InstanceId"):
        raise RuntimeError("pinned EIP unavailable; skipping ECS creation")
    zone = state["zone"]
    vswitch = state.get(f"vswitch_{zone}")
    if not vswitch:
        raise RuntimeError(f"cannot recreate ECS; state is missing vswitch_{zone}")

    if dry_run:
        LOG.warning("dry-run: would recreate missing ECS and re-associate its EIP; no resources created")
        return False

    disk_parts = state["disk"].split("/")
    if len(disk_parts) != 3:
        raise RuntimeError(f"unrecognized stored disk configuration: {state['disk']}")
    disk_category = disk_parts[0]
    disk_size = int(disk_parts[1].replace("GiB", ""))
    performance_level = None if disk_parts[2] in ("None", "") else disk_parts[2]

    import provision as P

    account_key = acc["key"]
    new_id = P.ensure_instance(
        client, region, state, account_key, zone, state["instance_type"],
        state["image"], disk_category, disk_size, performance_level,
        vswitch, state["sg_id"], state["keypair"],
    )
    reuse_pinned_eip(client, region, state, new_id)
    LOG.warning("recreated ECS %s and verified pinned EIP", new_id)
    return True


def start_instance(client, region, instance_id, dry_run=False, acc=None, defaults=None):
    info = describe_instance(client, region, instance_id)
    if info and defaults and defaults.get("auto_recreate_missing") and acc and not dry_run:
        eip_ip = info.get("EipAddress", {}).get("IpAddress")
        state = load_state(acc)
        if not eip_ip and not acc.get("instances") and state.get("instance_id") == instance_id:
            reuse_pinned_eip(client, region, state, instance_id)
            info = describe_instance(client, region, instance_id) or info
    if not info:
        if defaults and defaults.get("auto_recreate_missing") and acc:
            LOG.warning("%s: ECS instance missing; auto_recreate_missing is enabled", instance_id)
            return recreate_missing_instance(acc, client, region, dry_run=dry_run)
        LOG.error(
            "%s: ECS instance not found; automatic recreation is disabled. "
            "Run provision.py manually or explicitly enable auto_recreate_missing.",
            instance_id,
        )
        return False

    status = info.get("Status")
    if status == "Running":
        return True
    if status != "Stopped":
        LOG.warning("%s: status=%s; start skipped", instance_id, status)
        return False

    LOG.info("%s: usage below threshold; requesting start", instance_id)
    if dry_run:
        return True

    ecs(client, "StartInstances", RegionId=region, **{"InstanceId.1": instance_id})
    final_info = wait_for_status(client, region, instance_id, "Running")
    eip = final_info.get("EipAddress", {}).get("IpAddress")
    if not eip:
        LOG.warning("%s: started but no EIP is visible; check EIP association", instance_id)
    return True


def handle_unknown_usage(acc, client, targets, dry_run=False, reason="CDT usage unavailable"):
    LOG.critical("%s; fail-closed policy is active", reason)
    if not dry_run:
        persist_guard(acc, blocked_due_to_api_error=True, valid_streak=0, last_error=reason)
    for target in targets:
        region = target["region_id"]
        try:
            stop_charging(
                client, region, target["instance_id"], dry_run=dry_run,
                reason="unknown_usage_fail_closed",
            )
        except Exception:
            LOG.exception("%s: fail-closed stop failed", target["instance_id"])


def process_account(key, acc, defaults, dry_run=False):
    if not acc.get("access_key_id"):
        LOG.warning("%s: no access key configured; skipped", key)
        return

    client, default_region = make_client(acc, defaults)
    try:
        targets = target_instances(acc, client, default_region)
    except Exception:
        LOG.exception("%s: cannot enumerate managed instances; no automatic action", key)
        return

    if not targets:
        LOG.warning("%s: no managed cdt-hk instance found", key)
        return

    cdt_api_region = defaults.get("cdt_api_region_id") or "cn-hongkong"
    try:
        usage_by_scope = query_usage_by_scope(client, cdt_api_region)
    except Exception as exc:
        handle_unknown_usage(
            acc, client, targets, dry_run=dry_run, reason=str(exc),
        )
        return

    guard = guard_state(acc)
    if guard.get("blocked_due_to_api_error"):
        streak = int(guard.get("valid_streak", 0)) + 1
        if not dry_run:
            persist_guard(acc, valid_streak=streak, last_valid_usage_by_scope=usage_by_scope)
        if streak < RECOVERY_VALID_READS:
            LOG.warning(
                "%s: CDT API recovered but only %d/%d valid reads; instances remain stopped",
                key, streak, RECOVERY_VALID_READS,
            )
            for target in targets:
                try:
                    stop_charging(
                        client, target["region_id"], target["instance_id"],
                        dry_run=dry_run, reason="waiting_for_stable_CDT_recovery",
                    )
                except Exception:
                    LOG.exception("%s: stop verification failed", target["instance_id"])
            return
        if not dry_run:
            persist_guard(
                acc, blocked_due_to_api_error=False, valid_streak=0, last_error=None,
            )
        LOG.info("%s: CDT API stable after %d valid reads", key, streak)

    LOG.info(
        "%s: CDT quota pools: mainland=%.3f GB, overseas=%.3f GB",
        key, usage_by_scope["mainland"], usage_by_scope["overseas"],
    )

    for target in targets:
        instance_region = target["region_id"]
        scope = scope_for_region(instance_region)
        used_gb = usage_by_scope[scope]
        threshold = safe_threshold(target.get("traffic_threshold_gb")
                                   if target.get("traffic_threshold_gb") is not None
                                   else defaults.get("traffic_threshold_gb"), scope)
        percent = usage_percent(used_gb, threshold)
        LOG.info(
            "%s: region=%s scope=%s usage=%.3f GB; %.1f%% of %.1f GB threshold; instance=%s",
            key, instance_region, scope, used_gb, percent, threshold, target["instance_id"],
        )

        warning_levels = (140, 160, 170) if scope == "overseas" and threshold == 180 else (
            threshold * 0.70, threshold * 0.85, threshold * 0.95,
        )
        for index, level in reversed(list(enumerate(warning_levels, start=1))):
            if used_gb >= level:
                LOG.warning("%s: CDT %s warning level %d: %.3f GB >= %.2f GB",
                            key, scope, index, used_gb, level)
                break

        if used_gb >= threshold:
            try:
                stop_charging(
                    client, instance_region, target["instance_id"], dry_run=dry_run,
                    reason=f"{scope} usage {used_gb:.3f} GB >= threshold {threshold:.1f} GB",
                )
            except Exception:
                LOG.exception("%s: threshold stop failed", target["instance_id"])
        else:
            try:
                start_instance(
                    client, instance_region, target["instance_id"], dry_run=dry_run,
                    acc=acc, defaults=defaults,
                )
            except Exception:
                LOG.exception("%s: start failed", target["instance_id"])


def run_once(dry_run=False):
    lock = acquire_lock()
    if lock is None:
        LOG.warning("another keepalive-v2 process is running; skipped")
        return
    try:
        defaults, accounts = load_config()
        if len(accounts) != 1 and defaults.get("auto_recreate_missing"):
            LOG.error("multiple accounts: disabling automatic ECS/EIP recovery")
            defaults = dict(defaults, auto_recreate_missing=False)
        for key, acc in accounts.items():
            try:
                process_account(key, acc, defaults, dry_run=dry_run)
            except Exception:
                LOG.exception("%s: unexpected controller error", key)
    finally:
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()


def main():
    parser = argparse.ArgumentParser(description="Fail-safe Alibaba Cloud CDT keepalive V2")
    parser.add_argument("--loop", action="store_true", help="poll continuously")
    parser.add_argument("--dry-run", action="store_true", help="read-only decision preview")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    if not args.loop:
        run_once(dry_run=args.dry_run)
        return

    defaults, _ = load_config()
    interval = max(30, int(defaults.get("check_interval_seconds") or 60))
    while True:
        try:
            run_once(dry_run=args.dry_run)
        except Exception:
            LOG.exception("controller loop failed")
        time.sleep(interval)


if __name__ == "__main__":
    main()
