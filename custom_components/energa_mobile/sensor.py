"""Sensor platform for Energa My Meter.

Clean rebuild based on thedeemling/hass-energa-my-meter architecture.
Implements invisible statistics sensors for Energy Dashboard integration.
Supports multi-zone tariffs (G12w: strefa 1 + strefa 2).
"""

import logging
from datetime import timedelta
from typing import override

from homeassistant.components.recorder.models import (
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.loader import async_get_integration

from .api import EnergaAuthError, EnergaConnectionError, EnergaTokenExpiredError
from .const import (
    CONF_BALANCE_BASELINE_EXPORT,
    CONF_BALANCE_BASELINE_IMPORT,
    CONF_PROSUMER_COEFFICIENT,
    DEFAULT_BALANCE_BASELINE,
    DEFAULT_PROSUMER_COEFFICIENT,
    DOMAIN,
    TIMEZONE,
    filter_active_meters,
    get_price_for_key,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Energa sensors from config entry."""
    api = hass.data[DOMAIN][entry.entry_id]["api"]

    # Get integration version for device info
    integration = await async_get_integration(hass, DOMAIN)
    sw_version = str(integration.version)  # Must be string for AwesomeVersion

    # Create coordinator
    coordinator = EnergaCoordinator(hass, api, entry)

    # Initial data fetch: meter readings only so HA startup is not blocked
    # by multi-day hourly statistics backfill (issue #43).
    coordinator._fetch_hourly_stats = False
    try:
        await coordinator.async_config_entry_first_refresh()
        _LOGGER.debug("Energa: Initial refresh successful")
    except Exception as err:
        _LOGGER.warning("Energa: Initial fetch failed, will retry: %s", err)
    finally:
        coordinator._fetch_hourly_stats = True

    # Reuse coordinator data from first refresh to avoid redundant API calls;
    # fall back to direct fetch only if coordinator data is empty.
    if isinstance(coordinator.data, list) and coordinator.data:
        meters_to_process = coordinator.data
        _LOGGER.info(
            "Energa: Using %d active meters from initial refresh for sensor setup",
            len(meters_to_process),
        )
    else:
        try:
            meters_list = await api.async_get_data(force_refresh=False)
            _LOGGER.info(
                "Energa: Fetched %d meters from API for sensor setup",
                len(meters_list) if meters_list else 0,
            )
        except Exception as err:
            _LOGGER.error("Energa: Failed to fetch meters for setup: %s", err)
            meters_list = []

        # Filter active meters (prefers total_plus > 0, falls back on new contracts)
        meters_to_process = filter_active_meters(meters_list, logger=_LOGGER)

    _LOGGER.info(
        "Energa: Creating sensors for %d active meters", len(meters_to_process)
    )

    # Create sensors for each meter
    sensors = []

    for meter in meters_to_process:
        meter_id = meter["meter_point_id"]
        serial = meter.get("meter_serial", meter_id)
        ppe = meter.get("ppe", meter_id)
        has_zones = meter.get("zone_count", 1) > 1

        custom_name = meter.get("meter_name")
        device_name = f"Energa {custom_name}" if custom_name else f"Energa {serial}"

        device_info = DeviceInfo(
            identifiers={(DOMAIN, str(serial))},
            name=device_name,
            manufacturer="Energa-Operator",
            model=f"PPE: {ppe}",
            configuration_url="https://mojlicznik.energa-operator.pl",
            sw_version=sw_version,
        )

        # === LIVE SENSORS ===

        # 1. Total Import (Grid consumption - lifetime counter)
        sensors.append(
            EnergaLiveSensor(
                coordinator=coordinator,
                meter_id=meter_id,
                data_key="total_plus",
                name="Stan Licznika Import",
                icon="mdi:counter",
                device_info=device_info,
            )
        )

        # 1b. Zone-specific Import totals for G12w (#29)
        if has_zones:
            sensors.append(
                EnergaLiveSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="total_plus_1",
                    name="Stan Licznika Import Strefa 1",
                    icon="mdi:counter",
                    device_info=device_info,
                )
            )
            sensors.append(
                EnergaLiveSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="total_plus_2",
                    name="Stan Licznika Import Strefa 2",
                    icon="mdi:counter",
                    device_info=device_info,
                )
            )

        # 2. Total Export (Production to grid - lifetime counter)
        if meter.get("total_minus"):
            sensors.append(
                EnergaLiveSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="total_minus",
                    name="Stan Licznika Export",
                    icon="mdi:counter",
                    device_info=device_info,
                )
            )

        # 2b. Zone-specific Export totals for G12w prosumers (#29)
        if has_zones and meter.get("total_minus"):
            sensors.append(
                EnergaLiveSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="total_minus_1",
                    name="Stan Licznika Export Strefa 1",
                    icon="mdi:counter",
                    device_info=device_info,
                )
            )
            sensors.append(
                EnergaLiveSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="total_minus_2",
                    name="Stan Licznika Export Strefa 2",
                    icon="mdi:counter",
                    device_info=device_info,
                )
            )

        # 3. Daily Import (Today's consumption - resets at midnight)
        sensors.append(
            EnergaLiveSensor(
                coordinator=coordinator,
                meter_id=meter_id,
                data_key="daily_pobor",
                name="Zużycie Dziś",
                icon="mdi:flash",
                device_info=device_info,
                state_class_override=SensorStateClass.TOTAL,
            )
        )

        # 4. Daily Export (Today's production - resets at midnight)
        if meter.get("obis_minus"):
            sensors.append(
                EnergaLiveSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="daily_produkcja",
                    name="Produkcja Dziś",
                    icon="mdi:solar-power",
                    device_info=device_info,
                    state_class_override=SensorStateClass.TOTAL,
                )
            )

        # === STATISTICS SENSORS (for Energy Dashboard) ===

        if has_zones:
            # G12w: Two zone-specific statistics sensors
            _LOGGER.info(
                "Energa: Creating zone-specific stats sensors for meter %s (G12w)",
                serial,
            )

            # Strefa 1 (droga)
            sensors.append(
                EnergaStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="import_1",
                    name="Panel Energia Strefa 1",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )
            sensors.append(
                EnergaCostStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="import_1",
                    name="Panel Energia Strefa 1 Koszt",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )

            # Strefa 2 (tania)
            sensors.append(
                EnergaStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="import_2",
                    name="Panel Energia Strefa 2",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )
            sensors.append(
                EnergaCostStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="import_2",
                    name="Panel Energia Strefa 2 Koszt",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )
        else:
            # Single-zone tariff: one statistics sensor
            sensors.append(
                EnergaStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="import",
                    name="Panel Energia Zużycie",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )
            sensors.append(
                EnergaCostStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="import",
                    name="Panel Energia Zużycie Koszt",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )

        # Export statistics
        if meter.get("obis_minus") and has_zones:
            # Per-zone export for G12w
            sensors.append(
                EnergaStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="export_1",
                    name="Panel Energia Produkcja Strefa 1",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )
            sensors.append(
                EnergaCostStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="export_1",
                    name="Panel Energia Produkcja Strefa 1 Rekompensata",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )
            sensors.append(
                EnergaStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="export_2",
                    name="Panel Energia Produkcja Strefa 2",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )
            sensors.append(
                EnergaCostStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="export_2",
                    name="Panel Energia Produkcja Strefa 2 Rekompensata",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )
        elif meter.get("obis_minus"):
            sensors.append(
                EnergaStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="export",
                    name="Panel Energia Produkcja",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )
            sensors.append(
                EnergaCostStatisticsSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    data_key="export",
                    name="Panel Energia Produkcja Rekompensata",
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                )
            )

        # === PROSUMER BALANCE SENSOR ===
        # (only for prosumers — meters with export capability)
        if meter.get("obis_minus"):
            sensors.append(
                EnergaProsumerBalanceSensor(
                    coordinator=coordinator,
                    meter_id=meter_id,
                    device_info=device_info,
                    entry=entry,
                    has_zones=has_zones,
                )
            )

        # === PRICE SENSORS (F1: v4.14) ===

        if has_zones:
            price_keys = [
                ("import_1", "Cena Poboru Strefa 1", "mdi:cash-multiple"),
                ("import_2", "Cena Poboru Strefa 2", "mdi:cash-multiple"),
            ]
        else:
            price_keys = [
                ("import", "Cena Poboru", "mdi:cash-multiple"),
            ]

        if meter.get("obis_minus"):
            price_keys.append(("export", "Cena Oddania", "mdi:cash-refund"))
            price_keys.append(
                ("coefficient", "Współczynnik Prosumencki", "mdi:percent")
            )

        for p_key, p_name, p_icon in price_keys:
            sensors.append(
                EnergaPriceSensor(
                    data_key=p_key,
                    name=p_name,
                    icon=p_icon,
                    device_info=device_info,
                    entry=entry,
                    serial=serial,
                    meter_id=meter_id,
                )
            )

        # === INFO SENSORS ===

        info_types = [
            ("meter_name", "Nazwa Licznika", "mdi:tag", None),
            ("address", "Adres", "mdi:map-marker", None),
            ("tariff", "Taryfa", "mdi:cash-multiple", None),
            ("ppe", "PPE", "mdi:identifier", None),
            ("meter_serial", "Numer Licznika", "mdi:counter", None),
            ("contract_date", "Data Aktywacji", "mdi:calendar", None),
        ]

        for key, name, icon, device_class in info_types:
            if meter.get(key):
                sensors.append(
                    EnergaInfoSensor(
                        coordinator=coordinator,
                        meter_id=meter_id,
                        data_key=key,
                        name=f"{name}",
                        icon=icon,
                        device_info=device_info,
                        device_class=device_class,
                    )
                )

    _LOGGER.info("Created %d Energa sensors", len(sensors))
    _LOGGER.debug(
        "Energa: Sensor list: %s",
        [
            s.entity_id if hasattr(s, "entity_id") else s._attr_unique_id
            for s in sensors
        ],
    )
    async_add_entities(sensors, update_before_add=True)

    # Fetch hourly statistics in the background so HA startup finishes quickly (#43)
    if meters_to_process:

        async def _async_initial_hourly_refresh() -> None:
            """Backfill hourly statistics after startup without blocking HA."""
            try:
                await coordinator.async_request_refresh()
                _LOGGER.debug("Energa: Initial background hourly stats refresh done")
            except Exception as err:
                _LOGGER.warning(
                    "Energa: Background hourly stats refresh failed, will retry: %s",
                    err,
                )

        entry.async_create_background_task(
            hass,
            _async_initial_hourly_refresh(),
            name=f"{DOMAIN}_{entry.entry_id}_initial_hourly_stats",
        )

    # === CLEANUP STALE DEVICES ===
    # Remove devices for meters no longer returned by the API
    # (e.g., after user switches Energa account)
    active_serials = {
        str(m.get("meter_serial", m["meter_point_id"]))
        for m in meters_to_process
    }

    dev_reg = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        for identifier in device.identifiers:
            if identifier[0] == DOMAIN and identifier[1] not in active_serials:
                _LOGGER.info(
                    "Removing stale device %s (%s) — meter no longer in API",
                    device.name,
                    identifier[1],
                )
                dev_reg.async_remove_device(device.id)
                break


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
        self._last_stats_checked: set[str] = set()  # entity_ids queried in current cycle
        self._meter_totals: dict = {}  # {meter_id: {"import_1": x, "import_2": y, ...}}
        self._fetch_hourly_stats: bool = True

    async def _async_update_data(self):
        """Fetch data from API using smart fetch pattern."""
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

                # Pre-fetch last statistics for this meter (async-safe)
                await self._fetch_last_stats_for_meter(meter_id, has_zones)

                # Query last_stat_date for this meter (smart fetch)
                start_date = await self._get_smart_start_date(meter_id, has_zones)

                try:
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

    async def _get_smart_start_date(self, meter_id: str, has_zones: bool = False):
        """Get start_date based on last imported statistic."""
        from datetime import datetime as dt_datetime

        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import get_last_statistics
        from homeassistant.helpers import entity_registry as er
        from homeassistant.util import dt as dt_util

        tz = TIMEZONE
        now = dt_datetime.now(tz)
        default_start = now - timedelta(days=30)

        # Find entity_id for this meter's import sensor
        registry = er.async_get(self.hass)
        entity_id = None

        # For G12w, check zone 1 sensor; for single zone, check import sensor
        target_unique_id = (
            f"energa_{meter_id}_import_1_stats"
            if has_zones
            else f"energa_{meter_id}_import_stats"
        )

        for entity in registry.entities.values():
            if (
                entity.unique_id == target_unique_id
                and entity.platform == DOMAIN
            ):
                entity_id = entity.entity_id
                break

        if not entity_id:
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

        # Reuse pre-fetched statistics to avoid a redundant DB/executor query
        if entity_id in self._last_stats_checked:
            computed = _compute_start(self._pre_fetched_stats.get(entity_id))
            if computed is not None:
                last_dt, start_date = computed
                _LOGGER.debug(
                    "Smart fetch for %s (pre-fetched): last_stat=%s, start=%s",
                    entity_id,
                    last_dt,
                    start_date,
                )
                return start_date
            return default_start

        # Fallback query when called without prior _fetch_last_stats_for_meter
        try:
            last_stats = await get_instance(self.hass).async_add_executor_job(
                get_last_statistics, self.hass, 1, entity_id, True, {"sum"}
            )

            if entity_id in last_stats and last_stats[entity_id]:
                computed = _compute_start(last_stats[entity_id][0])
                if computed is not None:
                    last_dt, start_date = computed
                    _LOGGER.debug(
                        "Smart fetch for %s: last_stat=%s, start=%s",
                        entity_id,
                        last_dt,
                        start_date,
                    )
                    return start_date

        except Exception as err:
            _LOGGER.warning("Failed to query last stats for %s: %s", entity_id, err)

        return default_start

    def get_hourly_stats(self, meter_id: str, data_key: str) -> list:
        """Get hourly statistics for a meter."""
        meter_stats = self._hourly_stats.get(meter_id, {})
        return meter_stats.get(data_key, [])

    def get_pre_fetched_stats(self) -> dict:
        """Get pre-fetched last statistics for all entities."""
        return self._pre_fetched_stats

    def get_meter_total(self, meter_id: str, data_key: str) -> float:
        """Get meter total reading from API data."""
        totals = self._meter_totals.get(meter_id, {})
        return totals.get(data_key, 0.0)

    async def _fetch_last_stats_for_meter(self, meter_id: str, has_zones: bool = False):
        """Pre-fetch last statistics for meter entities in a single executor job."""
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import get_last_statistics
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(self.hass)

        # Determine which suffixes to check
        if has_zones:
            suffixes = ["import_1", "import_2", "export_1", "export_2"]
        else:
            suffixes = ["import", "export"]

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

        def _query_batch() -> tuple[dict[str, dict | None], set[str]]:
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
            return results, errors

        results, errors = await get_instance(self.hass).async_add_executor_job(
            _query_batch
        )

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


class EnergaLiveSensor(CoordinatorEntity, SensorEntity):
    """Live sensor showing actual meter readings."""

    def __init__(
        self,
        coordinator,
        meter_id: str,
        data_key: str,
        name: str,
        icon: str,
        device_info: DeviceInfo,
        state_class_override: SensorStateClass = None,
    ) -> None:
        """Initialize live sensor."""
        super().__init__(coordinator)

        self._meter_id = meter_id
        self._data_key = data_key

        # Entity attributes
        self._attr_name = name
        self._attr_unique_id = f"energa_{meter_id}_{data_key}_live"
        self._attr_has_entity_name = True

        # Sensor class attributes
        self._attr_device_class = SensorDeviceClass.ENERGY
        self._attr_state_class = (
            state_class_override or SensorStateClass.TOTAL_INCREASING
        )
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

        # Device info
        self._attr_device_info = device_info

        # Icon
        self._attr_icon = icon

    @property
    def native_value(self):
        """Return current meter reading from API."""
        if not self.coordinator.data:
            _LOGGER.debug("LiveSensor %s: No coordinator data", self._attr_name)
            return None

        for meter in self.coordinator.data:
            # Compare as strings to avoid type mismatch
            if str(meter.get("meter_point_id")) == str(self._meter_id):
                value = meter.get(self._data_key)
                _LOGGER.debug(
                    "LiveSensor %s: key=%s, value=%s",
                    self._attr_name,
                    self._data_key,
                    value,
                )
                if value is not None:
                    try:
                        return float(value)
                    except (ValueError, TypeError):
                        return None

        _LOGGER.debug(
            "LiveSensor %s: Meter %s not found in data", self._attr_name, self._meter_id
        )
        return None


class EnergaProsumerBalanceSensor(CoordinatorEntity, SensorEntity):
    """Prosumer balance sensor: (export − baseline_export) × coeff − (import − baseline_import).

    Uses real-time meter totals from the API minus user-configured baselines.
    Baselines represent meter readings at the start of the tracking period
    (e.g. the values from a prosumer bill on Feb 1).

    With baselines set to 0 (default), counts from meter installation (lifetime).
    Positive = surplus available. Negative = consumed more than produced.
    """

    def __init__(
        self,
        coordinator,
        meter_id: str,
        device_info: DeviceInfo,
        entry: ConfigEntry,
        **kwargs,
    ) -> None:
        """Initialize prosumer balance sensor."""
        super().__init__(coordinator)

        self._meter_id = meter_id
        self._entry = entry

        # Entity attributes
        self._attr_name = "Bilans Prosumencki"
        self._attr_unique_id = f"energa_{meter_id}_prosumer_balance"
        self._attr_has_entity_name = True

        # Sensor class attributes — no device_class because balance
        # can be negative (not compatible with SensorDeviceClass.ENERGY
        # which requires state_class 'total' or 'total_increasing')
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

        # Device info
        self._attr_device_info = device_info

        # Icon
        self._attr_icon = "mdi:scale-balance"

    @property
    def native_value(self):
        """Return prosumer balance: (export − baseline) × coeff − (import − baseline)."""
        totals = self.coordinator._meter_totals.get(str(self._meter_id))
        if not totals:
            return None

        current_import = totals.get("import", 0)
        current_export = totals.get("export", 0)

        coefficient = float(
            self._entry.options.get(
                CONF_PROSUMER_COEFFICIENT, DEFAULT_PROSUMER_COEFFICIENT
            )
        )
        baseline_import = float(
            self._entry.options.get(
                CONF_BALANCE_BASELINE_IMPORT, DEFAULT_BALANCE_BASELINE
            )
        )
        baseline_export = float(
            self._entry.options.get(
                CONF_BALANCE_BASELINE_EXPORT, DEFAULT_BALANCE_BASELINE
            )
        )

        net_export = current_export - baseline_export
        net_import = current_import - baseline_import

        balance = (net_export * coefficient) - net_import
        return round(balance, 2)

    @property
    def extra_state_attributes(self):
        """Return extra attributes with breakdown."""
        totals = self.coordinator._meter_totals.get(str(self._meter_id))
        if not totals:
            return {}

        current_import = totals.get("import", 0)
        current_export = totals.get("export", 0)

        coefficient = float(
            self._entry.options.get(
                CONF_PROSUMER_COEFFICIENT, DEFAULT_PROSUMER_COEFFICIENT
            )
        )
        baseline_import = float(
            self._entry.options.get(
                CONF_BALANCE_BASELINE_IMPORT, DEFAULT_BALANCE_BASELINE
            )
        )
        baseline_export = float(
            self._entry.options.get(
                CONF_BALANCE_BASELINE_EXPORT, DEFAULT_BALANCE_BASELINE
            )
        )

        net_export = current_export - baseline_export
        net_import = current_import - baseline_import

        return {
            "meter_import_kwh": round(current_import, 2),
            "meter_export_kwh": round(current_export, 2),
            "baseline_import_kwh": baseline_import,
            "baseline_export_kwh": baseline_export,
            "net_import_kwh": round(net_import, 2),
            "net_export_kwh": round(net_export, 2),
            "coefficient": coefficient,
            "effective_export_kwh": round(net_export * coefficient, 2),
            "calculation_method": "API meter totals minus baselines",
            "formula": "(export − baseline_export) × coefficient − (import − baseline_import)",
            "source": "Energa API: real-time meter readings (lastMeasurements)",
            "note": "Ustaw baseline_import/export w Opcjach integracji na stan licznika z początku okresu rozliczeniowego",
        }

    @property
    def available(self) -> bool:
        """Sensor is available when we have data."""
        return self.coordinator.data is not None and self.native_value is not None

    @override
    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        _LOGGER.debug(
            "ProsumerBalance %s: Coordinator update, value=%s",
            self._attr_name,
            self.native_value,
        )
        self.async_write_ha_state()


class EnergaStatisticsSensor(CoordinatorEntity, SensorEntity):
    """Statistics sensor for Energy Dashboard.

    Imports hourly statistics into HA recorder database.
    Supports zone-specific data (import_1, import_2 for G12w).
    """

    def __init__(
        self,
        coordinator: EnergaCoordinator,
        meter_id: str,
        data_key: str,
        name: str,
        device_info: DeviceInfo,
        entry: ConfigEntry,
        serial: str | None = None,
    ) -> None:
        """Initialize statistics sensor."""
        super().__init__(coordinator)

        self._meter_id = meter_id
        self._data_key = data_key
        self._entry = entry
        self._serial = str(serial) if serial else str(meter_id)

        # Entity attributes
        self._attr_name = name
        self._attr_unique_id = f"energa_{meter_id}_{data_key}_stats"
        self._attr_has_entity_name = True

        # Force entity_id to match statistic_id and cost sensor
        if serial:
            suffix_to_name = {
                "import": "panel_energia_zuzycie",
                "import_1": "panel_energia_strefa_1",
                "import_2": "panel_energia_strefa_2",
                "export": "panel_energia_produkcja",
                "export_1": "panel_energia_produkcja_strefa_1",
                "export_2": "panel_energia_produkcja_strefa_2",
            }
            energy_slug = suffix_to_name.get(data_key, f"panel_{data_key}")
            self.entity_id = f"sensor.energa_{serial}_{energy_slug}"

        # Sensor class attributes — state_class is required for Energy
        # Dashboard to list this entity in its configuration dropdown.
        # native_value intentionally returns None (data flows via
        # async_import_statistics in _handle_coordinator_update).
        self._attr_device_class = SensorDeviceClass.ENERGY
        self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

        # Device info
        self._attr_device_info = device_info

        # Icon based on type
        if "import" in data_key:
            self._attr_icon = "mdi:transmission-tower"
        else:
            self._attr_icon = "mdi:solar-power"

    @property
    def native_value(self):
        """Return None - statistics are imported via async_import_statistics.

        Returning a value here would cause HA Recorder to auto-create
        statistics with state=value and sum=0, causing spikes
        on the Energy Dashboard.
        """
        return None

    @property
    def available(self) -> bool:
        """Statistics sensor is available when coordinator has data."""
        return self.coordinator.data is not None

    def _get_price(self) -> float:
        """Get price for this sensor's zone/type."""
        return get_price_for_key(
            dict(self._entry.options), self._data_key, meter_id=self._serial
        )

    @override
    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle coordinator update - import energy and cost statistics to recorder.

        Uses EnergaDataUpdater for proper incremental statistics:
        - Queries last sum from database
        - Incrementally adds hourly values
        - Deduplicates already-imported points
        """
        from .data_updater import EnergaDataUpdater

        _LOGGER.debug("Updating statistics for %s", self.entity_id)

        # Get hourly data from coordinator
        hourly_stats = self.coordinator.get_hourly_stats(self._meter_id, self._data_key)

        if not hourly_stats:
            _LOGGER.debug("No hourly stats available for %s", self.entity_id)
            super()._handle_coordinator_update()
            return

        # Convert coordinator format to DataUpdater format
        hourly_data = []
        for point in hourly_stats:
            try:
                hourly_data.append(
                    {
                        "dt": point["start"],
                        "value": point.get("state", 0),
                        "is_estimated": point.get("is_estimated", False),
                    }
                )
            except (KeyError, TypeError) as err:
                _LOGGER.warning("Invalid hourly point: %s", err)
                continue

        if not hourly_data:
            super()._handle_coordinator_update()
            return

        updater = EnergaDataUpdater(
            self.hass,
            self._entry,
            pre_fetched_stats=self.coordinator.get_pre_fetched_stats(),
        )

        energy_stats, cost_stats = updater.gather_stats_for_sensor(
            meter_id=self._serial,
            data_key=self._data_key,
            hourly_data=hourly_data,
            entity_id=self.entity_id,
        )

        if not energy_stats:
            _LOGGER.debug("DataUpdater returned no stats for %s", self.entity_id)
            super()._handle_coordinator_update()
            return

        # === IMPORT ENERGY STATISTICS ===
        energy_metadata = StatisticMetaData(
            source="recorder",
            statistic_id=self.entity_id,
            name=self._attr_name,
            unit_of_measurement=self._attr_native_unit_of_measurement,
            has_mean=False,
            has_sum=True,
            mean_type=StatisticMeanType.NONE,
            unit_class="energy",
        )

        _LOGGER.info(
            "Importing %d energy statistics for %s",
            len(energy_stats),
            self.entity_id,
        )
        async_import_statistics(self.hass, energy_metadata, energy_stats)

        # === IMPORT COST STATISTICS ===
        if cost_stats:
            cost_entity_id = f"{self.entity_id}_cost"
            if self._data_key == "import_1":
                cost_name = "Panel Energia Strefa 1 Koszt"
            elif self._data_key == "import_2":
                cost_name = "Panel Energia Strefa 2 Koszt"
            elif self._data_key == "import":
                cost_name = f"{self._attr_name} Koszt"
            else:
                cost_name = f"{self._attr_name} Rekompensata"

            cost_metadata = StatisticMetaData(
                source="recorder",
                statistic_id=cost_entity_id,
                name=cost_name,
                unit_of_measurement="PLN",
                has_mean=False,
                has_sum=True,
                mean_type=StatisticMeanType.NONE,
                unit_class=None,
            )

            price = self._get_price()

            _LOGGER.info(
                "Importing %d cost statistics for %s (price: %.4f PLN/kWh)",
                len(cost_stats),
                cost_entity_id,
                price,
            )
            async_import_statistics(self.hass, cost_metadata, cost_stats)

        super()._handle_coordinator_update()


class EnergaInfoSensor(CoordinatorEntity, SensorEntity):
    """Info sensor showing static meter details (Address, Tariff, etc)."""

    def __init__(
        self,
        coordinator,
        meter_id: str,
        data_key: str,
        name: str,
        icon: str,
        device_info: DeviceInfo,
        device_class: str = None,
    ) -> None:
        """Initialize info sensor."""
        super().__init__(coordinator)

        self._meter_id = meter_id
        self._data_key = data_key

        # Entity attributes
        self._attr_name = name
        self._attr_unique_id = f"energa_{meter_id}_{data_key}_info"
        self._attr_has_entity_name = True
        self._attr_device_class = device_class
        self._attr_icon = icon
        self._attr_device_info = device_info

    @property
    def native_value(self):
        """Return the value from coordinator data."""
        if not self.coordinator.data:
            return None

        for meter in self.coordinator.data:
            if str(meter.get("meter_point_id")) == str(self._meter_id):
                return meter.get(self._data_key)
        return None


class EnergaCostStatisticsSensor(CoordinatorEntity, SensorEntity):
    """Pure placeholder entity for cost statistics.

    Required so that HA's state machine recognizes the statistic_id
    used by async_import_statistics in EnergaStatisticsSensor.
    This sensor does NOT import statistics itself — all cost import
    logic lives in EnergaStatisticsSensor._handle_coordinator_update.
    """

    def __init__(
        self,
        coordinator: EnergaCoordinator,
        meter_id: str,
        data_key: str,
        name: str,
        device_info: DeviceInfo,
        entry: ConfigEntry,
        serial: str = "",
    ) -> None:
        """Initialize cost statistics placeholder sensor."""
        super().__init__(coordinator)

        self._meter_id = meter_id
        self._data_key = data_key
        self._entry = entry

        # Entity attributes
        self._attr_name = name
        self._attr_unique_id = f"energa_{serial}_{data_key}_cost_stats"
        self._attr_has_entity_name = True

        # Force entity_id to match statistic_id used by EnergaStatisticsSensor
        suffix_to_name = {
            "import": "panel_energia_zuzycie",
            "import_1": "panel_energia_strefa_1",
            "import_2": "panel_energia_strefa_2",
            "export": "panel_energia_produkcja",
            "export_1": "panel_energia_produkcja_strefa_1",
            "export_2": "panel_energia_produkcja_strefa_2",
        }
        energy_slug = suffix_to_name.get(data_key, f"panel_{data_key}")
        self.entity_id = f"sensor.energa_{serial}_{energy_slug}_cost"

        self._attr_state_class = SensorStateClass.TOTAL
        self._attr_native_unit_of_measurement = "PLN"

        # Device info
        self._attr_device_info = device_info

        # Icon
        self._attr_icon = (
            "mdi:currency-usd" if "import" in data_key else "mdi:piggy-bank"
        )

    @property
    def native_value(self):
        """Return None — cost data flows via async_import_statistics."""
        return None

    @property
    def available(self) -> bool:
        """Cost placeholder is available when coordinator has data."""
        return self.coordinator.data is not None


class EnergaPriceSensor(SensorEntity):
    """Diagnostic sensor exposing configured energy price as HA entity.

    Enables Energy Dashboard "Use entity with current price" mode.
    Not tied to coordinator — value comes from config options.
    """

    def __init__(
        self,
        data_key: str,
        name: str,
        icon: str,
        device_info: DeviceInfo,
        entry: ConfigEntry,
        serial: str,
        meter_id: str,
    ) -> None:
        """Initialize price sensor."""
        self._data_key = data_key
        self._entry = entry
        self._serial = serial
        self._meter_id = meter_id

        self._attr_name = name
        self._attr_unique_id = f"energa_{serial}_{data_key}_price"
        self._attr_has_entity_name = True
        self._attr_icon = icon
        self._attr_device_info = device_info
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

        if data_key == "coefficient":
            self._attr_native_unit_of_measurement = None
            self._attr_state_class = None
        else:
            self._attr_native_unit_of_measurement = "PLN/kWh"
            self._attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self):
        """Return price from config options."""
        opts = dict(self._entry.options)

        if self._data_key == "coefficient":
            return float(
                opts.get(CONF_PROSUMER_COEFFICIENT, DEFAULT_PROSUMER_COEFFICIENT)
            )

        return get_price_for_key(
            opts,
            self._data_key,
            meter_id=str(self._serial) if self._serial else str(self._meter_id),
        )
