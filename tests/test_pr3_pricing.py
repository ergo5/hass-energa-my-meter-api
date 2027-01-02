"""Tests for PR 3 (#48A): versioned rate engine and incremental cost calculation."""

from datetime import date, datetime
from unittest.mock import MagicMock

import pytest

from custom_components.energa_mobile.const import TIMEZONE
from custom_components.energa_mobile.data_updater import EnergaDataUpdater
from custom_components.energa_mobile.pricing import (
    CONF_RATE_HISTORY,
    RateComponent,
    RateEntry,
    RateSource,
    build_rate_table_from_options,
    resolve_rate_at,
    upsert_manual_rate,
)
from custom_components.energa_mobile.statistics import (
    PointQuality,
    reconcile_statistics_series,
)


def _dt(year: int, month: int, day: int, hour: int) -> datetime:
    return datetime(year, month, day, hour, 0, 0, tzinfo=TIMEZONE)


class TestIncrementalCostAcceptance:
    """#48 core requirement: 2 kWh @ 1 PLN + 3 kWh @ 2 PLN = 8 PLN (never 10 PLN)."""

    def test_2kwh_at_1pln_and_3kwh_at_2pln_equals_8pln(self):
        rates = [
            RateEntry("S1", "import", "total", RateComponent.ENERGY, 1.0, date(2027, 1, 1), date(2027, 1, 1), RateSource.MANUAL),
            RateEntry("S1", "import", "total", RateComponent.ENERGY, 2.0, date(2027, 1, 2), None, RateSource.MANUAL),
        ]
        d1 = _dt(2027, 1, 1, 10)
        d2 = _dt(2027, 1, 2, 10)

        e_stats, c_stats, _ = reconcile_statistics_series(
            incoming_points=[
                {"dt": d1, "value": 2.0, "quality": PointQuality.MEASURED},
                {"dt": d2, "value": 3.0, "quality": PointQuality.MEASURED},
            ],
            existing_records=[],
            existing_qualities={},
            price=2.0,  # would give 5 * 2 = 10 PLN under old buggy formula!
            entity_id="sensor.test",
            rate_resolver=lambda dt_utc: resolve_rate_at(rates, dt_utc, "import", "S1"),
        )
        assert [r["sum"] for r in e_stats] == [2.0, 5.0]
        assert [r["state"] for r in c_stats] == [2.0, 6.0]
        assert [r["sum"] for r in c_stats] == [2.0, 8.0]

    def test_8pln_preserved_after_restart_and_history_repair(self):
        rates = [
            RateEntry("S1", "import", "total", RateComponent.ENERGY, 1.0, date(2027, 1, 1), date(2027, 1, 1), RateSource.MANUAL),
            RateEntry("S1", "import", "total", RateComponent.ENERGY, 2.0, date(2027, 1, 2), None, RateSource.MANUAL),
        ]
        d1 = _dt(2027, 1, 1, 10)
        d2 = _dt(2027, 1, 2, 10)

        # Simulate restart: only day 1 is anchored (energy sum=2.0, cost sum=2.0)
        e_after, c_after, _ = reconcile_statistics_series(
            incoming_points=[{"dt": d2, "value": 3.0, "quality": PointQuality.MEASURED}],
            existing_records=[{"start": d1, "state": 2.0, "sum": 2.0}],
            existing_qualities={int(d1.timestamp()): PointQuality.MEASURED},
            price=2.0,
            entity_id="sensor.test",
            existing_cost_records=[{"start": d1, "state": 2.0, "sum": 2.0}],
            rate_resolver=lambda dt_utc: resolve_rate_at(rates, dt_utc, "import", "S1"),
        )
        assert e_after[-1]["sum"] == pytest.approx(5.0)
        assert c_after[-1]["sum"] == pytest.approx(8.0)

        # Simulate history repair: gap at d1_gap (1 kWh @ 1 PLN) inserted between d1 (1 kWh) and d2 (3 kWh)
        d1_gap = _dt(2027, 1, 1, 11)
        e_rep, c_rep, _ = reconcile_statistics_series(
            incoming_points=[
                {"dt": d1_gap, "value": 1.0, "quality": PointQuality.MEASURED},
                {"dt": d2, "value": 3.0, "quality": PointQuality.MEASURED},
            ],
            existing_records=[
                {"start": d1, "state": 1.0, "sum": 1.0},
                {"start": d2, "state": 3.0, "sum": 4.0},
            ],
            existing_qualities={},
            price=2.0,
            entity_id="sensor.test",
            existing_cost_records=[
                {"start": d1, "state": 1.0, "sum": 1.0},
                {"start": d2, "state": 6.0, "sum": 7.0},
            ],
            rate_resolver=lambda dt_utc: resolve_rate_at(rates, dt_utc, "import", "S1"),
        )
        assert [r["sum"] for r in e_rep] == [2.0, 5.0]
        assert [r["sum"] for r in c_rep] == [2.0, 8.0]

    def test_data_updater_uses_versioned_rates_and_cost_anchor(self):
        entry = MagicMock()
        entry.options = {
            "import_price": 2.0,
            CONF_RATE_HISTORY: [
                RateEntry("S1", "import", "total", RateComponent.ENERGY, 1.0, date(2027, 1, 1), date(2027, 1, 1), RateSource.MANUAL).to_dict(),
                RateEntry("S1", "import", "total", RateComponent.ENERGY, 2.0, date(2027, 1, 2), None, RateSource.MANUAL).to_dict(),
            ],
        }
        d1 = _dt(2027, 1, 1, 10)
        d2 = _dt(2027, 1, 2, 10)
        updater = EnergaDataUpdater(
            MagicMock(),
            entry,
            pre_fetched_stats={"sensor.e": {"start": d1, "sum": 2.0, "state": 2.0}},
            pre_fetched_cost_stats={"sensor.e_cost": {"start": d1, "sum": 2.0, "state": 2.0}},
        )
        e_stats, c_stats = updater.gather_stats_for_sensor(
            meter_id="S1",
            data_key="import",
            hourly_data=[{"dt": d2, "value": 3.0, "quality": PointQuality.MEASURED}],
            entity_id="sensor.e",
        )
        assert e_stats[0]["sum"] == pytest.approx(5.0)
        assert c_stats[0]["sum"] == pytest.approx(8.0)


class TestRateResolutionAndPrecedence:
    """Export, tariff/zone changes, DST midnight, precedence, and incomplete rates."""

    def test_source_precedence_manual_over_catalog_and_legacy(self):
        options = {
            "import_price_1": 1.0,
            CONF_RATE_HISTORY: [
                RateEntry(None, "import", "1", RateComponent.ENERGY, 1.2, date(2027, 1, 1), date(2027, 12, 31), RateSource.CATALOG).to_dict(),
                RateEntry(None, "import", "1", RateComponent.DISTRIBUTION, 0.3, date(2027, 1, 1), date(2027, 12, 31), RateSource.CATALOG).to_dict(),
                RateEntry("S1", "import", "1", RateComponent.ENERGY, 1.5, date(2027, 1, 10), date(2027, 1, 15), RateSource.MANUAL).to_dict(),
            ],
        }
        table = build_rate_table_from_options(options, meter_id="S1")

        # Jan 10: manual energy (1.5) + catalog distribution (0.3) = 1.8
        res_override = resolve_rate_at(table, _dt(2027, 1, 10, 12), "import_1", "S1")
        assert res_override.is_complete is True
        assert res_override.total_pln_per_kwh == pytest.approx(1.8)
        assert res_override.components[RateComponent.ENERGY].source == RateSource.MANUAL
        assert res_override.components[RateComponent.DISTRIBUTION].source == RateSource.CATALOG

        # Jan 20: catalog energy (1.2) + catalog distribution (0.3) = 1.5
        res_catalog = resolve_rate_at(table, _dt(2027, 1, 20, 12), "import_1", "S1")
        assert res_catalog.total_pln_per_kwh == pytest.approx(1.5)

        # Dec 2026: falls back to LEGACY (1.0)
        res_legacy = resolve_rate_at(table, _dt(2026, 12, 20, 12), "import_1", "S1")
        assert res_legacy.total_pln_per_kwh == pytest.approx(1.0)
        assert res_legacy.components[RateComponent.ENERGY].source == RateSource.LEGACY

    def test_dst_spring_forward_evaluates_rate_in_warsaw_local_date(self):
        # 2026-03-28 23:00 UTC == 2026-03-29 00:00 CET (local date is March 29!)
        rates = [
            RateEntry(None, "import", "total", RateComponent.ENERGY, 1.0, date(2026, 3, 28), date(2026, 3, 28), RateSource.MANUAL),
            RateEntry(None, "import", "total", RateComponent.ENERGY, 2.5, date(2026, 3, 29), None, RateSource.MANUAL),
        ]
        utc_dt = _dt(2026, 3, 29, 0).astimezone(
            datetime.fromisoformat("2026-01-01T00:00:00+00:00").tzinfo
        )
        assert utc_dt.day == 28  # still March 28 in UTC!
        res = resolve_rate_at(rates, utc_dt, "import")
        assert res.local_date == date(2026, 3, 29)
        assert res.total_pln_per_kwh == pytest.approx(2.5)

    def test_export_and_incomplete_rate_never_writes_zero_cost(self):
        rates = [
            RateEntry(None, "export", None, RateComponent.ENERGY, 0.75, date(2027, 1, 1), date(2027, 1, 1), RateSource.CATALOG),
        ]
        d1 = _dt(2027, 1, 1, 12)
        d2 = _dt(2027, 1, 2, 12)  # no export rate covers Jan 2!

        res_missing = resolve_rate_at(rates, d2, "export_1")
        assert res_missing.is_complete is False
        assert res_missing.total_pln_per_kwh is None

        e_stats, c_stats, _ = reconcile_statistics_series(
            incoming_points=[
                {"dt": d1, "value": 4.0, "quality": PointQuality.MEASURED},
                {"dt": d2, "value": 5.0, "quality": PointQuality.MEASURED},
            ],
            existing_records=[],
            existing_qualities={},
            price=0.0,
            entity_id="sensor.export",
            rate_resolver=lambda dt_utc: resolve_rate_at(rates, dt_utc, "export_1"),
        )
        assert len(e_stats) == 2
        assert len(c_stats) == 1  # d2 skipped instead of writing fake 0 PLN!
        assert c_stats[0]["sum"] == pytest.approx(3.0)

    def test_upsert_manual_rate_closes_prior_open_entry_without_deleting_catalog(self):
        options = {
            CONF_RATE_HISTORY: [
                RateEntry(None, "import", "1", RateComponent.ENERGY, 1.1, date(2026, 1, 1), None, RateSource.CATALOG).to_dict(),
                RateEntry("S1", "import", "1", RateComponent.ENERGY, 1.0, date(2026, 1, 1), None, RateSource.MANUAL).to_dict(),
            ]
        }
        updated = upsert_manual_rate(
            options,
            RateEntry("S1", "import", "1", RateComponent.ENERGY, 1.5, date(2027, 1, 1), None, RateSource.MANUAL),
        )
        table = build_rate_table_from_options(updated, meter_id="S1", include_legacy=False)
        catalog = [r for r in table if r.source == RateSource.CATALOG]
        manuals = sorted([r for r in table if r.source == RateSource.MANUAL], key=lambda r: r.valid_from)
        assert len(catalog) == 1  # untouched
        assert len(manuals) == 2
        assert manuals[0].valid_to == date(2026, 12, 31)
        assert manuals[1].valid_from == date(2027, 1, 1)
        assert manuals[1].price_pln_per_kwh == 1.5
        # Verify yesterday vs today resolve properly
        assert resolve_rate_at(table, _dt(2026, 12, 31, 23), "import_1", "S1").total_pln_per_kwh == 1.0
        assert resolve_rate_at(table, _dt(2027, 1, 1, 0), "import_1", "S1").total_pln_per_kwh == 1.5
