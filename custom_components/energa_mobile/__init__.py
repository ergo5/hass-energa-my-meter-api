"""Energa My Meter integration.

Architecture:
- coordinator.py: polling, smart multi-series cursor, baseline metrics
- statistics.py: unified manual/auto import, quality guards, gap healing
- services.py: fetch_history service registration and cleanup
- diagnostics.py: redacted diagnostics and performance telemetry
"""

import asyncio
import logging
import secrets
import time
from datetime import datetime

import aiohttp
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .api import (
    EnergaAPI,
    EnergaAuthError,
    EnergaConnectionError,
    EnergaTokenExpiredError,
)
from .const import (
    CONF_DEVICE_TOKEN,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
)
from .services import async_register_services, async_unregister_services
from .statistics import QualityStore, async_import_meter_history

_LOGGER = logging.getLogger(__name__)
PLATFORMS = ["sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Energa My Meter from config entry."""
    setup_start = time.monotonic()

    # Use dedicated session to avoid clearing cookies on the shared HA session
    session = aiohttp.ClientSession()

    # Get device token from config (may not exist in old installations)
    device_token = entry.data.get(CONF_DEVICE_TOKEN) or secrets.token_hex(32)
    api = EnergaAPI(
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        device_token,
        session,
        create_session_fn=lambda: aiohttp.ClientSession(),
    )

    # Login to API (with timeout to prevent blocking HA startup)
    login_start = time.monotonic()
    try:
        await asyncio.wait_for(api.async_login(), timeout=30)
    except asyncio.TimeoutError:
        _LOGGER.warning("Login timed out after 30s — Energa API may be down")
        await session.close()
        raise ConfigEntryNotReady("Login timeout — API nie odpowiada") from None
    except EnergaAuthError as err:
        await session.close()
        raise ConfigEntryAuthFailed(err) from err
    except EnergaTokenExpiredError:
        _LOGGER.debug("Token expired during setup, retrying login")
        try:
            await asyncio.wait_for(api.async_login(), timeout=30)
        except asyncio.TimeoutError:
            await session.close()
            raise ConfigEntryNotReady("Login retry timeout") from None
        except EnergaAuthError as err:
            await session.close()
            raise ConfigEntryAuthFailed(err) from err
        except EnergaConnectionError as err:
            await session.close()
            raise ConfigEntryNotReady(err) from err
    except EnergaConnectionError as err:
        await session.close()
        raise ConfigEntryNotReady(err) from err
    login_duration_ms = round((time.monotonic() - login_start) * 1000, 1)

    # Store API instance, quality store, and baseline startup metrics
    hass.data.setdefault(DOMAIN, {})
    startup_metrics: dict[str, float | int | None] = {
        "login_duration_ms": login_duration_ms,
        "setup_duration_ms": None,
        "setup_requests": 0,
    }
    quality_store = QualityStore(hass, entry.entry_id)
    hass.data[DOMAIN][entry.entry_id] = {
        "api": api,
        "session": session,
        "entry": entry,
        "metrics": startup_metrics,
        "quality_store": quality_store,
    }

    # Close session when HA shuts down
    async def _close_session(_event):
        await session.close()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_CLOSE, _close_session)
    )

    # Set hass reference for statistics queries
    api.set_hass(hass)

    # Set up platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    startup_metrics["setup_duration_ms"] = round(
        (time.monotonic() - setup_start) * 1000, 1
    )
    get_api_metrics = getattr(api, "get_metrics", None)
    if callable(get_api_metrics):
        api_metrics = get_api_metrics()
        if isinstance(api_metrics, dict) and isinstance(
            api_metrics.get("request_count"), (int, float)
        ):
            startup_metrics["setup_requests"] = int(api_metrics["request_count"])
    _LOGGER.debug(
        "Energa setup completed in %.1f ms (login=%.1f ms, requests=%s)",
        startup_metrics["setup_duration_ms"],
        login_duration_ms,
        startup_metrics["setup_requests"],
    )

    # Register domain services (idempotent across multiple entries)
    async_register_services(hass, _import_meter_history)

    # Reload integration when options change (e.g. prices updated)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        entry_data = hass.data[DOMAIN].pop(entry.entry_id)
        if isinstance(entry_data, dict) and "session" in entry_data:
            await entry_data["session"].close()
        async_unregister_services(hass)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up persisted per-entry stores when a config entry is deleted."""
    await QualityStore(hass, entry.entry_id).async_remove()


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload integration when options are updated."""
    _LOGGER.debug("Options updated, reloading: %s", list(entry.options.keys()))
    await hass.config_entries.async_reload(entry.entry_id)


async def _import_meter_history(
    hass: HomeAssistant,
    api: EnergaAPI,
    meter: dict,
    start_date: datetime,
    days: int,
    entry: ConfigEntry,
) -> None:
    """Delegate manual history import to the unified statistics pipeline."""
    await async_import_meter_history(
        hass=hass,
        api=api,
        meter=meter,
        start_date=start_date,
        days=days,
        entry=entry,
        import_fn=async_import_statistics,
    )
