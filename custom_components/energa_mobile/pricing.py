"""Versioned electricity rate engine for Energa My Meter (#48A).

Provides offline, date-range-aware tariff resolution per meter, direction,
zone, and component (energy vs distribution) with explicit source precedence:
``MANUAL > LIVE_API > CATALOG > LEGACY``.

Designed without Energa API coupling so the same model can later be mirrored
in sibling integrations (e.g. hass-tauron-elicznik-api).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any

from .const import (
    CONF_EXPORT_PRICE,
    CONF_IMPORT_PRICE,
    CONF_IMPORT_PRICE_1,
    CONF_IMPORT_PRICE_2,
    DEFAULT_EXPORT_PRICE,
    DEFAULT_IMPORT_PRICE,
    DEFAULT_IMPORT_PRICE_1,
    DEFAULT_IMPORT_PRICE_2,
    TIMEZONE,
)

CONF_RATE_HISTORY = "rate_history"


class RateComponent(StrEnum):
    """Variable PLN/kWh cost component."""

    ENERGY = "energy"
    DISTRIBUTION = "distribution"


class RateSource(StrEnum):
    """Origin of a rate entry (higher rank takes precedence)."""

    LEGACY = "legacy"
    CATALOG = "catalog"
    LIVE_API = "live_api"
    MANUAL = "manual"


SOURCE_RANK: dict[str, int] = {
    RateSource.LEGACY: 1,
    RateSource.CATALOG: 2,
    RateSource.LIVE_API: 3,
    RateSource.MANUAL: 4,
}


@dataclass(frozen=True)
class RateEntry:
    """Single dated PLN/kWh rate rule."""

    meter_key: str | None
    direction: str  # "import" | "export"
    zone_id: str | None  # None = all zones; "total" | "1" | "2" | ...
    component: str  # RateComponent
    price_pln_per_kwh: float
    valid_from: date | None  # Inclusive, Europe/Warsaw; None = open start
    valid_to: date | None  # Inclusive, Europe/Warsaw; None = open end
    source: str  # RateSource
    source_ref: str | None = None
    is_gross: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Serialize entry for HA ConfigEntry options storage."""
        return {
            "meter_key": self.meter_key,
            "direction": self.direction,
            "zone_id": self.zone_id,
            "component": str(self.component),
            "price_pln_per_kwh": float(self.price_pln_per_kwh),
            "valid_from": self.valid_from.isoformat() if self.valid_from else None,
            "valid_to": self.valid_to.isoformat() if self.valid_to else None,
            "source": str(self.source),
            "source_ref": self.source_ref,
            "is_gross": bool(self.is_gross),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RateEntry:
        """Deserialize entry from stored dict."""
        vf = raw.get("valid_from")
        vt = raw.get("valid_to")
        return cls(
            meter_key=str(raw["meter_key"]) if raw.get("meter_key") is not None else None,
            direction=str(raw.get("direction", "import")),
            zone_id=str(raw["zone_id"]) if raw.get("zone_id") is not None else None,
            component=str(raw.get("component", RateComponent.ENERGY)),
            price_pln_per_kwh=float(raw["price_pln_per_kwh"]),
            valid_from=date.fromisoformat(vf) if vf else None,
            valid_to=date.fromisoformat(vt) if vt else None,
            source=str(raw.get("source", RateSource.MANUAL)),
            source_ref=str(raw["source_ref"]) if raw.get("source_ref") is not None else None,
            is_gross=bool(raw.get("is_gross", True)),
        )


@dataclass(frozen=True)
class RateResolution:
    """Resolved total PLN/kWh rate for a specific hour."""

    dt_utc: datetime
    local_date: date
    total_pln_per_kwh: float | None
    components: dict[str, RateEntry]
    is_complete: bool


def parse_data_key(data_key: str) -> tuple[str, str]:
    """Split a sensor data_key (e.g. 'import_1', 'export') into (direction, zone_id)."""
    key = str(data_key or "import")
    if "_" in key:
        direction, zone_id = key.split("_", 1)
        if direction in ("import", "export") and zone_id:
            return direction, zone_id
    if key in ("import", "export"):
        return key, "total"
    return "import", "total"


def build_legacy_rates(
    options: dict[str, Any], meter_id: str | None = None
) -> list[RateEntry]:
    """Convert existing flat entry.options prices into open-ended LEGACY rates."""
    legacy_defs = [
        ("import", "total", CONF_IMPORT_PRICE, DEFAULT_IMPORT_PRICE),
        ("import", "1", CONF_IMPORT_PRICE_1, DEFAULT_IMPORT_PRICE_1),
        ("import", "2", CONF_IMPORT_PRICE_2, DEFAULT_IMPORT_PRICE_2),
        ("export", None, CONF_EXPORT_PRICE, DEFAULT_EXPORT_PRICE),
    ]
    entries: list[RateEntry] = []
    for direction, zone_id, conf_key, default_val in legacy_defs:
        global_val = float(options.get(conf_key, default_val))
        entries.append(
            RateEntry(
                meter_key=None,
                direction=direction,
                zone_id=zone_id,
                component=RateComponent.ENERGY,
                price_pln_per_kwh=global_val,
                valid_from=None,
                valid_to=None,
                source=RateSource.LEGACY,
                source_ref=conf_key,
            )
        )
        if meter_id is not None:
            per_meter_key = f"meter_{meter_id}_{conf_key}"
            if per_meter_key in options:
                entries.append(
                    RateEntry(
                        meter_key=str(meter_id),
                        direction=direction,
                        zone_id=zone_id,
                        component=RateComponent.ENERGY,
                        price_pln_per_kwh=float(options[per_meter_key]),
                        valid_from=None,
                        valid_to=None,
                        source=RateSource.LEGACY,
                        source_ref=per_meter_key,
                    )
                )
    return entries


def build_rate_table_from_options(
    options: dict[str, Any],
    meter_id: str | None = None,
    include_legacy: bool = True,
) -> list[RateEntry]:
    """Build full rate table from versioned rate_history plus optional LEGACY fallback."""
    rates: list[RateEntry] = []
    raw_history = options.get(CONF_RATE_HISTORY)
    if isinstance(raw_history, list):
        for item in raw_history:
            if not isinstance(item, dict):
                continue
            try:
                rates.append(RateEntry.from_dict(item))
            except (KeyError, TypeError, ValueError):
                continue

    if include_legacy:
        rates.extend(build_legacy_rates(options, meter_id=meter_id))
    return rates


def resolve_rate_at(
    rates: list[RateEntry],
    dt_utc: datetime,
    data_key: str,
    meter_id: str | None = None,
) -> RateResolution:
    """Resolve the effective PLN/kWh rate at ``dt_utc`` (evaluated in Europe/Warsaw)."""
    local_date = dt_utc.astimezone(TIMEZONE).date()
    direction, zone_id = parse_data_key(data_key)
    meter_str = str(meter_id) if meter_id is not None else None

    best_by_component: dict[str, tuple[tuple[int, int, int, date], RateEntry]] = {}
    for entry in rates:
        if entry.direction != direction:
            continue
        if entry.meter_key is not None and entry.meter_key != meter_str:
            continue
        if entry.zone_id is not None and entry.zone_id != zone_id:
            continue
        if entry.valid_from is not None and local_date < entry.valid_from:
            continue
        if entry.valid_to is not None and local_date > entry.valid_to:
            continue

        rank = (
            SOURCE_RANK.get(entry.source, 0),
            1 if entry.meter_key is not None else 0,
            1 if entry.zone_id is not None else 0,
            entry.valid_from or date.min,
        )
        prev = best_by_component.get(entry.component)
        if prev is None or rank >= prev[0]:
            best_by_component[entry.component] = (rank, entry)

    if not best_by_component:
        return RateResolution(
            dt_utc=dt_utc,
            local_date=local_date,
            total_pln_per_kwh=None,
            components={},
            is_complete=False,
        )

    selected = {comp: pair[1] for comp, pair in best_by_component.items()}
    total = sum(entry.price_pln_per_kwh for entry in selected.values())
    return RateResolution(
        dt_utc=dt_utc,
        local_date=local_date,
        total_pln_per_kwh=total,
        components=selected,
        is_complete=True,
    )


def upsert_manual_rate(
    options: dict[str, Any],
    new_entry: RateEntry,
) -> dict[str, Any]:
    """Insert a manual rate entry while preserving prior history and non-manual rules.

    If an open-ended MANUAL entry exists for the same (meter, direction, zone,
    component) starting strictly before ``new_entry.valid_from``, its
    ``valid_to`` is closed to the day before ``new_entry.valid_from`` so
    historical costs remain untouched.
    """
    existing = build_rate_table_from_options(options, include_legacy=False)
    updated: list[RateEntry] = []

    for entry in existing:
        same_scope = (
            entry.meter_key == new_entry.meter_key
            and entry.direction == new_entry.direction
            and entry.zone_id == new_entry.zone_id
            and entry.component == new_entry.component
            and entry.source == RateSource.MANUAL
        )
        if same_scope and entry.valid_from == new_entry.valid_from and entry.valid_to == new_entry.valid_to:
            # Replaced by new_entry
            continue
        if (
            same_scope
            and entry.valid_to is None
            and new_entry.valid_from is not None
            and (entry.valid_from is None or entry.valid_from < new_entry.valid_from)
        ):
            updated.append(
                RateEntry(
                    meter_key=entry.meter_key,
                    direction=entry.direction,
                    zone_id=entry.zone_id,
                    component=entry.component,
                    price_pln_per_kwh=entry.price_pln_per_kwh,
                    valid_from=entry.valid_from,
                    valid_to=new_entry.valid_from - timedelta(days=1),
                    source=entry.source,
                    source_ref=entry.source_ref,
                    is_gross=entry.is_gross,
                )
            )
            continue
        updated.append(entry)

    updated.append(new_entry)
    new_options = dict(options)
    new_options[CONF_RATE_HISTORY] = [e.to_dict() for e in updated]
    return new_options
