"""Service registration and handlers for Energa My Meter."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall

from .api import EnergaAPI
from .const import DOMAIN, MAX_HISTORY_DAYS, TIMEZONE, filter_active_meters

_LOGGER = logging.getLogger(__name__)

SERVICE_FETCH_HISTORY = "fetch_history"

FETCH_HISTORY_SCHEMA = vol.Schema(
    {
        vol.Required("start_date"): str,
        vol.Optional("days", default=30): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=MAX_HISTORY_DAYS)
        ),
    }
)

ImportHistoryFn = Callable[
    [HomeAssistant, EnergaAPI, dict, datetime, int, ConfigEntry],
    Awaitable[None],
]


def async_register_services(
    hass: HomeAssistant,
    import_history_fn: ImportHistoryFn,
) -> None:
    """Register domain services if not already registered."""
    if hass.services.has_service(DOMAIN, SERVICE_FETCH_HISTORY) is True:
        return

    async def fetch_history_service(call: ServiceCall) -> None:
        """Service to manually fetch historical data for loaded entries."""
        start_date_str = call.data["start_date"]
        days = call.data.get("days", 30)

        try:
            parsed_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
            start_date = datetime(
                parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=TIMEZONE
            )
        except ValueError:
            _LOGGER.error(
                "Invalid date format: %s (expected YYYY-MM-DD)", start_date_str
            )
            persistent_notification.async_create(
                hass,
                f"Błędny format daty: {start_date_str}",
                title="Energa: Błąd",
                notification_id="energa_fetch_error",
            )
            return

        entries = [
            data
            for data in hass.data.get(DOMAIN, {}).values()
            if isinstance(data, dict) and "api" in data and "entry" in data
        ]
        if not entries:
            _LOGGER.warning("No loaded Energa entries available for fetch_history")
            return

        for entry_data in entries:
            api: EnergaAPI = entry_data["api"]
            entry: ConfigEntry = entry_data["entry"]

            # Get fresh meter data
            try:
                meters = await api.async_get_data(force_refresh=True)
            except Exception as err:
                _LOGGER.error("Failed to fetch meter data: %s", err)
                persistent_notification.async_create(
                    hass,
                    f"Nie można pobrać danych licznika: {err}",
                    title="Energa: Błąd",
                    notification_id="energa_fetch_error",
                )
                continue

            # Filter active meters
            active_meters = filter_active_meters(meters)
            if not active_meters:
                _LOGGER.warning("No active meters found")
                persistent_notification.async_create(
                    hass,
                    "Nie znaleziono aktywnych liczników",
                    title="Energa: Ostrzeżenie",
                    notification_id="energa_fetch_warning",
                )
                continue

            for meter in active_meters:
                await import_history_fn(hass, api, meter, start_date, days, entry)

    hass.services.async_register(
        DOMAIN,
        SERVICE_FETCH_HISTORY,
        fetch_history_service,
        schema=FETCH_HISTORY_SCHEMA,
    )


def async_unregister_services(hass: HomeAssistant) -> None:
    """Remove domain services when no config entries remain."""
    if not hass.data.get(DOMAIN):
        hass.services.async_remove(DOMAIN, SERVICE_FETCH_HISTORY)
