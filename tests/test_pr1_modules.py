"""Tests for PR 1 modules (#46): diagnostics, coordinator metrics, services, API metrics."""

import asyncio
import importlib
import json
import sys
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol

from custom_components.energa_mobile.api import EnergaAPI
from custom_components.energa_mobile.const import DOMAIN, MAX_HISTORY_DAYS, TIMEZONE
from custom_components.energa_mobile.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.energa_mobile.services import (
    FETCH_HISTORY_SCHEMA,
    SERVICE_FETCH_HISTORY,
    async_register_services,
    async_unregister_services,
)
from tests.conftest import make_mock_response


class _FakeServices:
    """Minimal HA ServiceRegistry substitute."""

    def __init__(self) -> None:
        self.handlers: dict[tuple[str, str], tuple] = {}

    def has_service(self, domain: str, service: str) -> bool:
        return (domain, service) in self.handlers

    def async_register(self, domain: str, service: str, handler, schema=None) -> None:
        self.handlers[(domain, service)] = (handler, schema)

    def async_remove(self, domain: str, service: str) -> None:
        self.handlers.pop((domain, service), None)


class _FakeDataUpdateCoordinator:
    def __init__(self, hass, logger, name=None, update_interval=None):
        self.hass = hass
        self.logger = logger
        self.name = name
        self.update_interval = update_interval
        self.data = None


class TestDiagnosticsRedaction:
    """Diagnostics must expose useful runtime info with zero secrets or PII."""

    def test_redacts_secrets_and_pii_and_exposes_metrics(self):
        secret_user = "jan.kowalski@example.com"
        secret_pass = "SuperSecretPassword123!"
        secret_dev_token = "deadbeef" * 8
        secret_ppe = "590243891023106980"
        secret_serial = "00069839"
        secret_serial_us = "ABC_9988"
        secret_address = "Gdańsk, Tajna 42"
        secret_name = "Licznik Dom"
        secret_mpid = "360074"

        entry = MagicMock()
        entry.entry_id = "entry-secret-1"
        entry.data = {
            "username": secret_user,
            "password": secret_pass,
            "device_token": secret_dev_token,
        }
        entry.options = {
            "import_price_1": 1.25,
            "has_multi_zone": True,
            f"meter_{secret_serial}_import_price_1": 1.30,
            f"meter_{secret_serial}_export_price": 0.90,
            f"meter_{secret_serial_us}_import_price": 1.15,
        }

        api = MagicMock()
        api.get_metrics.return_value = {
            "request_count": 7,
            "last_login_duration_ms": 120.5,
            "meter_count": 1,
            "has_token": True,
            "session_closed": False,
        }
        coord = MagicMock()
        coord.last_update_success = True
        coord.data = [
            {
                "meter_point_id": secret_mpid,
                "meter_serial": secret_serial,
                "meter_name": secret_name,
                "ppe": secret_ppe,
                "address": secret_address,
                "tariff": "G12W",
                "zone_count": 2,
                "obis_plus": "1-0:1.8.0*255",
                "obis_minus": "1-0:2.8.0*255",
                "total_plus": 100.0,
                "total_minus": 20.0,
                "total_plus_1": 40.0,
                "total_plus_2": 60.0,
                "contract_date": "2025-01-01",
            }
        ]
        coord._hourly_stats = {
            secret_mpid: {"import_1": [{"start": "t", "state": 1.0}], "import_2": []}
        }
        coord.get_metrics.return_value = {
            "refresh_count": 2,
            "initial_refresh_duration_ms": 50.0,
            "initial_refresh_requests": 2,
            "last_refresh_duration_ms": 80.0,
            "last_refresh_requests": 4,
            "last_refresh_hourly_stats": True,
            "cached_entity_stats_count": 4,
        }

        hass = MagicMock()
        hass.data = {
            DOMAIN: {
                "entry-secret-1": {
                    "api": api,
                    "coordinator": coord,
                    "metrics": {
                        "login_duration_ms": 120.5,
                        "setup_duration_ms": 200.0,
                        "setup_requests": 4,
                    },
                }
            }
        }

        diag = asyncio.run(async_get_config_entry_diagnostics(hass, entry))
        serialized = json.dumps(diag, ensure_ascii=False)

        for leaked in (
            secret_user,
            secret_pass,
            secret_dev_token,
            secret_ppe,
            secret_serial,
            secret_serial_us,
            secret_address,
            secret_name,
            secret_mpid,
        ):
            assert leaked not in serialized, f"Secret leaked in diagnostics: {leaked}"

        assert diag["entry"]["data"]["username"] == "**REDACTED**"
        assert diag["entry"]["data"]["password"] == "**REDACTED**"
        assert diag["entry"]["data"]["device_token"] == "**REDACTED**"
        assert diag["entry"]["options"]["meter_1_import_price_1"] == 1.30
        assert diag["entry"]["options"]["meter_1_export_price"] == 0.90
        assert diag["entry"]["options"]["meter_2_import_price"] == 1.15
        assert diag["metrics"]["startup"]["setup_requests"] == 4
        assert diag["metrics"]["api"]["request_count"] == 7
        assert diag["metrics"]["coordinator"]["refresh_count"] == 2
        assert diag["runtime"]["hourly_stats_counts"] == {
            "meter_1": {"import_1": 1, "import_2": 0}
        }
        assert diag["meters"] == [
            {
                "meter_index": 1,
                "tariff": "G12W",
                "zone_count": 2,
                "has_obis_plus": True,
                "has_obis_minus": True,
                "has_total_plus": True,
                "has_total_minus": True,
                "has_total_plus_zones": True,
                "has_total_minus_zones": False,
                "has_contract_date": True,
            }
        ]


class TestCoordinatorAndApiMetrics:
    """Baseline metrics track request counts and refresh durations."""

    def test_api_request_count_tracks_login_and_retries(self, mock_session):
        api = EnergaAPI("u", "p", "tok", mock_session)
        mock_session.get = MagicMock(
            side_effect=[
                make_mock_response(200, {"success": True}),  # SessionStatus
                make_mock_response(200, {"success": True, "token": "t1"}),  # UserLogin
                make_mock_response(403, {}),  # first data call -> 403
                make_mock_response(200, {"success": True}),  # retry SessionStatus
                make_mock_response(200, {"success": True, "token": "t2"}),  # retry UserLogin
                make_mock_response(200, {"success": True, "response": {}}),  # retry data call
            ]
        )

        asyncio.run(api.async_login())
        assert api.get_metrics()["request_count"] == 2
        assert api.get_metrics()["last_login_duration_ms"] is not None

        asyncio.run(api._api_get("/resources/user/data"))
        metrics = api.get_metrics()
        assert metrics["request_count"] == 6
        assert "password" not in metrics
        assert "token" not in metrics

    def test_coordinator_records_initial_and_subsequent_refresh_metrics(self):
        upd_mod = sys.modules["homeassistant.helpers.update_coordinator"]
        old_cls = getattr(upd_mod, "DataUpdateCoordinator", None)
        upd_mod.DataUpdateCoordinator = _FakeDataUpdateCoordinator
        import custom_components.energa_mobile.coordinator as coord_mod

        coord_mod = importlib.reload(coord_mod)
        try:
            req_counter = {"n": 0}
            meter = {
                "meter_point_id": "1",
                "meter_serial": "S1",
                "zone_count": 1,
                "total_plus": 10.0,
            }

            api = MagicMock()
            api.get_metrics.side_effect = lambda: {"request_count": req_counter["n"]}

            async def _get_data(force_refresh=True):
                req_counter["n"] += 2
                return [meter]

            async def _get_hist(meter_id, start_date=None):
                req_counter["n"] += 3
                return {"import": [], "export": []}

            api.async_get_data = AsyncMock(side_effect=_get_data)
            api.async_get_hourly_statistics = AsyncMock(side_effect=_get_hist)

            coord = coord_mod.EnergaCoordinator(MagicMock(), api, MagicMock())
            coord._fetch_last_stats_for_meter = AsyncMock()
            coord._get_smart_start_date = AsyncMock(
                return_value=datetime(2026, 12, 1, tzinfo=TIMEZONE)
            )

            coord._fetch_hourly_stats = False
            asyncio.run(coord._async_update_data())

            coord._fetch_hourly_stats = True
            asyncio.run(coord._async_update_data())

            metrics = coord.get_metrics()
            assert metrics["refresh_count"] == 2
            assert metrics["initial_refresh_requests"] == 2
            assert metrics["initial_refresh_duration_ms"] is not None
            assert metrics["last_refresh_requests"] == 5
            assert metrics["last_refresh_duration_ms"] is not None
            assert metrics["last_refresh_hourly_stats"] is True
        finally:
            upd_mod.DataUpdateCoordinator = old_cls
            importlib.reload(coord_mod)


class TestServicesModule:
    """Service registration is idempotent, multi-entry aware, and cleans up properly."""

    def test_schema_validation(self):
        assert FETCH_HISTORY_SCHEMA({"start_date": "2026-12-01"})["days"] == 30
        with pytest.raises(vol.Invalid):
            FETCH_HISTORY_SCHEMA({"start_date": "2026-12-01", "days": 0})
        with pytest.raises(vol.Invalid):
            FETCH_HISTORY_SCHEMA(
                {"start_date": "2026-12-01", "days": MAX_HISTORY_DAYS + 1}
            )

    def test_multi_entry_fetch_and_cleanup(self):
        hass = MagicMock()
        hass.services = _FakeServices()

        api1, api2 = MagicMock(), MagicMock()
        api1.async_get_data = AsyncMock(
            return_value=[{"meter_point_id": "m1", "total_plus": 10.0}]
        )
        api2.async_get_data = AsyncMock(
            return_value=[{"meter_point_id": "m2", "total_plus": 20.0}]
        )
        entry1, entry2 = MagicMock(entry_id="e1"), MagicMock(entry_id="e2")
        hass.data = {
            DOMAIN: {
                "e1": {"api": api1, "entry": entry1},
                "e2": {"api": api2, "entry": entry2},
            }
        }
        import_mock = AsyncMock()

        async_register_services(hass, import_mock)
        # Second registration is a no-op (keeps first handler)
        second_mock = AsyncMock()
        async_register_services(hass, second_mock)
        assert len(hass.services.handlers) == 1

        handler, _schema = hass.services.handlers[(DOMAIN, SERVICE_FETCH_HISTORY)]
        call = SimpleNamespace(data={"start_date": "2026-12-01", "days": 5})
        asyncio.run(handler(call))

        assert import_mock.await_count == 2
        second_mock.assert_not_called()

        # Removing one entry leaves service registered; removing last cleans up
        hass.data[DOMAIN].pop("e1")
        async_unregister_services(hass)
        assert hass.services.has_service(DOMAIN, SERVICE_FETCH_HISTORY)

        hass.data[DOMAIN].pop("e2")
        async_unregister_services(hass)
        assert not hass.services.has_service(DOMAIN, SERVICE_FETCH_HISTORY)

    def test_invalid_date_creates_notification_without_importing(self):
        hass = MagicMock()
        hass.services = _FakeServices()
        hass.data = {DOMAIN: {"e1": {"api": MagicMock(), "entry": MagicMock()}}}
        import_mock = AsyncMock()

        async_register_services(hass, import_mock)
        handler, _schema = hass.services.handlers[(DOMAIN, SERVICE_FETCH_HISTORY)]

        with patch(
            "custom_components.energa_mobile.services.persistent_notification.async_create"
        ) as mock_notify:
            asyncio.run(
                handler(SimpleNamespace(data={"start_date": "01-12-2026", "days": 5}))
            )

        import_mock.assert_not_called()
        mock_notify.assert_called_once()
