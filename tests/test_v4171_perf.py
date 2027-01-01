"""Regression tests for v4.17.1 performance fixes (#46).

1. sensor.async_setup_entry passes update_before_add=False so CoordinatorEntity
   does not trigger a synchronous refresh inside setup.
2. EnergaAPI reuses today's non-empty raw mainChart within the same refresh
   cycle (5 -> 3 requests on G12w), clears cache on force_refresh=True,
   pops cached entries on consumption, and does not cache empty error responses.
"""

import asyncio
import importlib
import sys
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.energa_mobile.api import EnergaAPI
from custom_components.energa_mobile.const import DOMAIN, TIMEZONE

G12W_METER = {
    "meter_point_id": "360074",
    "meter_serial": "00069839",
    "ppe": "590243891023106980",
    "tariff": "G12W",
    "zone_count": 2,
    "total_plus": 100.0,
    "total_plus_1": 40.0,
    "total_plus_2": 60.0,
    "total_minus": 50.0,
    "total_minus_1": 20.0,
    "total_minus_2": 30.0,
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

    async def async_config_entry_first_refresh(self):
        self.data = await self._async_update_data()

    async def async_request_refresh(self):
        self.data = await self._async_update_data()


def test_setup_entry_uses_update_before_add_false():
    """Avoid extra synchronous CoordinatorEntity refresh inside setup (#43/#46)."""
    upd_mod = sys.modules["homeassistant.helpers.update_coordinator"]
    old_cls = getattr(upd_mod, "DataUpdateCoordinator", None)
    upd_mod.DataUpdateCoordinator = _FakeDataUpdateCoordinator

    import custom_components.energa_mobile.coordinator as coord_mod
    import custom_components.energa_mobile.sensor as sensor_mod

    importlib.reload(coord_mod)
    sensor_mod = importlib.reload(sensor_mod)
    try:
        api = MagicMock()
        api.async_get_data = AsyncMock(return_value=[dict(G12W_METER)])
        entry = MagicMock()
        entry.entry_id = "e1"
        entry.options = {}
        entry.async_create_background_task.return_value = MagicMock()

        hass = MagicMock()
        hass.data = {DOMAIN: {"e1": {"api": api}}}

        captured_flags = []

        def _add_entities(entities, update_before_add=False):
            captured_flags.append(update_before_add)

        with (
            patch.object(sensor_mod.dr, "async_get", return_value=MagicMock()),
            patch.object(
                sensor_mod.dr, "async_entries_for_config_entry", return_value=[]
            ),
        ):
            asyncio.run(sensor_mod.async_setup_entry(hass, entry, _add_entities))

        assert captured_flags == [False]
    finally:
        upd_mod.DataUpdateCoordinator = old_cls
        importlib.reload(coord_mod)
        importlib.reload(sensor_mod)


def test_hourly_stats_reuses_today_chart_from_async_get_data():
    """Within one refresh cycle, today's mainChart is fetched only once per OBIS."""
    api = EnergaAPI("u", "p", "tok", MagicMock())
    api._meters_data = [dict(G12W_METER)]

    now = datetime.now(TIMEZONE)
    midnight_ms = int(
        datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=TIMEZONE).timestamp()
        * 1000
    )
    import_chart = {
        "response": {"mainChart": [{"tm": midnight_ms, "zones": [0.5, None, None]}]}
    }
    export_chart = {
        "response": {"mainChart": [{"tm": midnight_ms, "zones": [0.2, None, None]}]}
    }
    api._api_get = AsyncMock(side_effect=[import_chart, export_chart])

    asyncio.run(api.async_get_data(force_refresh=False))
    assert api._api_get.await_count == 2
    assert len(api._chart_cache) == 2

    start = datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=TIMEZONE)
    stats = asyncio.run(api.async_get_hourly_statistics("360074", start_date=start))

    # Zero additional HTTP requests for today — reused cached raw charts
    assert api._api_get.await_count == 2
    assert api._chart_cache == {}  # popped after single-cycle consumption
    assert len(stats["import"]) == 1
    assert len(stats["import_1"]) == 1
    assert len(stats["export"]) == 1


def test_empty_chart_response_is_not_cached_and_force_refresh_clears_cache():
    """Failed/empty chart payloads must not be cached; force_refresh clears stale data."""
    api = EnergaAPI("u", "p", "tok", MagicMock())
    api._meters_data = [dict(G12W_METER)]

    # Seed stale cache entry and ensure force_refresh clears it
    api._chart_cache[("360074", "1-0:1.8.0*255", 1)] = [{"tm": 1, "zones": [9.9]}]
    api._fetch_all_meters = AsyncMock(return_value=[dict(G12W_METER)])
    api._api_get = AsyncMock(return_value={"response": {"mainChart": []}})

    asyncio.run(api.async_get_data(force_refresh=True))

    assert api._chart_cache == {}
    assert api._api_get.await_count == 2


def test_manual_history_defaults_to_uncached_fetch():
    """Direct async_get_history_hourly calls bypass cache unless use_cache=True."""
    api = EnergaAPI("u", "p", "tok", MagicMock())
    api._meters_data = [dict(G12W_METER)]

    now = datetime.now(TIMEZONE)
    midnight_ms = int(
        datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=TIMEZONE).timestamp()
        * 1000
    )
    api._chart_cache[("360074", "1-0:1.8.0*255", midnight_ms)] = [
        {"tm": midnight_ms, "zones": [1.0, None, None]}
    ]
    api._chart_cache[("360074", "1-0:2.8.0*255", midnight_ms)] = [
        {"tm": midnight_ms, "zones": [0.0, None, None]}
    ]
    api._api_get = AsyncMock(
        return_value={"response": {"mainChart": [{"tm": midnight_ms, "zones": [2.0, None, None]}]}}
    )

    res = asyncio.run(api.async_get_history_hourly("360074", now, include_timestamps=True))

    assert api._api_get.await_count == 2
    assert res["import"] == [(2.0, midnight_ms)]
    # Cache entries untouched when use_cache=False
    assert len(api._chart_cache) == 2
