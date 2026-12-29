"""Strict parsing for Alibaba Cloud ListCdtInternetTraffic.

The API response is treated as an account-level aggregate. We deliberately do
not invent a domestic/overseas split from undocumented response fields.
"""
from math import isfinite


class TrafficDataError(ValueError):
    """Raised when CDT usage cannot be trusted."""


DECIMAL_GB = 1_000_000_000
DEFAULT_SAFE_THRESHOLD_GB = 160.0
MAX_SAFE_THRESHOLD_GB = 160.0


def parse_total_bytes(response):
    if not isinstance(response, dict):
        raise TrafficDataError("CDT response is not a JSON object")

    details = response.get("TrafficDetails")
    if not isinstance(details, list):
        raise TrafficDataError("CDT response has no valid TrafficDetails array")

    total = 0
    for index, detail in enumerate(details):
        if not isinstance(detail, dict) or "Traffic" not in detail:
            raise TrafficDataError(f"TrafficDetails[{index}] has no Traffic field")

        value = detail["Traffic"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TrafficDataError(f"TrafficDetails[{index}].Traffic is not numeric")
        if not isfinite(value) or value < 0:
            raise TrafficDataError(f"TrafficDetails[{index}].Traffic is invalid")
        if int(value) != value:
            raise TrafficDataError(f"TrafficDetails[{index}].Traffic is not whole bytes")
        total += int(value)

    return total


def bytes_to_decimal_gb(total_bytes):
    if isinstance(total_bytes, bool) or not isinstance(total_bytes, int) or total_bytes < 0:
        raise TrafficDataError("total_bytes must be a non-negative integer")
    return total_bytes / DECIMAL_GB


def safe_threshold(configured_value):
    """Return a conservative decimal-GB threshold, clamped to 160 GB."""
    if configured_value is None:
        return DEFAULT_SAFE_THRESHOLD_GB
    try:
        value = float(configured_value)
    except (TypeError, ValueError) as exc:
        raise TrafficDataError("traffic_threshold_gb must be numeric") from exc
    if not isfinite(value) or value <= 0:
        raise TrafficDataError("traffic_threshold_gb must be positive and finite")
    return min(value, MAX_SAFE_THRESHOLD_GB)


def usage_percent(used_gb, threshold_gb):
    if threshold_gb <= 0:
        raise TrafficDataError("threshold_gb must be positive")
    return max(0.0, used_gb / threshold_gb * 100.0)
