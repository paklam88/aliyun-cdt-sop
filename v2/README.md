# CDT Controller V2 — fail-safe branch

This is a conservative controller for the existing Alibaba Cloud CDT/ECS SOP.

## What changed

- Strictly validates the ListCdtInternetTraffic response. Missing, malformed,
  negative, non-finite, or non-numeric usage is an error, never zero.
- Retries CDT reads three times with exponential backoff.
- If usage cannot be trusted, the default policy is fail-closed: managed
  Running instances receive StopInstances with StoppedMode=StopCharging.
- No silent fallback to ordinary StopInstances.
- Requires three consecutive valid CDT reads after an API failure before
  automatic recovery is allowed.
- Verifies ECS state after start/stop. If the API does not expose
  StoppedMode=StopCharging, the controller explicitly reports that the billing
  mode could not be independently confirmed.
- Uses a process lock to prevent overlapping cron/loop runs.
- Does not automatically recreate a missing/released ECS. Re-creation creates
  billable resources and must remain an explicit operator action.
- Default threshold is 160 decimal GB and any configured value above 160 GB is
  clamped. The original 180 value was expressed in GiB while the quota is
  documented in GB, leaving a much smaller safety margin than intended.

## Important accounting limitation

The controller sums the account-level Traffic values returned in
ListCdtInternetTraffic. It intentionally does not infer a domestic/overseas
split from undocumented fields. Alibaba Cloud documents separate monthly
public-egress free quota pools: 20 GB for Mainland China and 200 GB for
non-Mainland regions. The account aggregate is therefore a conservative
guardrail, not a precise per-region quota meter. Other products and instances
in the same account can consume CDT usage and cause an early stop. For
predictable operation, use a dedicated account or account for all other
outbound resources.

The 220 GB free quota applies to outbound traffic from pay-by-traffic BGP
resources; inbound traffic does not consume it. Fixed-bandwidth resources do
not use this free quota. Confirm that the EIP/ECS has actually been switched
to CDT billing in the Alibaba Cloud console.

## Install / run

From the repository root:

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python keepalive.py --dry-run
    .venv/bin/python keepalive.py

Run the controller on a separate always-on machine, not inside the ECS it
controls. Example cron entry:

    * * * * * cd /path/to/aliyun-cdt-sop && .venv/bin/python keepalive.py >> keepalive.log 2>&1

Use --dry-run before enabling cron. The controller never reads or prints
config.yaml contents; keep that file mode 0600 and out of Git.

## Recovery behavior

- CDT API read error or malformed response: after retries, Running managed
  instances are asked to enter StopCharging. The controller records a guard
  marker and requires three consecutive valid reads before restarting.
- ECS API failure: no claim of successful stop is made; inspect the log and
  console.
- ECS instance missing/released: no automatic creation occurs. Review the
  account and run the provisioning workflow manually.
- StopCharging not supported or not confirmed: no ordinary-stop fallback is
  used. Verify the instance stopped billing mode in the ECS console.

## Tests

    python -m unittest discover -s v2/tests -v

## Official references

- CDT overview and free quota: https://help.aliyun.com/zh/cdt/product-overview/
- CDT billing and supported traffic rules: https://help.aliyun.com/zh/cdt/billing-1
- CDT usage limitations: https://help.aliyun.com/zh/cdt/product-overview/limits
- CDT billing query and regional accounting explanation: https://help.aliyun.com/zh/cdt/query-bills
