"""Tests for PR 2 (#46, #47): unified statistics pipeline, est/cplt, null vs 0.0, gap healing."""

import asyncio
import importlib
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.energa_mobile.api import (
    EnergaAPI,
    EnergaChartFetchError,
)
from custom_components.energa_mobile.const import DOMAIN, TIMEZONE
from custom_components.energa_mobile.statistics import (
    PointQuality,
    QualityStore,
    can_overwrite_quality,
    detect_gaps_in_window,
    merge_dst_duplicate_points,
    reconcile_statistics_series,
)

UTC = TIMEZONE


def _dt(year: int, month: int, day: int, hour: int) -> datetime:
    return datetime(year, month, day, hour, 0, 0, tzinfo=TIMEZONE)


class TestApiMetadataAndZeroSemantics:
    """#47: Distinguish real 0.0, inactive_zone, missing, estimated, incomplete."""

    def test_extract_chart_metadata_distinguishes_zero_inactive_missing_est_cplt(self):
        raw = [
            {"tm": 1000, "zones": [0.0, None, None], "est": False, "cplt": True},
            {"tm": 2000, "zones": [None, 0.75, None], "est": True, "cplt": True},
            {"tm": 3000, "zones": [0.5, None, None], "est": False, "cplt": False},
            {"tm": 4000, "zones": [None, None, None], "est": False, "cplt": True},
        ]

        z1 = EnergaAPI._extract_chart_points_with_metadata(raw, zone_index=0)
        assert z1[0]["value"] == 0.0 and z1[0]["quality"] == PointQuality.MEASURED
        assert z1[1]["value"] is None and z1[1]["quality"] == PointQuality.INACTIVE_ZONE
        assert z1[2]["value"] == 0.5 and z1[2]["quality"] == PointQuality.INCOMPLETE
        assert z1[3]["value"] is None and z1[3]["quality"] == PointQuality.MISSING

        z2 = EnergaAPI._extract_chart_points_with_metadata(raw, zone_index=1)
        assert z2[0]["value"] is None and z2[0]["quality"] == PointQuality.INACTIVE_ZONE
        assert z2[1]["value"] == 0.75 and z2[1]["quality"] == PointQuality.ESTIMATED
        assert z2[3]["value"] is None and z2[3]["quality"] == PointQuality.MISSING

        total = EnergaAPI._extract_chart_points_with_metadata(raw, zone_index=None)
        assert total[0]["value"] == 0.0 and total[0]["quality"] == PointQuality.MEASURED
        assert total[1]["value"] == 0.75 and total[1]["quality"] == PointQuality.ESTIMATED
        assert total[2]["value"] == 0.5 and total[2]["quality"] == PointQuality.INCOMPLETE
        assert total[3]["value"] is None and total[3]["quality"] == PointQuality.MISSING

    def test_fetch_chart_raw_raises_when_raise_on_error_true(self):
        api = EnergaAPI("u", "p", "tok", MagicMock())
        api._api_get = AsyncMock(side_effect=RuntimeError("500 server error"))

        with pytest.raises(EnergaChartFetchError):
            asyncio.run(
                api._fetch_chart_raw("1", "1-0:2.8.0*255", 1000, raise_on_error=True)
            )

        # Legacy default remains non-raising []
        res = asyncio.run(api._fetch_chart_raw("1", "1-0:2.8.0*255", 1000))
        assert res == []

    def test_fetch_all_meters_preserves_genuine_zero_total(self):
        api = EnergaAPI("u", "p", "tok", MagicMock())
        api._api_get = AsyncMock(
            return_value={
                "response": {
                    "meterPoints": [
                        {
                            "id": "1",
                            "dev": "S1",
                            "tariff": "G11",
                            "lastMeasurements": [
                                {"zone": "A+ strefa 1", "value": 0.0},
                                {"zone": "A- strefa 1", "value": None},
                            ],
                            "meterObjects": [{"obis": "1-0:1.8.0*255"}],
                        }
                    ]
                }
            }
        )
        meters = asyncio.run(api._fetch_all_meters())
        assert meters[0]["total_plus"] == 0.0
        assert meters[0]["total_minus"] is None

    def test_async_get_data_sets_none_when_all_points_missing(self):
        api = EnergaAPI("u", "p", "tok", MagicMock())
        api._meters_data = [
            {
                "meter_point_id": "1",
                "meter_serial": "S1",
                "zone_count": 2,
                "obis_plus": "1-0:1.8.0*255",
                "obis_minus": "1-0:2.8.0*255",
            }
        ]
        api._api_get = AsyncMock(
            return_value={
                "response": {
                    "mainChart": [
                        {"tm": 1000, "zones": [None, None, None], "est": False, "cplt": True}
                    ]
                }
            }
        )
        meters = asyncio.run(api.async_get_data(force_refresh=False))
        assert meters[0]["daily_pobor"] is None
        assert meters[0]["daily_pobor_1"] is None
        assert meters[0]["daily_pobor_2"] is None
        assert meters[0]["daily_produkcja"] is None

    def test_hourly_stats_skips_failed_day_without_fake_zeros(self):
        api = EnergaAPI("u", "p", "tok", MagicMock())
        api._meters_data = [
            {
                "meter_point_id": "1",
                "meter_serial": "S1",
                "zone_count": 1,
                "obis_plus": "1-0:1.8.0*255",
                "obis_minus": None,
            }
        ]
        now = datetime.now(TIMEZONE)
        start = now - timedelta(days=1)
        ok_ts = int(now.timestamp() * 1000)

        api.async_get_history_hourly = AsyncMock(
            side_effect=[
                EnergaChartFetchError("transient timeout"),
                {
                    "import": [
                        {
                            "value": 0.0,
                            "tm_ms": ok_ts,
                            "quality": "measured",
                            "est": False,
                            "cplt": True,
                        }
                    ],
                    "export": [],
                },
            ]
        )

        with patch("asyncio.sleep", new_callable=AsyncMock):
            res = asyncio.run(
                api.async_get_hourly_statistics(
                    "1", start_date=start, include_metadata=True
                )
            )
        assert len(res["import"]) == 1
        assert res["import"][0]["state"] == 0.0
        assert res["import"][0]["quality"] == "measured"


class TestQualityAndReconciliation:
    """#47: Gap -> correction -> re-import, protection of measured points, DST merge."""

    def test_quality_overwrite_rules(self):
        assert can_overwrite_quality(PointQuality.MEASURED, PointQuality.MISSING) is False
        assert can_overwrite_quality(PointQuality.MEASURED, PointQuality.INACTIVE_ZONE) is False
        assert can_overwrite_quality(PointQuality.MEASURED, PointQuality.INCOMPLETE) is False
        assert can_overwrite_quality(PointQuality.MEASURED, PointQuality.ESTIMATED) is False
        assert can_overwrite_quality(PointQuality.MEASURED, PointQuality.MEASURED) is True
        assert can_overwrite_quality(PointQuality.ESTIMATED, PointQuality.MEASURED) is True
        assert can_overwrite_quality(PointQuality.ESTIMATED, PointQuality.INCOMPLETE) is False
        assert can_overwrite_quality(PointQuality.MISSING, PointQuality.ESTIMATED) is True

    def test_gap_then_correction_then_reimport_is_monotonic_and_idempotent(self):
        h15, h16, h17, h18 = _dt(2026, 12, 31, 15), _dt(2026, 12, 31, 16), _dt(2026, 12, 31, 17), _dt(2026, 12, 31, 18)
        # Initial state: 15:00 (sum=10.0) and 18:00 (sum=11.0, state=1.0), gap at 16:00 and 17:00
        existing = [
            {"start": h15, "state": 2.0, "sum": 10.0},
            {"start": h18, "state": 1.0, "sum": 11.0},
        ]

        # Step 1: API returns gap healed (16:00=0.5 estimated, 17:00=0.0 measured) + 18:00 unchanged
        incoming_1 = [
            {"dt": h16, "value": 0.5, "quality": PointQuality.ESTIMATED},
            {"dt": h17, "value": 0.0, "quality": PointQuality.MEASURED},
            {"dt": h18, "value": 1.0, "quality": PointQuality.MEASURED},
        ]
        e1, c1, q1 = reconcile_statistics_series(
            incoming_1,
            existing,
            {},
            price=2.0,
            entity_id="sensor.test",
            existing_cost_records=[
                {"start": h15, "state": 4.0, "sum": 20.0},
                {"start": h18, "state": 2.0, "sum": 22.0},
            ],
        )
        assert [r["start"] for r in e1] == [
            h16.astimezone(e1[0]["start"].tzinfo),
            h17.astimezone(e1[1]["start"].tzinfo),
            h18.astimezone(e1[2]["start"].tzinfo),
        ]
        assert [round(r["sum"], 3) for r in e1] == [10.5, 10.5, 11.5]
        assert [round(r["sum"], 3) for r in c1] == [21.0, 21.0, 23.0]
        assert q1[int(h16.timestamp())] == PointQuality.ESTIMATED
        assert q1[int(h17.timestamp())] == PointQuality.MEASURED

        # Update existing snapshot & quality map
        existing_after_1 = [existing[0], *e1]
        cost_after_1 = [{"start": h15, "state": 4.0, "sum": 20.0}, *c1]
        qual_after_1 = {int(h15.timestamp()): PointQuality.MEASURED, int(h18.timestamp()): PointQuality.MEASURED, **q1}

        # Step 2: Estimate/missing tries to overwrite measured 17:00 and measured 15:00 -> blocked!
        incoming_bad = [
            {"dt": h15, "value": 99.0, "quality": PointQuality.ESTIMATED},
            {"dt": h17, "value": None, "quality": PointQuality.MISSING},
            {"dt": h16, "value": 0.8, "quality": PointQuality.MEASURED},  # upgrades estimated -> measured!
        ]
        e2, c2, q2 = reconcile_statistics_series(
            incoming_bad,
            existing_after_1,
            qual_after_1,
            price=2.0,
            entity_id="sensor.test",
            existing_cost_records=cost_after_1,
        )
        assert len(e2) == 3  # 16:00, 17:00, 18:00 recomputed; 15:00 untouched!
        assert [round(r["state"], 3) for r in e2] == [0.8, 0.0, 1.0]
        assert [round(r["sum"], 3) for r in e2] == [10.8, 10.8, 11.8]
        assert [round(r["sum"], 3) for r in c2] == [21.6, 21.6, 23.6]
        assert q2[int(h16.timestamp())] == PointQuality.MEASURED
        assert int(h15.timestamp()) not in q2

        # Step 3: Exact re-import is an idempotent no-op (zero duplicates, zero jump)
        existing_after_2 = [existing[0], *e2]
        qual_after_2 = {**qual_after_1, **q2}
        e3, c3, q3 = reconcile_statistics_series(
            [
                {"dt": h15, "value": 2.0, "quality": PointQuality.MEASURED},
                {"dt": h16, "value": 0.8, "quality": PointQuality.MEASURED},
                {"dt": h17, "value": 0.0, "quality": PointQuality.MEASURED},
                {"dt": h18, "value": 1.0, "quality": PointQuality.MEASURED},
            ],
            existing_after_2,
            qual_after_2,
            price=2.0,
            entity_id="sensor.test",
        )
        assert e3 == []
        assert c3 == []
        assert q3 == {}

    def test_dst_merge_keeps_lowest_quality_rank(self):
        same_utc = datetime(2026, 3, 29, 1, 0, tzinfo=TIMEZONE).astimezone(
            datetime.fromisoformat("2026-01-01T00:00:00+00:00").tzinfo
        )
        merged = merge_dst_duplicate_points(
            [
                {"dt": same_utc, "value": 1.2, "quality": PointQuality.MEASURED},
                {"dt": same_utc, "value": 0.3, "quality": PointQuality.ESTIMATED},
            ]
        )
        assert len(merged) == 1
        assert merged[0]["value"] == pytest.approx(1.5)
        assert merged[0]["quality"] == PointQuality.ESTIMATED

    def test_detect_gaps_flags_interior_gap_and_ignores_trailing(self):
        h15, h20, h21 = _dt(2026, 12, 31, 15), _dt(2026, 12, 31, 20), _dt(2026, 12, 31, 21)
        gap = detect_gaps_in_window(
            {
                "imp": [{"start": h15}, {"start": h15 + timedelta(hours=1)}],
                "exp": [{"start": h15}, {"start": h20}, {"start": h21}],
            }
        )
        assert gap == (h15 + timedelta(hours=1)).astimezone(gap.tzinfo)

        no_gap = detect_gaps_in_window(
            {"exp": [{"start": h15}, {"start": h15 + timedelta(hours=1)}]}
        )
        assert no_gap is None

    def test_inactive_zone_recorded_without_fake_zero_and_ignored_by_gap_detector(self):
        h15, h16, h17, h18 = (
            _dt(2026, 12, 31, 15),
            _dt(2026, 12, 31, 16),
            _dt(2026, 12, 31, 17),
            _dt(2026, 12, 31, 18),
        )
        existing = [
            {"start": h15, "state": 0.0, "sum": 10.0},
            {"start": h18, "state": 0.0, "sum": 10.0},
        ]
        incoming = [
            {"dt": h16, "value": None, "quality": PointQuality.INACTIVE_ZONE},
            {"dt": h17, "value": None, "quality": PointQuality.INACTIVE_ZONE},
            {"dt": h15, "value": None, "quality": PointQuality.INACTIVE_ZONE},  # blocked by existing measured row
        ]
        e_stats, c_stats, q_upd = reconcile_statistics_series(
            incoming, existing, {}, price=1.0, entity_id="sensor.exp2"
        )
        assert e_stats == []
        assert c_stats == []
        assert q_upd == {
            int(h16.timestamp()): PointQuality.INACTIVE_ZONE,
            int(h17.timestamp()): PointQuality.INACTIVE_ZONE,
        }
        assert (
            detect_gaps_in_window(
                {"sensor.exp2": existing},
                known_inactive_by_eid={"sensor.exp2": set(q_upd.keys())},
            )
            is None
        )
        # If one of the hours is truly missing (not inactive), gap is still flagged
        partial_gap = detect_gaps_in_window(
            {"sensor.exp2": existing},
            known_inactive_by_eid={"sensor.exp2": {int(h16.timestamp())}},
        )
        assert partial_gap == h17.astimezone(partial_gap.tzinfo)


class TestQualityStoreAndCoordinatorCursor:
    """QualityStore persistence pruning and multi-series coordinator cursor."""

    def test_quality_store_prunes_old_measured_but_keeps_pending(self):
        hass = MagicMock()
        store = QualityStore(hass, "entry-1")
        saved = {}

        fake_backend = MagicMock()
        fake_backend.async_load = AsyncMock(return_value=None)
        fake_backend.async_save = AsyncMock(side_effect=lambda data: saved.update(data))
        store._store = fake_backend

        old_ts = int((datetime.now(TIMEZONE) - timedelta(days=120)).timestamp())
        recent_ts = int((datetime.now(TIMEZONE) - timedelta(days=2)).timestamp())
        asyncio.run(store.async_load())
        assert store.update_series(
            "sensor.a",
            {
                old_ts: PointQuality.MEASURED,
                old_ts + 3600: PointQuality.ESTIMATED,
                recent_ts: PointQuality.MEASURED,
            },
        )
        asyncio.run(store.async_save())

        kept = saved["series"]["sensor.a"]
        assert str(old_ts) not in kept
        assert kept[str(old_ts + 3600)] == "e"
        assert kept[str(recent_ts)] == "m"
        assert store.find_earliest_pending(["sensor.a"]) is not None

    def test_coordinator_cursor_uses_earliest_series_and_gap(self):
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
                    "imp": SimpleNamespace(
                        unique_id="energa_1_import_1_stats",
                        entity_id="sensor.imp1",
                        platform=DOMAIN,
                    ),
                    "exp": SimpleNamespace(
                        unique_id="energa_1_export_1_stats",
                        entity_id="sensor.exp1",
                        platform=DOMAIN,
                    ),
                }
            )
            now = datetime.now(TIMEZONE).replace(minute=0, second=0, microsecond=0)
            imp_last = now - timedelta(hours=2)
            exp_last = now - timedelta(hours=6)

            coord._last_stats_checked = {"sensor.imp1", "sensor.exp1"}
            coord._pre_fetched_stats = {
                "sensor.imp1": {"start": imp_last, "sum": 10.0},
                "sensor.exp1": {"start": exp_last, "sum": 2.0},
            }
            coord._recent_stats = {
                "sensor.imp1": [{"start": imp_last, "sum": 10.0, "state": 1.0}],
                "sensor.exp1": [
                    {"start": now - timedelta(hours=10), "sum": 2.0, "state": 0.0},
                    {"start": exp_last, "sum": 2.0, "state": 0.0},
                ],
            }

            with patch("homeassistant.helpers.entity_registry.async_get", return_value=registry):
                start = asyncio.run(
                    coord._get_smart_start_date("1", has_zones=True, has_export=True)
                )

            # Interior gap starts at now-9h (earlier than exp_last+1h = now-5h)
            assert start == now - timedelta(hours=9)
        finally:
            upd_mod.DataUpdateCoordinator = old_cls
            helpers_mod.entity_registry = old_er
            importlib.reload(coord_mod)
