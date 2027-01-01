"""Regression tests for v4.18.2 fixes (#46, #47).

1. Smart-fetch cursor advances past known inactive_zone hours so full-day
   weekend/holiday zone 2 periods do not re-fetch yesterday after midnight.
2. EnergaAPI.async_get_data(force_refresh=True) preserves previous _meters_data
   until _fetch_all_meters() completes (fixes transient meter_count=0 race).
3. EnergaAPI.get_metrics() tracks login_count and auth_retry_count on 401/403.
"""

import asyncio
import importlib
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.energa_mobile.api import EnergaAPI, EnergaConnectionError
from custom_components.energa_mobile.const import DOMAIN, TIMEZONE
from custom_components.energa_mobile.statistics import PointQuality
from tests.conftest import make_mock_response


def test_cursor_advances_past_known_inactive_zone_hours():
    upd_mod = sys.modules["homeassistant.helpers.update_coordinator"]
    old_cls = getattr(upd_mod, "DataUpdateCoordinator", None)
    upd_mod.DataUpdateCoordinator = type(
        "FakeCoord",
        (),
        {"__init__": lambda self, h, _logger, name=None, update_interval=None: setattr(self, "hass", h)},
    )
    helpers_mod = sys.modules["homeassistant.helpers"]
    old_er = getattr(helpers_mod, "entity_registry", None)
    helpers_mod.entity_registry = sys.modules["homeassistant.helpers.entity_registry"]
    import custom_components.energa_mobile.coordinator as coord_mod

    coord_mod = importlib.reload(coord_mod)
    try:
        hass = MagicMock()
        entry = MagicMock(entry_id="e1")
        coord = coord_mod.EnergaCoordinator(hass, MagicMock(), entry)

        registry = SimpleNamespace(
            entities={
                "z1": SimpleNamespace(
                    unique_id="energa_1_import_1_stats",
                    entity_id="sensor.z1",
                    platform=DOMAIN,
                ),
                "z2": SimpleNamespace(
                    unique_id="energa_1_import_2_stats",
                    entity_id="sensor.z2",
                    platform=DOMAIN,
                ),
            }
        )
        now = datetime.now(TIMEZONE).replace(minute=0, second=0, microsecond=0)
        z1_last = now - timedelta(hours=18)  # stopped yesterday morning
        z2_last = now - timedelta(hours=2)   # active all holiday

        coord._last_stats_checked = {"sensor.z1", "sensor.z2"}
        coord._pre_fetched_stats = {
            "sensor.z1": {"start": z1_last, "sum": 100.0},
            "sensor.z2": {"start": z2_last, "sum": 200.0},
        }
        # All hours between z1_last+1h and z2_last are marked inactive_zone
        coord.quality_store._series["sensor.z1"] = {
            int((z1_last + timedelta(hours=offset)).timestamp()): PointQuality.INACTIVE_ZONE
            for offset in range(1, 17)
        }

        with patch("homeassistant.helpers.entity_registry.async_get", return_value=registry):
            start = asyncio.run(
                coord._get_smart_start_date("1", has_zones=True, has_export=False)
            )
            # Must start at z2_last + 1h (now-1h), NOT yesterday's z1_last + 1h (now-17h)
            assert start == z2_last + timedelta(hours=1)

            # If one hour in the middle is truly missing (not marked inactive_zone), stop there
            missing_ts = int((z1_last + timedelta(hours=3)).timestamp())
            coord.quality_store._series["sensor.z1"].pop(missing_ts)
            start_with_gap = asyncio.run(
                coord._get_smart_start_date("1", has_zones=True, has_export=False)
            )
            assert start_with_gap == z1_last + timedelta(hours=3)
    finally:
        upd_mod.DataUpdateCoordinator = old_cls
        helpers_mod.entity_registry = old_er
        importlib.reload(coord_mod)


def test_force_refresh_preserves_meters_data_on_fetch_error():
    api = EnergaAPI("u", "p", "tok", MagicMock())
    existing = [{"meter_point_id": "1", "meter_serial": "S1", "zone_count": 1}]
    api._meters_data = list(existing)
    api._fetch_all_meters = AsyncMock(side_effect=EnergaConnectionError("boom"))

    with pytest.raises(EnergaConnectionError):
        asyncio.run(api.async_get_data(force_refresh=True))

    assert api._meters_data == existing
    assert api.get_metrics()["meter_count"] == 1


def test_api_metrics_track_login_and_auth_retry_counts(mock_session):
    api = EnergaAPI("u", "p", "tok", mock_session)
    mock_session.get = MagicMock(
        side_effect=[
            make_mock_response(200, {"success": True}),
            make_mock_response(200, {"success": True, "token": "t1"}),
            make_mock_response(403, {}),
            make_mock_response(200, {"success": True}),
            make_mock_response(200, {"success": True, "token": "t2"}),
            make_mock_response(200, {"success": True, "response": {}}),
        ]
    )

    asyncio.run(api.async_login())
    asyncio.run(api._api_get("/resources/user/data"))

    metrics = api.get_metrics()
    assert metrics["login_count"] == 2
    assert metrics["auth_retry_count"] == 1
    assert metrics["request_count"] == 6
