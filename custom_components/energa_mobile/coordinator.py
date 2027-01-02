"""Data update coordinator for Energa My Meter."""

from __future__ import annotations

import logging
import time
from datetime import datetime as dt_datetime
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .api import EnergaAuthError, EnergaConnectionError, EnergaTokenExpiredError
from .const import DOMAIN, MAX_HISTORY_DAYS, TIMEZONE, filter_active_meters
from .statistics import (
    GAP_CHECK_HOURS,
    QualityStore,
    detect_gaps_in_window,
)

_LOGGER = logging.getLogger(__name__)


class EnergaCoordinator(DataUpdateCoordinator):
    """Coordinator for fetching Energa data with smart fetch."""

    def __init__(self, hass: HomeAssistant, api, entry) -> None:
        """Initialize coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="Energa My Meter",
            update_interval=timedelta(hours=1),  # Hourly updates
        )
        self.api = api
        self.entry = entry
        self._hourly_stats: dict = {}  # {meter_id: {"import_1": [...], "import_2": [...], ...}}
        self._pre_fetched_stats: dict = {}  # {entity_id: {"sum": x, "start": dt}}
        self._pre_fetched_cost_stats: dict = {}  # {cost_entity_id: {"sum": x, "start": dt}}
        self._recent_stats: dict[str, list[dict]] = {}  # {entity_id: [rows in last 72h]}
        self._recent_cost_stats: dict[str, list[dict]] = {}  # {cost_entity_id: [rows in last 72h]}
        self._last_stats_checked: set[str] = set()  # entity_ids queried in current cycle
        self._meter_totals: dict = {}  # {meter_id: {"import_1": x, "import_2": y, ...}}
        self._fetch_hourly_stats: bool = True

        entry_id = getattr(entry, "entry_id", None)
        self.quality_store = QualityStore(
            hass, str(entry_id) if isinstance(entry_id, str) else "default"
        )
        if isinstance(entry_id, str) and isinstance(
            hass.data.get(DOMAIN, {}).get(entry_id), dict
        ):
            hass.data[DOMAIN][entry_id]["quality_store"] = self.quality_store

        # Baseline performance metrics (for #46 before/after comparisons)
        self._refresh_count: int = 0
        self._initial_refresh_duration_ms: float | None = None
        self._initial_refresh_requests: int | None = None
        self._last_refresh_duration_ms: float | None = None
        self._last_refresh_requests: int = 0
        self._last_refresh_hourly_stats: bool = False

    def _get_api_request_count(self) -> int:
        """Return cumulative API request count when supported by the client."""
        get_metrics = getattr(self.api, "get_metrics", None)
        if callable(get_metrics):
            metrics = get_metrics()
            if isinstance(metrics, dict):
                count = metrics.get("request_count")
                if isinstance(count, (int, float)):
                    return int(count)
        return 0

    def get_metrics(self) -> dict[str, Any]:
        """Return non-sensitive coordinator performance metrics."""
        return {
            "refresh_count": self._refresh_count,
            "initial_refresh_duration_ms": self._initial_refresh_duration_ms,
            "initial_refresh_requests": self._initial_refresh_requests,
            "last_refresh_duration_ms": self._last_refresh_duration_ms,
            "last_refresh_requests": self._last_refresh_requests,
            "last_refresh_hourly_stats": self._last_refresh_hourly_stats,
            "cached_entity_stats_count": len(self._pre_fetched_stats),
        }

    async def _async_update_data(self):
        """Fetch data from API using smart fetch pattern."""
        is_top_level = not getattr(self, "_retrying", False)
        start_mono = time.monotonic() if is_top_level else None
        start_reqs = self._get_api_request_count() if is_top_level else 0
        hourly_enabled = self._fetch_hourly_stats

        try:
            # Fetch meter data (force_refresh=True to update total readings
            # from lastMeasurements on every cycle — fixes #20, #22)
            meters = await self.api.async_get_data(force_refresh=True)

            # Filter active meters
            active_meters = filter_active_meters(meters)

            for meter in active_meters:
                meter_id = meter["meter_point_id"]
                has_zones = meter.get("zone_count", 1) > 1

                # Store meter totals for reference
                totals = {
                    "import": float(meter.get("total_plus", 0) or 0),
                    "export": float(meter.get("total_minus", 0) or 0),
                }
                if has_zones:
                    totals["import_1"] = float(meter.get("total_plus_1", 0) or 0)
                    totals["import_2"] = float(meter.get("total_plus_2", 0) or 0)
                    totals["export_1"] = float(meter.get("total_minus_1", 0) or 0)
                    totals["export_2"] = float(meter.get("total_minus_2", 0) or 0)
                self._meter_totals[meter_id] = totals

                if not self._fetch_hourly_stats:
                    _LOGGER.debug(
                        "Skipping hourly statistics fetch for %s (deferred to background)",
                        meter_id,
                    )
                    continue

                # Load persisted quality markers once (used for gap/estimate reconciliation)
                await self.quality_store.async_load()

                # Pre-fetch last statistics and recent 72h window for this meter
                has_export = bool(meter.get("obis_minus"))
                await self._fetch_last_stats_for_meter(
                    meter_id, has_zones, has_export=has_export
                )

                # Query earliest cursor across all active series + gaps/pending (#46/#47)
                start_date = await self._get_smart_start_date(
                    meter_id, has_zones, has_export=has_export
                )

                try:
                    try:
                        stats = await self.api.async_get_hourly_statistics(
                            meter_id, start_date=start_date, include_metadata=True
                        )
                    except TypeError:
                        stats = await self.api.async_get_hourly_statistics(
                            meter_id, start_date=start_date
                        )
                    self._hourly_stats[meter_id] = stats
                except EnergaTokenExpiredError:
                    raise  # Propagate to outer handler for re-login
                except Exception as err:
                    _LOGGER.warning(
                        "Failed to fetch hourly stats for %s: %s", meter_id, err
                    )
                    self._hourly_stats[meter_id] = {"import": [], "export": []}

            return active_meters

        except EnergaTokenExpiredError:
            if getattr(self, "_retrying", False):
                raise UpdateFailed("Token expired again after re-login")
            _LOGGER.debug("Token expired, attempting re-login")
            try:
                await self.api.async_login()
                self._retrying = True
                try:
                    return await self._async_update_data()
                finally:
                    self._retrying = False
            except EnergaAuthError as err:
                raise UpdateFailed(f"Auth error after token refresh: {err}") from err

        except EnergaConnectionError as err:
            raise UpdateFailed(f"Connection error: {err}") from err

        except Exception as err:
            raise UpdateFailed(f"Unexpected error: {err}") from err

        finally:
            if is_top_level and start_mono is not None:
                duration_ms = round((time.monotonic() - start_mono) * 1000, 1)
                requests_used = max(0, self._get_api_request_count() - start_reqs)
                self._refresh_count += 1
                self._last_refresh_duration_ms = duration_ms
                self._last_refresh_requests = requests_used
                self._last_refresh_hourly_stats = hourly_enabled
                if self._initial_refresh_duration_ms is None:
                    self._initial_refresh_duration_ms = duration_ms
                    self._initial_refresh_requests = requests_used
                _LOGGER.debug(
                    "Refresh #%d completed in %.1f ms (%d requests, hourly_stats=%s)",
                    self._refresh_count,
                    duration_ms,
                    requests_used,
                    hourly_enabled,
                )

    def _active_suffixes(
        self, has_zones: bool = False, has_export: bool = True
    ) -> list[str]:
        if has_zones:
            return (
                ["import_1", "import_2", "export_1", "export_2"]
                if has_export
                else ["import_1", "import_2"]
            )
        return ["import", "export"] if has_export else ["import"]

    async def _get_smart_start_date(
        self, meter_id: str, has_zones: bool = False, has_export: bool = True
    ):
        """Get start_date as earliest cursor across all active series, gaps, and estimates."""
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import get_last_statistics
        from homeassistant.helpers import entity_registry as er
        from homeassistant.util import dt as dt_util

        tz = TIMEZONE
        now = dt_datetime.now(tz)
        default_start = now - timedelta(days=30)
        earliest_allowed = now - timedelta(days=MAX_HISTORY_DAYS - 1)

        registry = er.async_get(self.hass)
        uid_to_eid = {
            entity.unique_id: entity.entity_id
            for entity in registry.entities.values()
            if entity.platform == DOMAIN
        }
        suffixes = self._active_suffixes(has_zones=has_zones, has_export=has_export)
        entity_ids = [
            uid_to_eid[f"energa_{meter_id}_{suffix}_stats"]
            for suffix in suffixes
            if f"energa_{meter_id}_{suffix}_stats" in uid_to_eid
        ]

        if not entity_ids:
            _LOGGER.debug(
                "No entity found for meter %s, using default 30 days", meter_id
            )
            return default_start

        def _compute_start(last_rec: dict | None):
            if not last_rec:
                return None
            last_ts = last_rec.get("start")
            if not last_ts:
                return None
            if isinstance(last_ts, (int, float)):
                last_dt = dt_util.utc_from_timestamp(last_ts).astimezone(tz)
            else:
                last_dt = last_ts.astimezone(tz)
            return last_dt, last_dt + timedelta(hours=1)

        candidate_starts: list[dt_datetime] = []
        primary_uid = (
            f"energa_{meter_id}_import_1_stats"
            if has_zones
            else f"energa_{meter_id}_import_stats"
        )
        primary_eid = uid_to_eid.get(primary_uid)

        # Reuse pre-fetched statistics for every checked active series, advancing
        # past known inactive_zone hours so holiday/weekend off-peak days do not
        # force inactive zones to re-fetch previous days after midnight.
        checked_any = False
        for eid in entity_ids:
            if eid in self._last_stats_checked:
                checked_any = True
                computed = _compute_start(self._pre_fetched_stats.get(eid))
                if computed is not None:
                    last_dt, start_dt = computed
                    inactive_hours = self.quality_store.get_inactive_hours(eid)
                    cursor = start_dt
                    while int(cursor.timestamp()) in inactive_hours:
                        cursor += timedelta(hours=1)
                    if cursor > start_dt:
                        _LOGGER.debug(
                            "Advancing smart fetch cursor for %s past contiguous inactive_zone to %s (last_stat=%s)",
                            eid,
                            cursor,
                            last_dt,
                        )
                        start_dt = cursor
                    else:
                        _LOGGER.debug(
                            "Smart fetch candidate for %s (pre-fetched): last_stat=%s, start=%s",
                            eid,
                            last_dt,
                            start_dt,
                        )
                    candidate_starts.append(start_dt)

        if not checked_any and primary_eid:
            # Fallback query when called without prior _fetch_last_stats_for_meter
            try:
                last_stats = await get_instance(self.hass).async_add_executor_job(
                    get_last_statistics, self.hass, 1, primary_eid, True, {"sum"}
                )
                if last_stats.get(primary_eid):
                    computed = _compute_start(last_stats[primary_eid][0])
                    if computed is not None:
                        last_dt, start_dt = computed
                        _LOGGER.debug(
                            "Smart fetch for %s: last_stat=%s, start=%s",
                            primary_eid,
                            last_dt,
                            start_dt,
                        )
                        candidate_starts.append(start_dt)
            except Exception as err:
                _LOGGER.warning("Failed to query last stats for %s: %s", primary_eid, err)

        # Pull back if there are interior gaps in recent 72h or pending est/incomplete hours
        # (ignoring hours already recorded as INACTIVE_ZONE in QualityStore).
        recent_for_meter = {
            eid: self._recent_stats.get(eid, []) for eid in entity_ids
        }
        known_inactive_for_meter = {
            eid: self.quality_store.get_inactive_hours(eid) for eid in entity_ids
        }
        earliest_gap = detect_gaps_in_window(
            recent_for_meter, known_inactive_by_eid=known_inactive_for_meter
        )
        if earliest_gap is not None:
            gap_local = earliest_gap.astimezone(tz)
            _LOGGER.info(
                "Detected interior gap for meter %s starting at %s; scheduling reconciliation",
                meter_id,
                gap_local,
            )
            candidate_starts.append(gap_local)

        earliest_pending = self.quality_store.find_earliest_pending(entity_ids)
        if earliest_pending is not None:
            pending_local = earliest_pending.astimezone(tz)
            _LOGGER.debug(
                "Pending estimated/incomplete hour for meter %s at %s",
                meter_id,
                pending_local,
            )
            candidate_starts.append(pending_local)

        if not candidate_starts:
            return default_start

        start_date = min(candidate_starts)
        return max(start_date, earliest_allowed)

    def get_hourly_stats(self, meter_id: str, data_key: str) -> list:
        """Get hourly statistics for a meter."""
        meter_stats = self._hourly_stats.get(meter_id, {})
        return meter_stats.get(data_key, [])

    def get_pre_fetched_stats(self) -> dict:
        """Get pre-fetched last statistics for all entities."""
        return self._pre_fetched_stats

    def get_pre_fetched_cost_stats(self) -> dict:
        """Get pre-fetched last cost statistics for all entities."""
        return self._pre_fetched_cost_stats

    def get_recent_stats(self, entity_id: str) -> list[dict]:
        """Get recent 72h recorder rows for an entity."""
        return list(self._recent_stats.get(entity_id, []))

    def get_recent_cost_stats(self, cost_entity_id: str) -> list[dict]:
        """Get recent 72h recorder rows for a cost entity."""
        return list(self._recent_cost_stats.get(cost_entity_id, []))

    def get_quality_store(self) -> QualityStore:
        """Get persisted hourly quality store for this entry."""
        return self.quality_store

    def get_meter_total(self, meter_id: str, data_key: str) -> float:
        """Get meter total reading from API data."""
        totals = self._meter_totals.get(meter_id, {})
        return totals.get(data_key, 0.0)

    async def _fetch_last_stats_for_meter(
        self, meter_id: str, has_zones: bool = False, has_export: bool = True
    ):
        """Pre-fetch last statistics and recent 72h window in a single executor job."""
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import (
            get_last_statistics,
            statistics_during_period,
        )
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(self.hass)
        suffixes = self._active_suffixes(has_zones=has_zones, has_export=has_export)

        uid_to_eid = {
            entity.unique_id: entity.entity_id
            for entity in registry.entities.values()
            if entity.platform == DOMAIN
        }
        entity_ids = [
            uid_to_eid[f"energa_{meter_id}_{suffix}_stats"]
            for suffix in suffixes
            if f"energa_{meter_id}_{suffix}_stats" in uid_to_eid
        ]
        if not entity_ids:
            return

        window_end = dt_datetime.now(TIMEZONE)
        window_start = window_end - timedelta(hours=GAP_CHECK_HOURS)
        cost_entity_ids = [f"{eid}_cost" for eid in entity_ids]
        all_window_ids = entity_ids + cost_entity_ids

        def _query_batch() -> tuple[
            dict[str, dict | None],
            set[str],
            dict[str, list[dict]],
            dict[str, list[dict]],
        ]:
            results: dict[str, dict | None] = {}
            errors: set[str] = set()
            for eid in entity_ids:
                try:
                    last_stats = get_last_statistics(
                        self.hass,
                        1,
                        eid,
                        True,
                        {"sum", "start"},
                    )
                    records = last_stats.get(eid) if last_stats else None
                    results[eid] = records[0] if records else None
                except Exception as err:
                    _LOGGER.debug("Could not pre-fetch stats for %s: %s", eid, err)
                    errors.add(eid)

            recent_map: dict[str, list[dict]] = {}
            recent_cost_map: dict[str, list[dict]] = {}
            try:
                period_res = statistics_during_period(
                    self.hass,
                    window_start,
                    window_end,
                    all_window_ids,
                    "hour",
                    None,
                    {"sum", "state"},
                )
                if isinstance(period_res, dict):
                    for eid in entity_ids:
                        rows = period_res.get(eid)
                        if isinstance(rows, list):
                            recent_map[eid] = rows
                    for ceid in cost_entity_ids:
                        rows = period_res.get(ceid)
                        if isinstance(rows, list):
                            recent_cost_map[ceid] = rows
            except Exception as err:
                _LOGGER.debug(
                    "Could not fetch recent %dh window for %s: %s",
                    GAP_CHECK_HOURS,
                    meter_id,
                    err,
                )
            return results, errors, recent_map, recent_cost_map

        results, errors, recent_map, recent_cost_map = await get_instance(
            self.hass
        ).async_add_executor_job(_query_batch)

        for eid in entity_ids:
            if eid in errors:
                self._last_stats_checked.discard(eid)
                continue
            self._last_stats_checked.add(eid)
            rec = results.get(eid)
            if rec is not None:
                self._pre_fetched_stats[eid] = rec
                _LOGGER.debug(
                    "Pre-fetched stats for %s: sum=%.3f",
                    eid,
                    rec.get("sum", 0),
                )
            else:
                self._pre_fetched_stats.pop(eid, None)
            if eid in recent_map:
                self._recent_stats[eid] = recent_map[eid]
            elif rec is None:
                self._recent_stats.pop(eid, None)

            ceid = f"{eid}_cost"
            c_rows = recent_cost_map.get(ceid)
            if c_rows:
                self._recent_cost_stats[ceid] = c_rows
                self._pre_fetched_cost_stats[ceid] = c_rows[-1]
            elif rec is None:
                self._recent_cost_stats.pop(ceid, None)
                self._pre_fetched_cost_stats.pop(ceid, None)
