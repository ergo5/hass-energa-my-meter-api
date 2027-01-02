"""Unified statistics pipeline and measurement quality tracking (#46, #47).

Shared by both automatic coordinator updates and manual history imports:
- Distinguishes real zero (0.0), operator estimates (est=True), incomplete
  intervals (cplt=False), missing hours, and inactive zones.
- Protects confirmed measurements from being overwritten by missing,
  incomplete, or estimated points.
- Merges spring-forward DST duplicate UTC timestamps conservatively.
- Reconciles interior gaps and corrections while recalculating sums
  monotonically forward.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.components.recorder.models import (
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    MAX_HISTORY_DAYS,
    MAX_HOURLY_KWH,
    TIMEZONE,
    get_price_for_key,
)
from .pricing import (
    RateResolution,
    build_rate_table_from_options,
    resolve_rate_at,
)

_LOGGER = logging.getLogger(__name__)

GAP_CHECK_HOURS = 72
QUALITY_STORE_VERSION = 1
QUALITY_RETENTION_DAYS = 90

SUFFIX_TO_SENSOR_NAME = {
    "import": "panel_energia_zuzycie",
    "import_1": "panel_energia_strefa_1",
    "import_2": "panel_energia_strefa_2",
    "export": "panel_energia_produkcja",
    "export_1": "panel_energia_produkcja_strefa_1",
    "export_2": "panel_energia_produkcja_strefa_2",
}

COST_NAME_MAP = {
    "import": "Panel Energia Zużycie Koszt",
    "import_1": "Panel Energia Strefa 1 Koszt",
    "import_2": "Panel Energia Strefa 2 Koszt",
    "export": "Panel Energia Produkcja Rekompensata",
    "export_1": "Panel Energia Produkcja Strefa 1 Rekompensata",
    "export_2": "Panel Energia Produkcja Strefa 2 Rekompensata",
}


class PointQuality(StrEnum):
    """Quality classification for an hourly energy measurement."""

    MEASURED = "measured"
    ESTIMATED = "estimated"
    INCOMPLETE = "incomplete"
    MISSING = "missing"
    INACTIVE_ZONE = "inactive_zone"


QUALITY_RANK: dict[str, int] = {
    PointQuality.MISSING: 0,
    PointQuality.INACTIVE_ZONE: 0,
    PointQuality.INCOMPLETE: 1,
    PointQuality.ESTIMATED: 2,
    PointQuality.MEASURED: 3,
}

_SHORT_CODE = {
    PointQuality.MEASURED: "m",
    PointQuality.ESTIMATED: "e",
    PointQuality.INCOMPLETE: "i",
    PointQuality.INACTIVE_ZONE: "z",
}
_FROM_SHORT_CODE = {v: k for k, v in _SHORT_CODE.items()}

_NUMERIC_QUALITIES = {
    PointQuality.MEASURED,
    PointQuality.ESTIMATED,
    PointQuality.INCOMPLETE,
}
_STORED_QUALITIES = _NUMERIC_QUALITIES | {PointQuality.INACTIVE_ZONE}


def can_overwrite_quality(existing: str | None, incoming: str | None) -> bool:
    """Return True if an incoming measurement may replace an existing hour."""
    inc = str(incoming or PointQuality.MISSING)
    if inc not in _NUMERIC_QUALITIES:
        return False
    if existing is None:
        return True
    ex = str(existing)
    if ex not in _NUMERIC_QUALITIES:
        return True
    return QUALITY_RANK.get(inc, 0) >= QUALITY_RANK.get(ex, 0)


def _to_utc_dt(value: Any) -> datetime:
    """Convert timestamp or datetime to timezone-aware UTC datetime."""
    if isinstance(value, (int, float)):
        return dt_util.utc_from_timestamp(value)
    if isinstance(value, datetime):
        return dt_util.as_utc(value)
    raise TypeError(f"Unsupported timestamp type: {type(value)!r}")


def _hour_key(dt_utc: datetime) -> int:
    """Return canonical integer UTC timestamp for an hourly bucket."""
    return int(dt_utc.timestamp())


def merge_dst_duplicate_points(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort points chronologically and merge duplicate UTC timestamps.

    On DST spring-forward transitions, local hour 02:00 does not exist so two
    entries can map to the same UTC hour. Values are summed and quality takes
    the lowest rank among numeric contributors (conservative).
    """
    if not points:
        return []

    normalized: list[dict[str, Any]] = []
    for point in points:
        try:
            dt_utc = _to_utc_dt(point["dt"])
        except (KeyError, TypeError, ValueError):
            continue
        raw_val = point.get("value")
        quality = str(point.get("quality") or (
            PointQuality.MISSING if raw_val is None else PointQuality.MEASURED
        ))
        normalized.append(
            {
                "dt": dt_utc,
                "value": float(raw_val) if raw_val is not None else None,
                "quality": quality,
            }
        )

    normalized.sort(key=lambda x: x["dt"])

    merged: list[dict[str, Any]] = []
    for point in normalized:
        if not merged or merged[-1]["dt"] != point["dt"]:
            merged.append(dict(point))
            continue

        prev = merged[-1]
        p_val, c_val = prev["value"], point["value"]
        if p_val is None and c_val is None:
            # Keep whichever quality is more specific (e.g. inactive vs missing)
            if prev["quality"] == PointQuality.MISSING:
                prev["quality"] = point["quality"]
            continue
        if p_val is None:
            prev["value"] = c_val
            prev["quality"] = (
                PointQuality.INCOMPLETE
                if QUALITY_RANK.get(point["quality"], 0) >= QUALITY_RANK[PointQuality.INCOMPLETE]
                else point["quality"]
            )
        elif c_val is None:
            prev["quality"] = (
                PointQuality.INCOMPLETE
                if QUALITY_RANK.get(prev["quality"], 0) >= QUALITY_RANK[PointQuality.INCOMPLETE]
                else prev["quality"]
            )
        else:
            prev["value"] = p_val + c_val
            # Conservative quality: lowest rank among the two numeric parts
            if QUALITY_RANK.get(point["quality"], 0) < QUALITY_RANK.get(prev["quality"], 0):
                prev["quality"] = point["quality"]

    return merged


def reconcile_statistics_series(
    incoming_points: list[dict[str, Any]],
    existing_records: list[dict[str, Any]] | None,
    existing_qualities: dict[int, str] | None,
    price: float,
    entity_id: str,
    anchor_sum: float = 0.0,
    max_hourly_kwh: float = MAX_HOURLY_KWH,
    cost_anchor_sum: float = 0.0,
    existing_cost_records: list[dict[str, Any]] | None = None,
    rate_resolver: Callable[[datetime], RateResolution] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[int, str]]:
    """Reconcile incoming hourly points with existing recorder statistics.

    Costs are summed incrementally per hour using the rate active at that
    hour's timestamp (never ``running_energy_sum * current_price``) so past
    costs remain unchanged when prices change (#48A).

    Returns ``(energy_stats, cost_stats, quality_updates)`` where:
    - ``energy_stats`` / ``cost_stats`` contain only rows from the earliest
      inserted or corrected hour onward (empty list when nothing changed).
    - ``quality_updates`` maps ``{epoch_hour_int: quality_str}`` for newly
      written, inactive-zone, or quality-upgraded hours.
    """
    merged = merge_dst_duplicate_points(incoming_points)
    valid_incoming: list[dict[str, Any]] = []
    inactive_hours: list[int] = []
    for pt in merged:
        val = pt["value"]
        quality = pt["quality"]
        if quality == PointQuality.INACTIVE_ZONE and val is None:
            inactive_hours.append(_hour_key(pt["dt"]))
            continue
        if val is None or quality not in _NUMERIC_QUALITIES:
            continue
        if val < 0 or val > max_hourly_kwh:
            _LOGGER.warning(
                "Spike guard: skipping %.1f kWh for %s at %s",
                val,
                entity_id,
                pt["dt"],
            )
            continue
        valid_incoming.append(pt)

    if not valid_incoming and not inactive_hours:
        return [], [], {}

    qual_map = dict(existing_qualities or {})
    timeline: dict[int, dict[str, Any]] = {}

    for rec in existing_records or []:
        if rec.get("start") is None or rec.get("sum") is None:
            continue
        rec_dt = _to_utc_dt(rec["start"])
        hkey = _hour_key(rec_dt)
        raw_state = rec.get("state")
        timeline[hkey] = {
            "dt": rec_dt,
            "value": float(raw_state) if raw_state is not None else 0.0,
            "quality": qual_map.get(hkey, PointQuality.MEASURED),
            "existing": True,
            "orig_sum": float(rec["sum"]),
        }

    quality_updates: dict[int, str] = {}
    earliest_changed_key: int | None = None

    # Record known inactive-zone hours (never write fake 0.0 rows to Recorder,
    # never overwrite existing numeric rows, and prevent false gap-healing loops)
    for hkey in inactive_hours:
        if hkey not in timeline and qual_map.get(hkey) != PointQuality.INACTIVE_ZONE:
            quality_updates[hkey] = PointQuality.INACTIVE_ZONE

    if not valid_incoming:
        return [], [], quality_updates

    for pt in valid_incoming:
        hkey = _hour_key(pt["dt"])
        val = float(pt["value"])
        inc_q = pt["quality"]

        if hkey not in timeline:
            timeline[hkey] = {
                "dt": pt["dt"],
                "value": val,
                "quality": inc_q,
                "existing": False,
                "orig_sum": None,
            }
            quality_updates[hkey] = inc_q
            if earliest_changed_key is None or hkey < earliest_changed_key:
                earliest_changed_key = hkey
            continue

        cur = timeline[hkey]
        cur_q = cur["quality"]
        if not can_overwrite_quality(cur_q, inc_q):
            _LOGGER.debug(
                "Quality guard: keeping %s (%s) over incoming %s (%s) for %s at %s",
                cur["value"],
                cur_q,
                val,
                inc_q,
                entity_id,
                pt["dt"],
            )
            continue

        val_changed = abs(val - cur["value"]) > 1e-9
        q_upgraded = QUALITY_RANK.get(inc_q, 0) > QUALITY_RANK.get(cur_q, 0)

        if val_changed:
            cur["value"] = val
            cur["quality"] = inc_q
            quality_updates[hkey] = inc_q
            if earliest_changed_key is None or hkey < earliest_changed_key:
                earliest_changed_key = hkey
        elif q_upgraded:
            cur["quality"] = inc_q
            quality_updates[hkey] = inc_q

    if earliest_changed_key is None:
        return [], [], quality_updates

    # Anchor energy running sum to the latest existing record strictly before earliest_changed_key
    prior_keys = [k for k in timeline if k < earliest_changed_key and timeline[k]["orig_sum"] is not None]
    if prior_keys:
        running_sum = float(timeline[max(prior_keys)]["orig_sum"])
    else:
        running_sum = float(anchor_sum)

    # Anchor cost running sum independently from energy (#48A)
    cost_sum_by_key: dict[int, float] = {}
    for rec in existing_cost_records or []:
        if rec.get("start") is None or rec.get("sum") is None:
            continue
        cost_sum_by_key[_hour_key(_to_utc_dt(rec["start"]))] = float(rec["sum"])
    prior_cost_keys = [k for k in cost_sum_by_key if k < earliest_changed_key]
    if prior_cost_keys:
        running_cost_sum = cost_sum_by_key[max(prior_cost_keys)]
    else:
        running_cost_sum = float(cost_anchor_sum)

    energy_stats: list[dict[str, Any]] = []
    cost_stats: list[dict[str, Any]] = []

    for hkey in sorted(k for k in timeline if k >= earliest_changed_key):
        row = timeline[hkey]
        hourly_val = row["value"]
        running_sum += hourly_val
        energy_stats.append(
            {
                "start": row["dt"],
                "sum": running_sum,
                "state": hourly_val,
            }
        )
        if rate_resolver is not None:
            resolution = rate_resolver(row["dt"])
            if resolution.is_complete and resolution.total_pln_per_kwh is not None:
                hourly_cost = hourly_val * resolution.total_pln_per_kwh
                running_cost_sum += hourly_cost
                cost_stats.append(
                    {
                        "start": row["dt"],
                        "sum": running_cost_sum,
                        "state": hourly_cost,
                    }
                )
            else:
                _LOGGER.warning(
                    "Incomplete rate for %s at %s — skipping cost point instead of writing 0 PLN",
                    entity_id,
                    row["dt"],
                )
        else:
            hourly_cost = hourly_val * price
            running_cost_sum += hourly_cost
            cost_stats.append(
                {
                    "start": row["dt"],
                    "sum": running_cost_sum,
                    "state": hourly_cost,
                }
            )

    return energy_stats, cost_stats, quality_updates


def detect_gaps_in_window(
    records_by_eid: dict[str, list[dict[str, Any]]],
    known_inactive_by_eid: dict[str, set[int]] | None = None,
) -> datetime | None:
    """Return earliest interior missing hour across active series, if any.

    Trailing hours not yet published by the operator and hours already known
    to be ``INACTIVE_ZONE`` are ignored so multi-zone alternation never
    triggers false gap-healing loops.
    """
    earliest_gap: int | None = None
    inactive_map = known_inactive_by_eid or {}

    for eid, records in records_by_eid.items():
        keys = sorted(
            {
                _hour_key(_to_utc_dt(r["start"]))
                for r in (records or [])
                if r.get("start") is not None
            }
        )
        if len(keys) < 2:
            continue
        known_inactive = inactive_map.get(eid) or set()
        for i in range(1, len(keys)):
            if keys[i] - keys[i - 1] > 3600:
                gap_key = None
                h = keys[i - 1] + 3600
                while h < keys[i]:
                    if h not in known_inactive:
                        gap_key = h
                        break
                    h += 3600
                if gap_key is not None:
                    if earliest_gap is None or gap_key < earliest_gap:
                        earliest_gap = gap_key
                    break

    if earliest_gap is None:
        return None
    return dt_util.utc_from_timestamp(earliest_gap)


class QualityStore:
    """Lightweight HA Store holding hourly measurement quality markers.

    Home Assistant's recorder ``statistics`` table has no quality column, so
    we persist compact codes (``m``/``e``/``i``) per ``statistic_id`` to
    prevent estimates or gaps from overwriting confirmed measurements after
    restarts and to track hours awaiting reconciliation.
    """

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self._store = None
        self._loaded = False
        self._dirty = False
        self._series: dict[str, dict[int, str]] = {}

    def _ensure_store(self):
        if self._store is None:
            from homeassistant.helpers.storage import Store

            self._store = Store(
                self.hass,
                QUALITY_STORE_VERSION,
                f"{DOMAIN}.quality.{self.entry_id}",
            )
        return self._store

    async def async_load(self) -> None:
        """Load persisted quality markers once."""
        if self._loaded:
            return
        try:
            raw = await self._ensure_store().async_load()
        except Exception as err:
            _LOGGER.warning("Could not load quality store for %s: %s", self.entry_id, err)
            raw = None

        self._series = {}
        if isinstance(raw, dict):
            raw_series = raw.get("series")
            if isinstance(raw_series, dict):
                for stat_id, hour_map in raw_series.items():
                    if not isinstance(hour_map, dict):
                        continue
                    parsed: dict[int, str] = {}
                    for k, code in hour_map.items():
                        try:
                            q = _FROM_SHORT_CODE.get(code, code)
                            if q in _STORED_QUALITIES:
                                parsed[int(k)] = q
                        except (TypeError, ValueError):
                            continue
                    if parsed:
                        self._series[str(stat_id)] = parsed
        self._loaded = True

    def get_series(self, statistic_id: str) -> dict[int, str]:
        """Return known quality markers for a statistic_id."""
        return dict(self._series.get(statistic_id, {}))

    def get_inactive_hours(self, statistic_id: str) -> set[int]:
        """Return epoch-hour keys known to be inactive_zone for a statistic_id."""
        return {
            hkey
            for hkey, q in self._series.get(statistic_id, {}).items()
            if q == PointQuality.INACTIVE_ZONE
        }

    def update_series(self, statistic_id: str, updates: dict[int, str]) -> bool:
        """Merge quality updates for a statistic_id; return True if modified."""
        if not updates:
            return False
        target = self._series.setdefault(statistic_id, {})
        changed = False
        for hkey, q in updates.items():
            if q not in _STORED_QUALITIES:
                continue
            if target.get(hkey) != q:
                target[hkey] = q
                changed = True
        if changed:
            self._dirty = True
        return changed

    def find_earliest_pending(self, statistic_ids: list[str]) -> datetime | None:
        """Return earliest hour marked estimated/incomplete across given series."""
        earliest: int | None = None
        for sid in statistic_ids:
            for hkey, q in self._series.get(sid, {}).items():
                if q in (PointQuality.ESTIMATED, PointQuality.INCOMPLETE):
                    if earliest is None or hkey < earliest:
                        earliest = hkey
        if earliest is None:
            return None
        return dt_util.utc_from_timestamp(earliest)

    def _prune(self) -> dict[str, dict[str, str]]:
        """Keep all pending (e/i) hours plus confirmed/inactive (m/z) within retention window."""
        cutoff = int(
            (datetime.now(TIMEZONE) - timedelta(days=QUALITY_RETENTION_DAYS)).timestamp()
        )
        serialized: dict[str, dict[str, str]] = {}
        for sid, hour_map in self._series.items():
            kept = {
                str(hkey): _SHORT_CODE[q]
                for hkey, q in hour_map.items()
                if q in _SHORT_CODE
                and (
                    q in (PointQuality.ESTIMATED, PointQuality.INCOMPLETE)
                    or hkey >= cutoff
                )
            }
            if kept:
                serialized[sid] = kept
        return serialized

    async def async_save(self, force: bool = False) -> None:
        """Persist quality store when modified."""
        if not self._dirty and not force:
            return
        try:
            await self._ensure_store().async_save(
                {"version": QUALITY_STORE_VERSION, "series": self._prune()}
            )
            self._dirty = False
        except Exception as err:
            _LOGGER.warning("Could not save quality store for %s: %s", self.entry_id, err)

    async def async_remove(self) -> None:
        """Remove persisted store when the config entry is deleted."""
        try:
            await self._ensure_store().async_remove()
        except Exception as err:
            _LOGGER.debug("Could not remove quality store for %s: %s", self.entry_id, err)
        self._series.clear()
        self._dirty = False


def normalize_day_points(items: list | None) -> list[dict[str, Any]]:
    """Normalize either rich metadata dicts or legacy (value, tm_ms) tuples."""
    normalized: list[dict[str, Any]] = []
    for item in items or []:
        if isinstance(item, dict) and "tm_ms" in item:
            tm_ms = item["tm_ms"]
            val = item.get("value")
            quality = str(
                item.get("quality")
                or (PointQuality.MISSING if val is None else PointQuality.MEASURED)
            )
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            val, tm_ms = item[0], item[1]
            quality = PointQuality.MISSING if val is None else PointQuality.MEASURED
        else:
            continue

        if val is None or quality not in _NUMERIC_QUALITIES:
            continue
        if float(val) < 0:
            continue

        hour_dt = dt_util.as_utc(datetime.fromtimestamp(tm_ms / 1000, tz=TIMEZONE))
        normalized.append({"dt": hour_dt, "value": float(val), "quality": quality})
    return normalized


async def _fetch_day_with_metadata(api, meter_point_id: str, target_day: datetime) -> dict:
    """Call api.async_get_history_hourly with metadata when supported."""
    try:
        return await api.async_get_history_hourly(
            meter_point_id,
            target_day,
            include_timestamps=True,
            include_metadata=True,
            raise_on_error=True,
        )
    except TypeError:
        # Backwards compatibility for legacy fakes/mocks in tests
        return await api.async_get_history_hourly(
            meter_point_id, target_day, include_timestamps=True
        )


def _get_quality_store(hass: HomeAssistant, entry: ConfigEntry) -> QualityStore | None:
    """Return existing QualityStore attached to entry runtime data, if any."""
    entry_data = hass.data.get(DOMAIN, {}).get(getattr(entry, "entry_id", None))
    if isinstance(entry_data, dict):
        store = entry_data.get("quality_store")
        if isinstance(store, QualityStore):
            return store
    return None


async def async_import_meter_history(
    hass: HomeAssistant,
    api,
    meter: dict,
    start_date: datetime,
    days: int,
    entry: ConfigEntry,
    import_fn: Callable,
) -> None:
    """Import historical data for a single meter via the unified pipeline."""
    meter_point_id = meter["meter_point_id"]
    meter_id = meter.get("meter_serial", meter_point_id)
    serial = meter_id
    has_zones = meter.get("zone_count", 1) > 1

    _LOGGER.info(
        "Starting history import for meter %s (%d days from %s, zones=%s)",
        serial,
        days,
        start_date.date(),
        has_zones,
    )

    persistent_notification.async_create(
        hass,
        f"Rozpoczęto pobieranie historii dla licznika {serial}\n"
        f"Zakres: {days} dni od {start_date.date()}"
        + (f"\nTaryfa wielostrefowa: {meter.get('tariff')}" if has_zones else ""),
        title="Energa: Import Historii",
        notification_id=f"energa_import_{meter_id}",
    )

    try:
        keys = ["import", "export"]
        if has_zones:
            keys.extend(["import_1", "import_2", "export_1", "export_2"])
        points_by_key: dict[str, list[dict[str, Any]]] = {k: [] for k in keys}

        start_day = start_date.date() if isinstance(start_date, datetime) else start_date
        today = datetime.now(TIMEZONE).date()
        clamped_days = max(1, min(int(days), MAX_HISTORY_DAYS))
        if clamped_days != days:
            _LOGGER.warning(
                "Clamping requested history import days from %s to %d for meter %s",
                days,
                clamped_days,
                serial,
            )

        requested_end = start_day + timedelta(days=clamped_days - 1)
        if start_day > today:
            _LOGGER.warning(
                "Start date %s is in the future (today=%s); nothing to import for %s",
                start_day,
                today,
                serial,
            )
            total_days = 0
        else:
            if requested_end < today:
                extra_days = (today - requested_end).days
                _LOGGER.info(
                    "Extending import to today (+%d extra days) for sum continuity",
                    extra_days,
                )
                end_day = today
            else:
                end_day = min(requested_end, today)

            if (end_day - start_day).days + 1 > MAX_HISTORY_DAYS:
                new_start = end_day - timedelta(days=MAX_HISTORY_DAYS - 1)
                _LOGGER.warning(
                    "History import range %s..%s exceeds %d days; clamping start to %s",
                    start_day,
                    end_day,
                    MAX_HISTORY_DAYS,
                    new_start,
                )
                start_day = new_start

            total_days = (end_day - start_day).days + 1

        failed_days = 0
        for day_offset in range(total_days):
            day = start_day + timedelta(days=day_offset)
            target_day = datetime(
                day.year, day.month, day.day, 0, 0, 0, tzinfo=TIMEZONE
            )

            await asyncio.sleep(0.5)

            try:
                day_data = await _fetch_day_with_metadata(api, meter_point_id, target_day)
            except Exception as err:
                failed_days += 1
                _LOGGER.warning("Failed to fetch day %s: %s", day, err)
                continue

            for key in keys:
                points_by_key[key].extend(normalize_day_points(day_data.get(key)))

        quality_store = _get_quality_store(hass, entry)
        if quality_store is not None:
            await quality_store.async_load()

        async def _import_series(points: list[dict[str, Any]], entity_suffix: str) -> int:
            if not points:
                return 0

            price = get_price_for_key(
                dict(entry.options), entity_suffix, meter_id=str(serial)
            )
            energy_sensor_name = SUFFIX_TO_SENSOR_NAME.get(
                entity_suffix, f"panel_{entity_suffix}"
            )
            entity_id = f"sensor.energa_{meter_id}_{energy_sensor_name}"
            cost_entity_id = f"{entity_id}_cost"
            rate_table = build_rate_table_from_options(
                dict(entry.options), meter_id=str(serial)
            )

            # Load existing energy + cost recorder stats over [first_dt - 48h, last_dt + 48h]
            sorted_dts = sorted(p["dt"] for p in points)
            first_point_dt = sorted_dts[0]
            last_point_dt = sorted_dts[-1]
            existing_records: list[dict[str, Any]] = []
            existing_cost_records: list[dict[str, Any]] = []
            anchor_sum = 0.0
            cost_anchor_sum = 0.0

            try:
                from homeassistant.components.recorder import get_instance
                from homeassistant.components.recorder.statistics import (
                    get_last_statistics,
                    statistics_during_period,
                )

                window_start = first_point_dt - timedelta(hours=48)
                window_end = last_point_dt + timedelta(hours=48)
                prev_stats = await get_instance(hass).async_add_executor_job(
                    statistics_during_period,
                    hass,
                    window_start,
                    window_end,
                    [entity_id, cost_entity_id],
                    "hour",
                    None,
                    {"sum", "state"},
                )
                if prev_stats and prev_stats.get(entity_id):
                    existing_records = list(prev_stats[entity_id])
                    valid_prev = [
                        r
                        for r in existing_records
                        if r.get("sum") is not None and _to_utc_dt(r["start"]) < first_point_dt
                    ]
                    if valid_prev:
                        anchor_sum = float(valid_prev[-1]["sum"])
                else:
                    last_stats = await get_instance(hass).async_add_executor_job(
                        get_last_statistics,
                        hass,
                        1,
                        entity_id,
                        True,
                        {"sum", "start"},
                    )
                    if last_stats and last_stats.get(entity_id):
                        last_rec = last_stats[entity_id][0]
                        if last_rec.get("start") is not None:
                            if _to_utc_dt(last_rec["start"]) < first_point_dt:
                                anchor_sum = float(last_rec.get("sum", 0.0))

                if prev_stats and prev_stats.get(cost_entity_id):
                    existing_cost_records = list(prev_stats[cost_entity_id])
                    valid_cost_prev = [
                        r
                        for r in existing_cost_records
                        if r.get("sum") is not None and _to_utc_dt(r["start"]) < first_point_dt
                    ]
                    if valid_cost_prev:
                        cost_anchor_sum = float(valid_cost_prev[-1]["sum"])
            except Exception as err:
                _LOGGER.warning(
                    "Could not anchor statistics sum for %s: %s", entity_id, err
                )

            existing_qualities = (
                quality_store.get_series(entity_id) if quality_store is not None else {}
            )
            energy_stats, cost_stats, quality_updates = reconcile_statistics_series(
                incoming_points=points,
                existing_records=existing_records,
                existing_qualities=existing_qualities,
                price=price,
                entity_id=entity_id,
                anchor_sum=anchor_sum,
                cost_anchor_sum=cost_anchor_sum,
                existing_cost_records=existing_cost_records,
                rate_resolver=lambda dt_utc: resolve_rate_at(
                    rate_table, dt_utc, entity_suffix, meter_id=str(serial)
                ),
            )

            if quality_store is not None and quality_updates:
                quality_store.update_series(entity_id, quality_updates)

            if not energy_stats:
                _LOGGER.info("No new or changed statistics for %s", entity_id)
                return 0

            metadata = StatisticMetaData(
                source="recorder",
                statistic_id=entity_id,
                name=None,
                unit_of_measurement="kWh",
                has_mean=False,
                has_sum=True,
                mean_type=StatisticMeanType.NONE,
                unit_class="energy",
            )
            import_fn(hass, metadata, energy_stats)
            _LOGGER.info(
                "Imported %d energy statistics for %s", len(energy_stats), entity_id
            )

            cost_entity_id = f"{entity_id}_cost"
            cost_metadata = StatisticMetaData(
                source="recorder",
                statistic_id=cost_entity_id,
                name=COST_NAME_MAP.get(entity_suffix, f"Koszt {entity_suffix}"),
                unit_of_measurement="PLN",
                has_mean=False,
                has_sum=True,
                mean_type=StatisticMeanType.NONE,
                unit_class=None,
            )
            import_fn(hass, cost_metadata, cost_stats)
            _LOGGER.info(
                "Imported %d cost statistics for %s (price: %.4f PLN/kWh)",
                len(cost_stats),
                cost_entity_id,
                price,
            )
            return len(energy_stats)

        if has_zones:
            count_1 = await _import_series(points_by_key.get("import_1", []), "import_1")
            count_2 = await _import_series(points_by_key.get("import_2", []), "import_2")
            count_exp1 = await _import_series(points_by_key.get("export_1", []), "export_1")
            count_exp2 = await _import_series(points_by_key.get("export_2", []), "export_2")
            total_count = count_1 + count_2 + count_exp1 + count_exp2
            detail = (
                f"(Import S1: {count_1}, S2: {count_2}, "
                f"Export S1: {count_exp1}, S2: {count_exp2})"
            )
        else:
            count_import = await _import_series(points_by_key["import"], "import")
            count_export = await _import_series(points_by_key["export"], "export")
            total_count = count_import + count_export
            detail = f"(Import: {count_import}, Export: {count_export})"

        if quality_store is not None:
            await quality_store.async_save()

        warning_line = (
            f"\nPominięte dni z błędem API: {failed_days}" if failed_days else ""
        )
        persistent_notification.async_create(
            hass,
            f"Zakończono import dla licznika {serial}\n"
            f"Zaimportowano {total_count} punktów danych\n"
            f"{detail}{warning_line}",
            title="Energa: Sukces",
            notification_id=f"energa_import_{meter_id}",
        )
        _LOGGER.info(
            "History import complete for %s: %d points (failed_days=%d)",
            serial,
            total_count,
            failed_days,
        )

    except Exception as err:
        _LOGGER.error("History import failed for %s: %s", serial, err, exc_info=True)
        persistent_notification.async_create(
            hass,
            f"Błąd importu historii dla {serial}: {err}",
            title="Energa: Błąd",
            notification_id=f"energa_import_{meter_id}",
        )
