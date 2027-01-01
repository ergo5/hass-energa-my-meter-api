"""Tests for issue #43: non-blocking HA startup.

Verifies that:
- EnergaCoordinator._async_update_data skips hourly statistics when
  _fetch_hourly_stats is False (initial startup refresh).
- EnergaCoordinator._async_update_data fetches hourly statistics when
  _fetch_hourly_stats is True (background refresh & regular cycles).
- sensor.async_setup_entry does not call async_get_hourly_statistics
  synchronously and schedules a background task via
  entry.async_create_background_task.
- Running the scheduled background coroutine refreshes hourly stats.
"""

import asyncio
import importlib
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.energa_mobile.const import DOMAIN

SAMPLE_G12W_METER = {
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
    "daily_pobor": 12.3,
    "daily_produkcja": 5.4,
}


class _FakeDataUpdateCoordinator:
    def __init__(self, hass, logger, name=None, update_interval=None):
        self.hass = hass
        self.logger = logger
        self.name = name
        self.update_interval = update_interval
        self.data = None

    async def async_config_entry_first_refresh(self):
        self.data = await self._async_update_data()

    async def async_refresh(self):
        self.data = await self._async_update_data()

    async def async_request_refresh(self):
        self.data = await self._async_update_data()


@pytest.fixture
def sensor_mod():
    """Load sensor module with a real lightweight DataUpdateCoordinator."""
    upd_mod = sys.modules["homeassistant.helpers.update_coordinator"]
    old_cls = getattr(upd_mod, "DataUpdateCoordinator", None)
    upd_mod.DataUpdateCoordinator = _FakeDataUpdateCoordinator

    import custom_components.energa_mobile.coordinator as coord_mod
    import custom_components.energa_mobile.sensor as mod

    importlib.reload(coord_mod)
    mod = importlib.reload(mod)
    try:
        yield mod
    finally:
        upd_mod.DataUpdateCoordinator = old_cls
        importlib.reload(coord_mod)
        importlib.reload(mod)


class TestNonBlockingStartup:
    """Issue #43 regression tests."""

    def test_coordinator_skips_hourly_stats_when_flag_false(self, sensor_mod):
        """When _fetch_hourly_stats=False, only meter totals are fetched."""
        hass = MagicMock()
        api = MagicMock()
        api.async_get_data = AsyncMock(return_value=[SAMPLE_G12W_METER])
        api.async_get_hourly_statistics = AsyncMock(return_value={"import": [], "export": []})
        entry = MagicMock()

        coord = sensor_mod.EnergaCoordinator(hass, api, entry)
        coord._fetch_last_stats_for_meter = AsyncMock()
        coord._get_smart_start_date = AsyncMock()
        coord._fetch_hourly_stats = False

        result = asyncio.run(coord._async_update_data())

        assert result == [SAMPLE_G12W_METER]
        api.async_get_data.assert_awaited_once_with(force_refresh=True)
        api.async_get_hourly_statistics.assert_not_called()
        coord._fetch_last_stats_for_meter.assert_not_called()
        coord._get_smart_start_date.assert_not_called()
        assert coord._meter_totals["360074"]["import"] == pytest.approx(45449.543)
        assert coord._meter_totals["360074"]["import_1"] == pytest.approx(19279.234)
        assert coord._meter_totals["360074"]["import_2"] == pytest.approx(26170.309)

    def test_coordinator_fetches_hourly_stats_when_flag_true(self, sensor_mod):
        """Default (_fetch_hourly_stats=True) fetches hourly statistics normally."""
        hass = MagicMock()
        api = MagicMock()
        api.async_get_data = AsyncMock(return_value=[SAMPLE_G12W_METER])
        fake_stats = {"import_1": [{"start": "t", "state": 1.0}], "import_2": []}
        api.async_get_hourly_statistics = AsyncMock(return_value=fake_stats)
        entry = MagicMock()

        coord = sensor_mod.EnergaCoordinator(hass, api, entry)
        coord._fetch_last_stats_for_meter = AsyncMock()
        coord._get_smart_start_date = AsyncMock(return_value="2026-12-01")

        result = asyncio.run(coord._async_update_data())

        assert result == [SAMPLE_G12W_METER]
        api.async_get_hourly_statistics.assert_awaited_once_with(
            "360074", start_date="2026-12-01", include_metadata=True
        )
        assert coord._hourly_stats["360074"] == fake_stats

    def test_setup_entry_defers_hourly_stats_to_background_task(self, sensor_mod):
        """async_setup_entry completes without fetching hourly stats and schedules backfill."""
        api = MagicMock()
        api.async_get_data = AsyncMock(return_value=[SAMPLE_G12W_METER])
        api.async_get_hourly_statistics = AsyncMock(
            return_value={"import_1": [], "import_2": []}
        )

        created_coros = []

        entry = MagicMock()
        entry.entry_id = "entry-1"
        entry.options = {}

        def _capture_bg_task(hass_arg, coro, name=None):
            created_coros.append((coro, name))
            return MagicMock()

        entry.async_create_background_task.side_effect = _capture_bg_task

        hass = MagicMock()
        hass.data = {DOMAIN: {"entry-1": {"api": api}}}

        added_entities = []

        def _add_entities(entities, update_before_add=False):
            added_entities.extend(entities)

        dev_reg = MagicMock()
        with (
            patch.object(sensor_mod.dr, "async_get", return_value=dev_reg),
            patch.object(
                sensor_mod.dr, "async_entries_for_config_entry", return_value=[]
            ),
            patch.object(
                sensor_mod.EnergaCoordinator,
                "_fetch_last_stats_for_meter",
                new_callable=AsyncMock,
            ),
            patch.object(
                sensor_mod.EnergaCoordinator,
                "_get_smart_start_date",
                new_callable=AsyncMock,
                return_value="2026-12-01",
            ),
        ):
            asyncio.run(sensor_mod.async_setup_entry(hass, entry, _add_entities))

            # Startup MUST NOT call hourly stats
            api.async_get_hourly_statistics.assert_not_called()
            # Reused coordinator.data instead of redundant api.async_get_data(force_refresh=False)
            assert api.async_get_data.await_count == 1
            # Sensors were created immediately
            assert len(added_entities) > 0
            # Background task was scheduled for hourly stats backfill
            assert len(created_coros) == 1
            coro, task_name = created_coros[0]
            assert task_name == f"{DOMAIN}_entry-1_initial_hourly_stats"

            # Now run the scheduled background coroutine and verify hourly stats ARE fetched
            asyncio.run(coro)
            api.async_get_hourly_statistics.assert_awaited_once_with(
                "360074", start_date="2026-12-01", include_metadata=True
            )

    def test_g12w_history_hourly_fetches_once_per_obis(self):
        """Issue #44: G12w fetches mainChart once per OBIS (2 calls, not 6)."""
        from datetime import datetime
        from unittest.mock import AsyncMock

        from custom_components.energa_mobile.api import EnergaAPI

        api = EnergaAPI("u", "p", "tok", MagicMock())
        api._meters_data = [dict(SAMPLE_G12W_METER)]
        sample_chart = {
            "response": {
                "mainChart": [
                    {"tm": 1798326000000, "zones": [None, 0.981, None]},
                    {"tm": 1798329600000, "zones": [0.25, None, None]},
                ]
            }
        }
        api._api_get = AsyncMock(return_value=sample_chart)

        res = asyncio.run(
            api.async_get_history_hourly(
                "360074", datetime(2026, 12, 27), include_timestamps=True
            )
        )

        # Exactly 2 HTTP calls (1 import OBIS + 1 export OBIS), not 6
        assert api._api_get.await_count == 2
        assert res["import"] == [(0.981, 1798326000000), (0.25, 1798329600000)]
        assert res["import_1"] == [(0.0, 1798326000000), (0.25, 1798329600000)]
        assert res["import_2"] == [(0.981, 1798326000000), (0.0, 1798329600000)]
        assert res["export_1"] == [(0.0, 1798326000000), (0.25, 1798329600000)]
        assert res["export_2"] == [(0.981, 1798326000000), (0.0, 1798329600000)]
