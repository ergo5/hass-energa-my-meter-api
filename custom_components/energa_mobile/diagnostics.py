"""Diagnostics support for Energa My Meter (no secrets or PII)."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import DOMAIN

TO_REDACT = {
    "username",
    "password",
    "device_token",
    "token",
    "ppe",
    "address",
    "meter_serial",
    "meter_name",
    "meter_point_id",
    "cookies",
    "entry_id",
    "unique_id",
}

_PER_METER_KEY_RE = re.compile(
    r"^meter_(.+?)_(import_price(?:_\d+)?|export_price(?:_\d+)?|"
    r"prosumer_coefficient|balance_baseline_(?:import|export))$"
)
_PER_METER_FALLBACK_RE = re.compile(r"^meter_([^_]+)_(.+)$")


def _sanitize_options(options: dict[str, Any]) -> dict[str, Any]:
    """Redact meter serials embedded in per-meter option key names."""
    sanitized: dict[str, Any] = {}
    serial_index = 0
    seen_serials: dict[str, str] = {}

    for key, value in options.items():
        key_str = str(key)
        if key_str in TO_REDACT:
            sanitized[key_str] = "**REDACTED**"
            continue

        match = _PER_METER_KEY_RE.match(key_str) or _PER_METER_FALLBACK_RE.match(
            key_str
        )
        if match:
            raw_serial, suffix = match.group(1), match.group(2)
            if raw_serial not in seen_serials:
                serial_index += 1
                seen_serials[raw_serial] = f"meter_{serial_index}_"
            sanitized[f"{seen_serials[raw_serial]}{suffix}"] = value
        else:
            sanitized[key_str] = value

    return sanitized


def _summarize_meters(meters: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return non-identifying structural summaries for each meter."""
    summaries: list[dict[str, Any]] = []
    for idx, meter in enumerate(meters or [], start=1):
        summaries.append(
            {
                "meter_index": idx,
                "tariff": meter.get("tariff"),
                "zone_count": meter.get("zone_count", 1),
                "has_obis_plus": bool(meter.get("obis_plus")),
                "has_obis_minus": bool(meter.get("obis_minus")),
                "has_total_plus": meter.get("total_plus") is not None,
                "has_total_minus": meter.get("total_minus") is not None,
                "has_total_plus_zones": (
                    meter.get("total_plus_1") is not None
                    or meter.get("total_plus_2") is not None
                ),
                "has_total_minus_zones": (
                    meter.get("total_minus_1") is not None
                    or meter.get("total_minus_2") is not None
                ),
                "has_contract_date": meter.get("contract_date") is not None,
            }
        )
    return summaries


def _summarize_hourly_counts(
    coordinator: Any, meters: list[dict[str, Any]] | None
) -> dict[str, dict[str, int]]:
    """Return per-meter point counts without exposing usage values."""
    hourly_map = getattr(coordinator, "_hourly_stats", None)
    if not isinstance(hourly_map, dict):
        return {}

    counts: dict[str, dict[str, int]] = {}
    for idx, meter in enumerate(meters or [], start=1):
        meter_id = meter.get("meter_point_id")
        meter_stats = hourly_map.get(meter_id)
        if isinstance(meter_stats, dict):
            counts[f"meter_{idx}"] = {
                str(k): len(v) if isinstance(v, list) else 0
                for k, v in meter_stats.items()
            }
    return counts


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry with secrets and PII redacted."""
    integration = await async_get_integration(hass, DOMAIN)
    entry_data = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    if not isinstance(entry_data, dict):
        entry_data = {}

    api = entry_data.get("api")
    coordinator = entry_data.get("coordinator")
    startup_metrics = entry_data.get("metrics") or {}

    api_metrics = {}
    if api and callable(getattr(api, "get_metrics", None)):
        api_metrics = api.get_metrics()

    coord_metrics = {}
    if coordinator and callable(getattr(coordinator, "get_metrics", None)):
        coord_metrics = coordinator.get_metrics()

    raw_meters = getattr(coordinator, "data", None)
    if raw_meters is None and api is not None:
        raw_meters = getattr(api, "_meters_data", None)
    meters = raw_meters if isinstance(raw_meters, list) else []

    return {
        "integration": {
            "domain": DOMAIN,
            "version": str(integration.version),
        },
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": _sanitize_options(dict(entry.options)),
        },
        "metrics": {
            "startup": dict(startup_metrics),
            "api": api_metrics,
            "coordinator": coord_metrics,
        },
        "runtime": {
            "coordinator_loaded": coordinator is not None,
            "coordinator_last_update_success": (
                getattr(coordinator, "last_update_success", None)
                if coordinator is not None
                else None
            ),
            "meter_count": len(meters),
            "hourly_stats_counts": _summarize_hourly_counts(coordinator, meters),
        },
        "meters": _summarize_meters(meters),
    }
