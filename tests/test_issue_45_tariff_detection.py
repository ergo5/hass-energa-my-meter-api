"""Tests for issue #45: two-zone tariff detection without lastMeasurements.

Verifies that switching from G11 to G12W (or any supported two-zone tariff)
is detected even when lastMeasurements is empty or incomplete, while keeping
missing meter totals as None (unknown in HA) and leaving G11/G13 as 1 zone.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.energa_mobile.api import EnergaAPI
from custom_components.energa_mobile.const import is_two_zone_tariff


def _make_api_with_meter(tariff, last_measurements=None, meter_objects=None):
    api = EnergaAPI("u", "p", "tok", MagicMock())
    api._api_get = AsyncMock(
        return_value={
            "success": True,
            "response": {
                "meterPoints": [
                    {
                        "id": "mp_45",
                        "dev": "12345678",
                        "tariff": tariff,
                        "lastMeasurements": last_measurements if last_measurements is not None else [],
                        "meterObjects": meter_objects
                        if meter_objects is not None
                        else [{"obis": "1-0:1.8.0*255"}],
                        "agreementPoints": [{"code": "590000000000000001"}],
                    }
                ],
                "agreementPoints": [],
            },
        }
    )
    return api


class TestIsTwoZoneTariff:
    """Unit tests for is_two_zone_tariff helper."""

    @pytest.mark.parametrize(
        "tariff",
        ["G12", "G12W", "g12w", " G12r ", "G12N", "G12AS", "C12A", "C12B", "G12W - dom"],
    )
    def test_two_zone_tariffs_match(self, tariff):
        assert is_two_zone_tariff(tariff) is True

    @pytest.mark.parametrize("tariff", [None, "", "G11", "g11", "G13", "G13s", "C11"])
    def test_non_two_zone_tariffs_excluded(self, tariff):
        assert is_two_zone_tariff(tariff) is False


class TestIssue45FallbackDetection:
    """Integration tests for _fetch_all_meters zone fallback."""

    def test_g12w_with_empty_last_measurements_detects_two_zones(self):
        api = _make_api_with_meter("G12W", last_measurements=[])
        meters = asyncio.run(api._fetch_all_meters())

        assert len(meters) == 1
        m = meters[0]
        assert m["tariff"] == "G12W"
        assert m["zone_count"] == 2
        # Missing readings must stay None (unknown in HA), never fabricated 0
        assert m["total_plus"] is None
        assert m["total_plus_1"] is None
        assert m["total_plus_2"] is None

    def test_g12w_with_partial_last_measurements_detects_two_zones(self):
        api = _make_api_with_meter(
            "G12W",
            last_measurements=[{"zone": "A+ strefa 1", "value": 100.5}],
        )
        meters = asyncio.run(api._fetch_all_meters())

        m = meters[0]
        assert m["zone_count"] == 2
        assert m["total_plus_1"] == 100.5
        assert m["total_plus_2"] is None

    def test_g11_with_empty_last_measurements_stays_single_zone(self):
        api = _make_api_with_meter("G11", last_measurements=[])
        meters = asyncio.run(api._fetch_all_meters())
        assert meters[0]["zone_count"] == 1

    def test_g13_with_empty_last_measurements_stays_single_zone(self):
        api = _make_api_with_meter("G13", last_measurements=[])
        meters = asyncio.run(api._fetch_all_meters())
        assert meters[0]["zone_count"] == 1
