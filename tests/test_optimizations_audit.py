"""Tests covering the safe optimization and correctness audit fixes.

1. Per-meter price lookup uses meter serial (not meter_point_id) in sensor.py.
2. EnergaCoordinator batches get_last_statistics in one executor job and
   reuses pre-fetched stats in _get_smart_start_date.
3. EnergaAPI.async_get_data fetches mainChart once per OBIS for G12w meters.
4. _import_meter_history uses a single loop covering requested + extension days
   and enforces MAX_HISTORY_DAYS (365) and future-date guards.
5. fetch_history service schema validates days in 1..MAX_HISTORY_DAYS.
"""

import asyncio
import importlib
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol

from custom_components.energa_mobile import _import_meter_history, async_setup_entry
from custom_components.energa_mobile.api import EnergaAPI
from custom_components.energa_mobile.const import (
    CONF_IMPORT_PRICE_1,
    DOMAIN,
    MAX_HISTORY_DAYS,
    TIMEZONE,
)

G12W_METER = {
    "meter_point_id": "360074",
    "meter_serial": "00069839",
    "ppe": "590243891023106980",
    "tariff": "G12W",
    "zone_count": 2,
    "total_plus": 45449.543,
    "total_plus_1": 19279.234,
    "total_plus_2": 26170.309,
    "total_minus": 29526.870,
    "total_minus_1": 15579.564,
    "total_minus_2": 13947.306,
    "obis_plus": "1-0:1.8.0*255",
    "obis_minus": "1-0:2.8.0*255",
}


class _FakeDataUpdateCoordinator:
    def __init__(self, hass, logger, name=None, update_interval=None):
        self.hass = hass
        self.logger = logger
        self.name = name
        self.update_interval = update_interval
        self.data = None


@pytest.fixture
def sensor_mod():
    """Load sensor module with lightweight HA stubs matching real module wiring."""
    core_mod = sys.modules["homeassistant.core"]
    old_callback = getattr(core_mod, "callback", None)
    core_mod.callback = lambda fn: fn

    upd_mod = sys.modules["homeassistant.helpers.update_coordinator"]
    old_cls = getattr(upd_mod, "DataUpdateCoordinator", None)
    upd_mod.DataUpdateCoordinator = _FakeDataUpdateCoordinator

    # Ensure attribute access on parent mock packages resolves to sys.modules entries
    helpers_mod = sys.modules["homeassistant.helpers"]
    old_er = getattr(helpers_mod, "entity_registry", None)
    helpers_mod.entity_registry = sys.modules["homeassistant.helpers.entity_registry"]

    components_mod = sys.modules["homeassistant.components"]
    old_rec = getattr(components_mod, "recorder", None)
    components_mod.recorder = sys.modules["homeassistant.components.recorder"]
    components_mod.recorder.statistics = sys.modules[
        "homeassistant.components.recorder.statistics"
    ]

    import custom_components.energa_mobile.coordinator as coord_mod
    import custom_components.energa_mobile.sensor as mod

    importlib.reload(coord_mod)
    mod = importlib.reload(mod)
    try:
        yield mod
    finally:
        core_mod.callback = old_callback
        upd_mod.DataUpdateCoordinator = old_cls
        helpers_mod.entity_registry = old_er
        components_mod.recorder = old_rec
        importlib.reload(coord_mod)
        importlib.reload(mod)


class TestPerMeterPriceLookupUsesSerial:
    """Per-meter keys saved as meter_{serial}_{key} must match sensor lookups."""

    def test_statistics_sensor_uses_serial_for_price_and_data_updater(self, sensor_mod):
        entry = MagicMock()
        entry.options = {
            CONF_IMPORT_PRICE_1: 1.00,
            "meter_00069839_import_price_1": 2.34,
        }
        coord = MagicMock()
        coord.get_hourly_stats.return_value = [
            {"start": datetime(2026, 12, 29, 10, 0, tzinfo=TIMEZONE), "state": 1.5}
        ]
        coord.get_pre_fetched_stats.return_value = {}

        sensor = sensor_mod.EnergaStatisticsSensor(
            coordinator=coord,
            meter_id="360074",
            data_key="import_1",
            name="Panel Energia Strefa 1",
            device_info={},
            entry=entry,
            serial="00069839",
        )
        sensor.hass = MagicMock()
        sensor.async_write_ha_state = MagicMock()

        assert sensor._get_price() == pytest.approx(2.34)

        with (
            patch.object(sensor_mod, "async_import_statistics") as mock_import,
            patch.object(
                sensor_mod.CoordinatorEntity,
                "_handle_coordinator_update",
                create=True,
            ),
        ):
            sensor._handle_coordinator_update()

        assert mock_import.call_count == 2
        cost_stats = mock_import.call_args_list[1].args[2]
        assert cost_stats[0]["state"] == pytest.approx(1.5 * 2.34)
        assert cost_stats[0]["sum"] == pytest.approx(1.5 * 2.34)

    def test_price_sensor_uses_serial_instead_of_meter_point_id(self, sensor_mod):
        entry = MagicMock()
        entry.options = {
            CONF_IMPORT_PRICE_1: 1.00,
            "meter_00069839_import_price_1": 3.21,
        }
        sensor = sensor_mod.EnergaPriceSensor(
            data_key="import_1",
            name="Cena Poboru Strefa 1",
            icon="mdi:cash-multiple",
            device_info={},
            entry=entry,
            serial="00069839",
            meter_id="360074",
        )
        assert sensor.native_value == pytest.approx(3.21)


class TestBatchedLastStatistics:
    """Coordinator batches get_last_statistics and avoids duplicate smart-start queries."""

    def _build_registry(self, meter_id: str, suffixes: list[str]):
        entities = {
            f"sensor.energa_{suffix}": SimpleNamespace(
                unique_id=f"energa_{meter_id}_{suffix}_stats",
                entity_id=f"sensor.energa_{suffix}",
                platform=DOMAIN,
            )
            for suffix in suffixes
        }
        return SimpleNamespace(entities=entities)

    def test_fetches_all_zones_in_single_executor_job_and_reuses_for_start_date(
        self, sensor_mod
    ):
        hass = MagicMock()
        coord = sensor_mod.EnergaCoordinator(hass, MagicMock(), MagicMock())
        registry = self._build_registry(
            "360074", ["import_1", "import_2", "export_1", "export_2"]
        )
        last_dt = datetime(2026, 12, 29, 12, 0, tzinfo=TIMEZONE)
        last_ts = last_dt.timestamp()

        rec_instance = MagicMock()
        exec_calls = []

        async def _fake_exec(fn, *args, **kwargs):
            exec_calls.append(fn)
            return fn(*args, **kwargs)

        rec_instance.async_add_executor_job = _fake_exec

        def _fake_get_last(hass_arg, count, eid, convert, types):
            return {eid: [{"sum": 12.5, "start": last_ts}]}

        with (
            patch("homeassistant.helpers.entity_registry.async_get", return_value=registry),
            patch("homeassistant.components.recorder.get_instance", return_value=rec_instance),
            patch(
                "homeassistant.components.recorder.statistics.get_last_statistics",
                side_effect=_fake_get_last,
            ) as mock_get_last,
        ):
            asyncio.run(coord._fetch_last_stats_for_meter("360074", has_zones=True))
            start_date = asyncio.run(
                coord._get_smart_start_date("360074", has_zones=True)
            )

        assert len(exec_calls) == 1
        assert mock_get_last.call_count == 4
        assert start_date == last_dt + timedelta(hours=1)
        assert len(coord._pre_fetched_stats) == 4

    def test_empty_result_clears_stale_cache_without_second_query(self, sensor_mod):
        hass = MagicMock()
        coord = sensor_mod.EnergaCoordinator(hass, MagicMock(), MagicMock())
        coord._pre_fetched_stats["sensor.energa_import_1"] = {"sum": 99.0, "start": 1.0}
        registry = self._build_registry("360074", ["import_1"])

        rec_instance = MagicMock()
        exec_calls = []

        async def _fake_exec(fn, *args, **kwargs):
            exec_calls.append(fn)
            return fn(*args, **kwargs)

        rec_instance.async_add_executor_job = _fake_exec

        with (
            patch("homeassistant.helpers.entity_registry.async_get", return_value=registry),
            patch("homeassistant.components.recorder.get_instance", return_value=rec_instance),
            patch(
                "homeassistant.components.recorder.statistics.get_last_statistics",
                return_value={},
            ) as mock_get_last,
        ):
            asyncio.run(coord._fetch_last_stats_for_meter("360074", has_zones=True))
            start_date = asyncio.run(
                coord._get_smart_start_date("360074", has_zones=True)
            )

        assert len(exec_calls) == 1
        assert mock_get_last.call_count == 1
        assert "sensor.energa_import_1" not in coord._pre_fetched_stats
        # Falls back to ~30 days ago
        assert (datetime.now(TIMEZONE) - start_date).days in (29, 30)

    def test_transient_error_preserves_previous_cache(self, sensor_mod):
        hass = MagicMock()
        coord = sensor_mod.EnergaCoordinator(hass, MagicMock(), MagicMock())
        cached = {"sum": 42.0, "start": 1700000000.0}
        coord._pre_fetched_stats["sensor.energa_import_1"] = cached
        registry = self._build_registry("360074", ["import_1"])

        rec_instance = MagicMock()

        async def _fake_exec(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        rec_instance.async_add_executor_job = _fake_exec

        with (
            patch("homeassistant.helpers.entity_registry.async_get", return_value=registry),
            patch("homeassistant.components.recorder.get_instance", return_value=rec_instance),
            patch(
                "homeassistant.components.recorder.statistics.get_last_statistics",
                side_effect=RuntimeError("db locked"),
            ),
        ):
            asyncio.run(coord._fetch_last_stats_for_meter("360074", has_zones=True))

        assert coord._pre_fetched_stats["sensor.energa_import_1"] == cached
        assert "sensor.energa_import_1" not in coord._last_stats_checked


class TestAsyncGetDataDeduplication:
    """async_get_data must fetch each OBIS mainChart only once per meter."""

    def test_g12w_daily_data_fetches_once_per_obis(self):
        api = EnergaAPI("u", "p", "tok", MagicMock())
        api._meters_data = [dict(G12W_METER)]

        import_chart = {
            "response": {
                "mainChart": [
                    {"tm": 1798326000000, "zones": [None, 1.25, None]},
                    {"tm": 1798329600000, "zones": [0.75, None, None]},
                ]
            }
        }
        export_chart = {
            "response": {
                "mainChart": [
                    {"tm": 1798329600000, "zones": [2.50, None, None]},
                ]
            }
        }
        api._api_get = AsyncMock(side_effect=[import_chart, export_chart])

        meters = asyncio.run(api.async_get_data(force_refresh=False))

        assert api._api_get.await_count == 2
        m = meters[0]
        assert m["daily_pobor"] == pytest.approx(2.00)
        assert m["daily_pobor_1"] == pytest.approx(0.75)
        assert m["daily_pobor_2"] == pytest.approx(1.25)
        assert m["daily_produkcja"] == pytest.approx(2.50)


class TestHistoryImportLoopAndValidation:
    """Unified history loop, range caps, future guard, and service schema."""

    def test_extends_to_today_in_single_pass_without_duplicates(self):
        today = datetime.now(TIMEZONE).date()
        start = datetime(today.year, today.month, today.day, tzinfo=TIMEZONE) - timedelta(days=2)
        seen_dates = []

        api = MagicMock()

        async def _fake_hist(mp_id, target_day, include_timestamps=True):
            seen_dates.append(target_day.date())
            ts = int(target_day.timestamp() * 1000)
            return {"import": [(1.0, ts)], "export": []}

        api.async_get_history_hourly = AsyncMock(side_effect=_fake_hist)
        entry = MagicMock()
        entry.options = {"import_price": 1.0}
        meter = {"meter_point_id": "360074", "meter_serial": "00069839", "zone_count": 1}
        mock_instance = MagicMock()
        mock_instance.async_add_executor_job = AsyncMock(return_value={})

        with (
            patch("asyncio.sleep", new_callable=AsyncMock),
            patch("homeassistant.components.recorder.get_instance", return_value=mock_instance),
            patch("custom_components.energa_mobile.async_import_statistics"),
            patch("homeassistant.components.persistent_notification.async_create"),
        ):
            asyncio.run(_import_meter_history(MagicMock(), api, meter, start, 1, entry))

        assert seen_dates == [today - timedelta(days=2), today - timedelta(days=1), today]

    def test_caps_total_span_at_max_history_days(self):
        today = datetime.now(TIMEZONE).date()
        start = datetime(today.year, today.month, today.day, tzinfo=TIMEZONE) - timedelta(days=500)
        seen_dates = []

        api = MagicMock()

        async def _fake_hist(mp_id, target_day, include_timestamps=True):
            seen_dates.append(target_day.date())
            return {"import": [], "export": []}

        api.async_get_history_hourly = AsyncMock(side_effect=_fake_hist)
        entry = MagicMock()
        entry.options = {}
        meter = {"meter_point_id": "360074", "meter_serial": "00069839", "zone_count": 1}

        with (
            patch("asyncio.sleep", new_callable=AsyncMock),
            patch("homeassistant.components.persistent_notification.async_create"),
        ):
            asyncio.run(_import_meter_history(MagicMock(), api, meter, start, 500, entry))

        assert len(seen_dates) == MAX_HISTORY_DAYS
        assert seen_dates[0] == today - timedelta(days=MAX_HISTORY_DAYS - 1)
        assert seen_dates[-1] == today

    def test_future_start_date_imports_nothing(self):
        today = datetime.now(TIMEZONE).date()
        start = datetime(today.year, today.month, today.day, tzinfo=TIMEZONE) + timedelta(days=2)
        api = MagicMock()
        api.async_get_history_hourly = AsyncMock()
        entry = MagicMock()
        entry.options = {}
        meter = {"meter_point_id": "360074", "meter_serial": "00069839", "zone_count": 1}

        with (
            patch("asyncio.sleep", new_callable=AsyncMock),
            patch("homeassistant.components.persistent_notification.async_create"),
        ):
            asyncio.run(_import_meter_history(MagicMock(), api, meter, start, 5, entry))

        api.async_get_history_hourly.assert_not_called()

    def test_fetch_history_service_schema_enforces_days_range(self):
        hass = MagicMock()
        hass.data = {}
        hass.config_entries.async_forward_entry_setups = AsyncMock(return_value=True)
        entry = MagicMock()
        entry.entry_id = "entry-1"
        entry.data = {"username": "u", "password": "p", "device_token": "tok"}
        entry.options = {}

        registered = {}

        def _capture_register(domain, service, handler, schema=None):
            registered[(domain, service)] = schema

        hass.services.async_register.side_effect = _capture_register

        fake_api = MagicMock()
        fake_api.async_login = AsyncMock(return_value=True)
        fake_session = MagicMock()
        fake_session.close = AsyncMock()

        with (
            patch("custom_components.energa_mobile.aiohttp.ClientSession", return_value=fake_session),
            patch("custom_components.energa_mobile.EnergaAPI", return_value=fake_api),
        ):
            assert asyncio.run(async_setup_entry(hass, entry)) is True

        schema = registered[(DOMAIN, "fetch_history")]
        assert schema({"start_date": "2026-12-01", "days": 30})["days"] == 30
        assert schema({"start_date": "2026-12-01", "days": "15"})["days"] == 15
        with pytest.raises(vol.Invalid):
            schema({"start_date": "2026-12-01", "days": 0})
        with pytest.raises(vol.Invalid):
            schema({"start_date": "2026-12-01", "days": MAX_HISTORY_DAYS + 1})
