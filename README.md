# CDT Controller V2

The V2 fail-safe controller is maintained alongside the original SOP. It is
deliberately isolated from the original provisioning scripts until reviewed.

Start here: [V2 documentation](v2/README.md).

V2 provides strict CDT response validation, fail-closed behavior on untrusted
usage, three-read recovery gating, StopCharging-only stop requests,
post-action state verification, and a process lock.

Important: the usage response is treated as an account aggregate. The
controller does not guess a domestic/overseas split from undocumented fields.
The default safety threshold is capped at 160 decimal GB. Review all other
CDT-consuming resources in the account before enabling automatic actions.

No cloud resources are created by tests. Review fail-closed behavior and
configure least-privilege RAM permissions before running against a live account.
