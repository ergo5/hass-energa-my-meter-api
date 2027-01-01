"""Data updater shim for Energa My Meter.

Delegates reconciliation, DST deduplication, and quality guards to the
unified statistics pipeline in ``statistics.py`` (#46, #47).
"""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import get_price_for_key
from .statistics import PointQuality, QualityStore, reconcile_statistics_series

_LOGGER = logging.getLogger(__name__)


class EnergaDataUpdater:
    """Handle incremental and gap-reconciling statistics updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        pre_fetched_stats: dict | None = None,
        recent_stats: dict[str, list[dict]] | None = None,
        quality_store: QualityStore | None = None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self._pre_fetched_stats = pre_fetched_stats or {}
        self._recent_stats = recent_stats or {}
        self._quality_store = quality_store
        self.last_quality_updates: dict[int, str] = {}

    def gather_stats_for_sensor(
        self,
        meter_id: str,
        data_key: str,
        hourly_data: list[dict],
        entity_id: str,
    ) -> tuple[list, list]:
        """Reconcile hourly data into monotonic energy and cost statistics."""
        self.last_quality_updates = {}
        if not hourly_data:
            _LOGGER.debug("No hourly data for %s", entity_id)
            return [], []

        price = get_price_for_key(dict(self.entry.options), data_key, meter_id=meter_id)

        pre_fetched = self._pre_fetched_stats.get(entity_id)
        recent = list(self._recent_stats.get(entity_id) or [])
        anchor_sum = (
            float(pre_fetched["sum"])
            if pre_fetched and pre_fetched.get("sum") is not None
            else 0.0
        )

        # Include pre_fetched as baseline record when recent window is empty
        existing_records = recent if recent else ([pre_fetched] if pre_fetched else [])
        existing_qualities = (
            self._quality_store.get_series(entity_id)
            if self._quality_store is not None
            else {}
        )

        normalized_points = []
        for point in hourly_data:
            val = point.get("value")
            quality = point.get("quality")
            if not quality:
                if val is None:
                    quality = PointQuality.MISSING
                elif point.get("is_estimated"):
                    quality = PointQuality.ESTIMATED
                elif point.get("is_complete") is False:
                    quality = PointQuality.INCOMPLETE
                else:
                    quality = PointQuality.MEASURED
            normalized_points.append(
                {
                    "dt": point["dt"],
                    "value": val,
                    "quality": quality,
                }
            )

        energy_stats, cost_stats, quality_updates = reconcile_statistics_series(
            incoming_points=normalized_points,
            existing_records=existing_records,
            existing_qualities=existing_qualities,
            price=price,
            entity_id=entity_id,
            anchor_sum=anchor_sum,
        )
        self.last_quality_updates = quality_updates

        _LOGGER.info(
            "DataUpdater built %d energy stats, %d cost stats for %s (quality_updates=%d)",
            len(energy_stats),
            len(cost_stats),
            entity_id,
            len(quality_updates),
        )
        return energy_stats, cost_stats
