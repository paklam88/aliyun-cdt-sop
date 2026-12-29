"""Strict CDT usage parsing and quota-scope accounting.

ListCdtInternetTraffic returns TrafficDetails containing BusinessRegionId and
Traffic (bytes). Mainland and non-mainland free quotas are separate pools.
"""
from math import isfinite


class TrafficDataError(ValueError):
    """Raised when CDT usage cannot be trusted."""


DECIMAL_GB = 1_000_000_000
MAINLAND_QUOTA_GB = 20.0
OVERSEAS_QUOTA_GB = 200.0
MAINLAND_DEFAULT_GB = 16.0
OVERSEAS_DEFAULT_GB = 180.0


def scope_for_region(region_id):
    if not isinstance(region_id, str) or not region_id.strip():
        raise TrafficDataError("region_id is missing")
    region_id = region_id.strip()
    return "mainland" if region_id.startswith("cn-") and region_id != "cn-hongkong" else "overseas"


def parse_scope_bytes(response):
    if not isinstance(response, dict):
        raise TrafficDataError("CDT response is not a JSON object")
    details = response.get("TrafficDetails")
    if not isinstance(details, list):
        raise TrafficDataError("CDT response has no valid TrafficDetails array")

    totals = {"mainland": 0, "overseas": 0}
    for index, detail in enumerate(details):
        if not isinstance(detail, dict):
            raise TrafficDataError(f"TrafficDetails[{index}] is not an object")
        if "Traffic" not in detail:
            raise TrafficDataError(f"TrafficDetails[{index}] has no Traffic field")
        if "BusinessRegionId" not in detail:
            raise TrafficDataError(f"TrafficDetails[{index}] has no BusinessRegionId")

        value = detail["Traffic"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TrafficDataError(f"TrafficDetails[{index}].Traffic is not numeric")
        if not isfinite(value) or value < 0 or int(value) != value:
            raise TrafficDataError(f"TrafficDetails[{index}].Traffic is invalid")

        scope = scope_for_region(detail["BusinessRegionId"])
        totals[scope] += int(value)
    return totals


def bytes_to_decimal_gb(total_bytes):
    if isinstance(total_bytes, bool) or not isinstance(total_bytes, int) or total_bytes < 0:
        raise TrafficDataError("total_bytes must be a non-negative integer")
    return total_bytes / DECIMAL_GB


def scope_usage_gb(response):
    totals = parse_scope_bytes(response)
    return {scope: bytes_to_decimal_gb(value) for scope, value in totals.items()}


def safe_threshold(configured_value, scope):
    """Default to 16 GB mainland / 180 GB overseas; cap at the quota."""
    if scope not in ("mainland", "overseas"):
        raise TrafficDataError(f"unknown CDT quota scope: {scope}")
    maximum = MAINLAND_QUOTA_GB if scope == "mainland" else OVERSEAS_QUOTA_GB
    if configured_value is None:
        return MAINLAND_DEFAULT_GB if scope == "mainland" else OVERSEAS_DEFAULT_GB
    try:
        if isinstance(configured_value, bool):
            raise ValueError("boolean threshold")
        value = float(configured_value)
    except (TypeError, ValueError) as exc:
        raise TrafficDataError("traffic_threshold_gb must be numeric") from exc
    if not isfinite(value) or value <= 0:
        raise TrafficDataError("traffic_threshold_gb must be positive and finite")
    return min(value, maximum)


def usage_percent(used_gb, threshold_gb):
    if threshold_gb <= 0:
        raise TrafficDataError("threshold_gb must be positive")
    return max(0.0, used_gb / threshold_gb * 100.0)
