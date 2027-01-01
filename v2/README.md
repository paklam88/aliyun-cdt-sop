# CDT Controller V2 — fail-safe branch

V2 is an isolated controller and provisioning hardening layer for the original
Alibaba Cloud CDT/ECS SOP. It is not a guarantee of a hard traffic cap: CDT
statistics are billing telemetry, not a network traffic shaper.

## Safety changes

- Strictly validates every CDT detail. Missing BusinessRegionId, malformed
  TrafficDetails, invalid bytes, or an API error is never interpreted as zero.
- Retries CDT reads three times with exponential backoff.
- Separates the mainland and overseas quota pools using each detail's
  BusinessRegionId. Mainland regions are cn-* except cn-hongkong; Hong Kong and
  other non-mainland regions use the overseas pool.
- Uses decimal GB (1 GB = 1,000,000,000 bytes) to align threshold configuration
  with published quota units.
- Defaults to 16 GB mainland and 180 GB overseas. The overseas default emits
  warning logs at 140/160/170 GB and reserves 20 GB before the free quota ceiling.
  Configured thresholds may be customized up to the applicable quota (20/200 GB).
  For custom thresholds, warning levels scale to 70/85/95% of the threshold.
- If usage cannot be trusted, managed Running instances receive
  StopInstances with StoppedMode=StopCharging after retries.
- No silent fallback to ordinary stop.
- Requires three consecutive valid reads after an API outage before automatic
  restart is allowed.
- Verifies the result through DescribeInstances.StoppedMode.
- Uses a process lock to prevent overlapping cron/loop runs.
- Missing/released ECS is not recreated by default. Set auto_recreate_missing: true
  only if you explicitly want the controller to create a replacement when CDT
  usage is valid and below threshold. This can create a billable ECS.
- V2 keepalive never allocates, detaches or releases an EIP. Automatic recovery
  requires one account and a single state-managed instance. It uses only the
  saved eip_id. A missing, released or busy address blocks ECS recreation.
  Verify the remaining allocation in state before enabling recovery. If no EIP
  remains, automatic recovery will not purchase one.
- Manual provision.py can still allocate an EIP. Keep it out of cron and timers.
  Restart any long-running V2 loop after updating code.
- Provisioning defaults no longer open SSH/ICMP to the Internet, no longer
  create a shared bandwidth package unless explicitly requested, and no longer
  silently fall back from SpotInterruptionBehavior=Stop to Terminate.
- Persists RunInstances idempotency tokens before making the create request.
- OSS bridge uses a persisted idempotency token and a finally cleanup path;
  cleanup failures retain state and can be retried with --cleanup.

## CDT accounting model and limitations

Alibaba Cloud documents a monthly free public-egress quota of 20 GB for
mainland China and 200 GB for regions outside mainland China. The quota is
account-level, not per ECS. Traffic is aggregated across eligible
pay-by-traffic resources. The controller groups TrafficDetails by
BusinessRegionId so a Hong Kong ECS is guarded by the overseas pool and a
mainland ECS by the mainland pool.

The default 16/180 GB thresholds are safety margins, not free-quota guarantees.
CDT usage statistics may lag actual traffic. A fast transfer burst can exceed
the threshold before the next API sample and stop request take effect. Other
resources in the same quota pool also consume the same account-level allowance.
For higher confidence, use a dedicated Alibaba Cloud account and add a
separate in-instance network counter/CloudMonitor signal; never rely on CDT
polling alone for a hard cap.

The CDT API endpoint region is configurable separately from the ECS region:
- China site default: cn-hongkong
- International site: ap-southeast-1

Set cdt_api_region_id in config.yaml if your account uses the international
site. The default config.yaml.template is for the China site.

CDT free quota applies to eligible BGP pay-by-traffic public egress. Inbound
traffic does not consume it. Pay-by-bandwidth resources are not charged through
CDT. Verify the target ECS/EIP billing mode and the CDT service conversion in
the Alibaba Cloud console before use. CDT does not itself enforce traffic
limits or automatically shut down instances.

## Install / run

From the repository root:

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python v2/status.py
    .venv/bin/python v2/keepalive.py --dry-run
    .venv/bin/python v2/keepalive.py

Run the controller on a separate always-on machine, not inside the ECS it
controls. Example cron entry:

    * * * * * cd /path/to/aliyun-cdt-sop && .venv/bin/python v2/keepalive.py >> keepalive-v2.log 2>&1

Use --dry-run before enabling cron. Keep config.yaml mode 0600 and out of Git.
The controller never logs AccessKey values.

## Provisioning notes

- Run provision.py --plan first.
- SSH is closed by default. If remote SSH is required, pass a restricted
  management CIDR with --ssh-cidr, for example 203.0.113.10/32. Do not use
  0.0.0.0/0.
- Automatic ECS recreation is disabled by default. To enable it, set
  auto_recreate_missing: true in config.yaml. This requires provisioning-level
  ECS/EIP permissions and can create new billable resources; keep it false if
  you want manual approval before rebuilding.
- Shared bandwidth package creation is opt-in with --with-cbwp. It may incur
  separate charges; do not enable it without checking the quote.
- If a spot type does not support SpotInterruptionBehavior=Stop, provisioning
  fails closed. Select another supported type; V2 will not silently choose
  Terminate because that releases the instance.
- Existing security groups created by the original version may still contain
  old public ingress rules. Review them manually in the ECS console; V2 does
  not silently revoke existing rules that may be in use.
- The OSS bridge requires the management CIDR to permit SSH to the temporary
  instance. If cleanup fails, use .venv/bin/python oss_bridge.py --cleanup.

## Tests

    python -m unittest discover -s v2/tests -v
    python -m py_compile *.py v2/*.py

Tests do not create or modify cloud resources.

## Official references

- CDT free quota and scope: https://www.alibabacloud.com/help/en/cdt/user-guide/upgrade-to-cdt-billing
- CDT billing overview and regional aggregation: https://www.alibabacloud.com/help/en/cdt/billing-1
- CDT usage limitations and lack of automatic quota shutdown: https://www.alibabacloud.com/help/en/cdt/product-overview/limits
- CDT bills and region/resource-level details: https://www.alibabacloud.com/help/en/cdt/query-bills
- ECS DescribeInstances StoppedMode: https://www.alibabacloud.com/help/en/ecs/developer-reference/api-ecs-2014-05-26-describeinstances
- ECS StopInstances: https://www.alibabacloud.com/help/en/ecs/developer-reference/api-ecs-2014-05-26-stopinstances
- Spot interruption behavior: https://www.alibabacloud.com/help/en/ecs/developer-reference/api-ecs-2014-05-26-runinstances
