"""API interface for Energa My Meter."""

import asyncio
import logging
import time
from datetime import datetime
from typing import Any

import aiohttp

from .const import (
    BASE_URL,
    CHART_ENDPOINT,
    DATA_ENDPOINT,
    HEADERS,
    LOGIN_ENDPOINT,
    MAX_HISTORY_DAYS,
    SESSION_ENDPOINT,
    TIMEZONE,
    is_two_zone_tariff,
)

_LOGGER = logging.getLogger(__name__)


class EnergaAuthError(Exception):
    pass


class EnergaConnectionError(Exception):
    pass


class EnergaTokenExpiredError(Exception):
    pass


class EnergaChartFetchError(EnergaConnectionError):
    """Raised when fetching mainChart fails (distinct from genuine empty data)."""


class EnergaAPI:
    def __init__(
        self,
        username,
        password,
        device_token: str,
        session: aiohttp.ClientSession,
        create_session_fn=None,
    ):
        self._username = username
        self._password = password
        self._device_token = device_token  # Unique per-installation token
        self._session = session
        self._create_session_fn = create_session_fn or (lambda: aiohttp.ClientSession())
        self._token = None  # Server-returned token (may be empty in newer API)
        self._meters_data = []
        self._hass = None  # Reference to HA instance for statistics queries
        self._api_warning = None  # Last non-null warning from API
        self._api_error = None  # Last non-null error from API
        self._request_count: int = 0
        self._last_login_duration_ms: float | None = None
        self._login_count: int = 0
        self._auth_retry_count: int = 0
        # Single-cycle cache for raw today mainChart payloads:
        # {(str(meter_point_id), obis, ts_ms): raw_list}
        self._chart_cache: dict[tuple[str, str, int], list] = {}

    def get_metrics(self) -> dict[str, Any]:
        """Return non-sensitive API client metrics."""
        return {
            "request_count": self._request_count,
            "login_count": self._login_count,
            "auth_retry_count": self._auth_retry_count,
            "last_login_duration_ms": self._last_login_duration_ms,
            "meter_count": len(self._meters_data),
            "has_token": bool(self._token),
            "session_closed": bool(getattr(self._session, "closed", False)),
        }

    def set_hass(self, hass):
        """Set Home Assistant instance reference for database queries."""
        self._hass = hass

    def has_multi_zone_meters(self) -> bool:
        """Check if any meter uses a multi-zone tariff (e.g. G12w)."""
        return any(m.get("zone_count", 1) > 1 for m in self._meters_data)

    async def async_login(self) -> bool:
        login_start = time.monotonic()
        try:
            # Clear old cookies/session state before re-login
            self._session.cookie_jar.clear()
            self._token = None
            _LOGGER.debug("Cleared session cookies, attempting fresh login")

            await self._api_get(SESSION_ENDPOINT)
            # Use persistent device token from config (generated during installation)
            params = {
                "clientOS": "ios",
                "notifyService": "APNs",
                "username": self._username,
                "password": self._password,
                "token": self._device_token,
            }
            self._request_count += 1
            async with self._session.get(
                f"{BASE_URL}{LOGIN_ENDPOINT}", headers=HEADERS, params=params
            ) as resp:
                if resp.status != 200:
                    raise EnergaConnectionError(f"Login HTTP {resp.status}")
                try:
                    data = await resp.json()
                except (ValueError, TypeError, aiohttp.ContentTypeError):
                    raise EnergaConnectionError("Invalid JSON")
                if not data.get("success"):
                    error_msg = str(data.get("error") or data.get("message") or "")
                    if error_msg and any(
                        kw in error_msg.lower() for kw in (
                            "login", "password", "username", "credentials", "auth",
                        )
                    ):
                        raise EnergaAuthError(
                            f"Invalid credentials (API: {error_msg})"
                        )
                    raise EnergaConnectionError(
                        "API returned success=False (possible server outage)"
                    )

                # Token might be missing in newer API versions; session cookies are sufficient
                self._token = data.get("token") or (data.get("response") or {}).get(
                    "token"
                )
                self._login_count += 1
                self._last_login_duration_ms = round(
                    (time.monotonic() - login_start) * 1000, 1
                )
                _LOGGER.info(
                    "Login successful in %.1f ms. Token received: %s, Cookies: %d",
                    self._last_login_duration_ms,
                    bool(self._token),
                    len(self._session.cookie_jar),
                )
                return True
        except aiohttp.ClientError as err:
            _LOGGER.error("Login network error: %s", err)
            raise EnergaConnectionError from err

    async def async_get_data(self, force_refresh: bool = False) -> list[dict]:
        if force_refresh:
            self._chart_cache.clear()
            # Keep previous _meters_data intact until fetch succeeds (avoids
            # meter_count=0 races in diagnostics and preserves state on transient errors).
            meters = await self._fetch_all_meters()
            self._meters_data = meters
        elif not self._meters_data:
            self._meters_data = await self._fetch_all_meters()

        tz = TIMEZONE
        # Construct midnight using datetime constructor (not .replace())
        # to correctly resolve UTC offset on DST transition days (#26)
        today = datetime.now(tz).date()
        ts = int(
            datetime(today.year, today.month, today.day, 0, 0, 0,
                     tzinfo=tz).timestamp() * 1000
        )

        updated_meters = []
        for meter in self._meters_data:
            m_data = meter.copy()
            mp_key = str(m_data["meter_point_id"])
            if m_data.get("obis_plus"):
                # Fetch once per OBIS and split zones locally (#44-style: 2 calls instead of 4 on G12w)
                raw_plus = await self._fetch_chart_raw(
                    m_data["meter_point_id"], m_data["obis_plus"], ts
                )
                if raw_plus:
                    self._chart_cache[(mp_key, m_data["obis_plus"], ts)] = raw_plus
                vals = self._extract_chart_points_with_metadata(
                    raw_plus, zone_index=None
                )
                numeric_vals = [pt["value"] for pt in vals if pt["value"] is not None]
                m_data["daily_pobor"] = sum(numeric_vals) if numeric_vals else None

                # Extract per-zone daily consumption for G12w (None when no readings)
                if m_data.get("zone_count", 1) > 1:
                    vals_1 = self._extract_chart_points_with_metadata(
                        raw_plus, zone_index=0
                    )
                    vals_2 = self._extract_chart_points_with_metadata(
                        raw_plus, zone_index=1
                    )
                    num_1 = [pt["value"] for pt in vals_1 if pt["value"] is not None]
                    num_2 = [pt["value"] for pt in vals_2 if pt["value"] is not None]
                    m_data["daily_pobor_1"] = sum(num_1) if num_1 else None
                    m_data["daily_pobor_2"] = sum(num_2) if num_2 else None

            if m_data.get("obis_minus"):
                raw_minus = await self._fetch_chart_raw(
                    m_data["meter_point_id"], m_data["obis_minus"], ts
                )
                if raw_minus:
                    self._chart_cache[(mp_key, m_data["obis_minus"], ts)] = raw_minus
                vals = self._extract_chart_points_with_metadata(
                    raw_minus, zone_index=None
                )
                numeric_vals = [pt["value"] for pt in vals if pt["value"] is not None]
                m_data["daily_produkcja"] = sum(numeric_vals) if numeric_vals else None

            _LOGGER.debug(
                "Energa Meter [%s]: Total(+)=%s, Total(-)=%s, Daily(+)=%s, Daily(-)=%s",
                m_data.get("meter_serial"),
                m_data.get("total_plus"),
                m_data.get("total_minus"),
                m_data.get("daily_pobor"),
                m_data.get("daily_produkcja"),
            )
            updated_meters.append(m_data)
        self._meters_data = updated_meters
        return updated_meters

    async def async_get_history_hourly(
        self,
        meter_point_id,
        date: datetime,
        include_timestamps: bool = False,
        use_cache: bool = False,
        include_metadata: bool = False,
        raise_on_error: bool = False,
    ):
        meter = next(
            (m for m in self._meters_data if m["meter_point_id"] == meter_point_id),
            None,
        )
        if not meter:
            await self.async_get_data()
            meter = next(
                (m for m in self._meters_data if m["meter_point_id"] == meter_point_id),
                None,
            )
            if not meter:
                return {"import": [], "export": []}

        # Construct midnight using datetime constructor (not .replace())
        # to correctly resolve UTC offset on DST transition days (#26).
        tz = TIMEZONE
        day = date.date() if hasattr(date, 'date') else date
        ts = int(
            datetime(day.year, day.month, day.day, 0, 0, 0,
                     tzinfo=tz).timestamp() * 1000
        )

        result = {"import": [], "export": []}
        has_zones = meter.get("zone_count", 1) > 1
        mp_key = str(meter["meter_point_id"])

        async def _get_chart(obis: str) -> list:
            if use_cache:
                cached = self._chart_cache.pop((mp_key, obis, ts), None)
                if cached is not None:
                    _LOGGER.debug(
                        "Reusing cached mainChart for %s (%s, ts=%s)",
                        mp_key,
                        obis,
                        ts,
                    )
                    return cached
            return await self._fetch_chart_raw(
                meter["meter_point_id"], obis, ts, raise_on_error=raise_on_error
            )

        def _extract(raw: list, zone_index: int | None) -> list:
            if include_metadata:
                return self._extract_chart_points_with_metadata(
                    raw, zone_index=zone_index
                )
            return self._extract_chart_points(
                raw, zone_index=zone_index, include_timestamps=include_timestamps
            )

        if meter.get("obis_plus"):
            # Fetch once per OBIS and split zones locally (#44: 3x fewer requests on G12w)
            raw_import = await _get_chart(meter["obis_plus"])
            result["import"] = _extract(raw_import, zone_index=None)
            if has_zones:
                result["import_1"] = _extract(raw_import, zone_index=0)
                result["import_2"] = _extract(raw_import, zone_index=1)
        if meter.get("obis_minus"):
            raw_export = await _get_chart(meter["obis_minus"])
            result["export"] = _extract(raw_export, zone_index=None)
            if has_zones:
                result["export_1"] = _extract(raw_export, zone_index=0)
                result["export_2"] = _extract(raw_export, zone_index=1)

        _LOGGER.debug(
            "History %s (ts=%s): Import=%d pts, Export=%d pts",
            date.date(),
            ts,
            len(result["import"]),
            len(result["export"]),
        )

        return result

    async def async_get_hourly_statistics(
        self,
        meter_point_id: str,
        start_date: datetime = None,
        include_metadata: bool = False,
    ):
        """Fetch hourly data from start_date to now (smart fetch).

        Returns:
            dict with keys like "import", "import_1", "import_2", "export"
            containing lists of: {"start": datetime, "state": float}
            (or with quality/est/cplt fields when include_metadata=True).
        """
        from datetime import timedelta

        tz = TIMEZONE
        now = datetime.now(tz)

        # Default: 30 days ago if no start_date provided
        if start_date is None:
            start_date = now - timedelta(days=30)

        # Ensure start_date is timezone-aware
        if start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=tz)

        # Get current meter data
        meter = next(
            (m for m in self._meters_data if m["meter_point_id"] == meter_point_id),
            None,
        )
        if not meter:
            _LOGGER.warning("Meter %s not found for statistics", meter_point_id)
            return {"import": [], "export": []}

        has_zones = meter.get("zone_count", 1) > 1

        # Calculate how many days to fetch
        days_to_fetch = (now.date() - start_date.date()).days + 1
        days_to_fetch = max(1, min(days_to_fetch, MAX_HISTORY_DAYS))  # Cap at 365 days

        _LOGGER.debug(
            "Smart fetch for %s: from %s (%d days, zones=%s)",
            meter_point_id,
            start_date.date(),
            days_to_fetch,
            has_zones,
        )

        # Collect hourly data points
        keys = ["import", "export"]
        if has_zones:
            keys.extend(["import_1", "import_2", "export_1", "export_2"])
        all_points = {k: [] for k in keys}

        for day_offset in range(days_to_fetch):
            target_date = start_date + timedelta(days=day_offset)

            # Skip future dates
            if target_date.date() > now.date():
                break

            if day_offset > 0:
                await asyncio.sleep(0.3)

            use_cache = target_date.date() == now.date()
            try:
                if include_metadata:
                    day_data = await self.async_get_history_hourly(
                        meter_point_id,
                        target_date,
                        include_timestamps=True,
                        use_cache=use_cache,
                        include_metadata=True,
                        raise_on_error=True,
                    )
                elif use_cache:
                    day_data = await self.async_get_history_hourly(
                        meter_point_id,
                        target_date,
                        include_timestamps=True,
                        use_cache=True,
                    )
                else:
                    day_data = await self.async_get_history_hourly(
                        meter_point_id, target_date, include_timestamps=True
                    )
            except EnergaTokenExpiredError:
                raise
            except EnergaChartFetchError as err:
                _LOGGER.warning(
                    "Chart fetch failed for %s on %s (will retry next cycle): %s",
                    meter_point_id,
                    target_date.date(),
                    err,
                )
                continue

            # Process each data key — use API-provided timestamps
            # instead of computing from array index (#26).
            # On DST spring-forward, the API returns 23 points (not 24)
            # with correct Unix timestamps for each hour.
            for key in keys:
                for item in day_data.get(key) or []:
                    if isinstance(item, dict) and "tm_ms" in item:
                        hourly_value = item.get("value")
                        tm_ms = item["tm_ms"]
                        quality = item.get("quality", "measured")
                        est = bool(item.get("est", False))
                        cplt = bool(item.get("cplt", True))
                    elif isinstance(item, (list, tuple)):
                        hourly_value, tm_ms = item
                        quality = "missing" if hourly_value is None else "measured"
                        est = False
                        cplt = True
                    else:
                        continue

                    hour_dt = datetime.fromtimestamp(tm_ms / 1000, tz=tz)
                    if hour_dt < start_date:
                        continue

                    if include_metadata:
                        # Preserve None / inactive_zone / estimated / incomplete for #47
                        if hourly_value is None or hourly_value >= 0:
                            all_points[key].append(
                                {
                                    "start": hour_dt,
                                    "state": hourly_value,
                                    "quality": quality,
                                    "is_estimated": est,
                                    "is_complete": cplt,
                                }
                            )
                    elif hourly_value is not None and hourly_value >= 0:
                        all_points[key].append(
                            {
                                "start": hour_dt,
                                "state": hourly_value,
                            }
                        )

        # Sort by time (oldest first)
        for key in keys:
            all_points[key].sort(key=lambda x: x["start"])

        _LOGGER.info(
            "Smart fetch for %s: %d import, %d export points (from %s)%s",
            meter_point_id,
            len(all_points["import"]),
            len(all_points["export"]),
            start_date.date(),
            (
                f", imp_z1={len(all_points.get('import_1', []))}"
                f", imp_z2={len(all_points.get('import_2', []))}"
                f", exp_z1={len(all_points.get('export_1', []))}"
                f", exp_z2={len(all_points.get('export_2', []))}"
            )
            if has_zones
            else "",
        )

        return all_points

    async def _fetch_all_meters(self):
        data = await self._api_get(DATA_ENDPOINT)
        if not data.get("response"):
            raise EnergaConnectionError("Empty response in fetch_all_meters")

        meters_found = []
        for mp in data["response"].get("meterPoints") or []:
            # 1) PPE code — nested agreementPoints are per-meter and reliable
            nested_ag = mp.get("agreementPoints") or []
            ppe = next(
                (a.get("code") for a in nested_ag if a.get("code")),
                None,
            )

            # 2) Match top-level agreementPoint by PPE code (#36: NOT by id)
            agreement_points = data["response"].get("agreementPoints") or []
            ag = next(
                (a for a in agreement_points if a.get("code") and a.get("code") == ppe),
                {},
            )
            # Unambiguous fallback: a single agreement point belongs to this meter
            if not ag and len(agreement_points) == 1:
                ag = agreement_points[0]

            # 3) Resolve PPE from the matched agreement point if still unknown
            if not ppe:
                ppe = ag.get("code") or mp.get("ppe") or mp.get("dev") or "Unknown"

            serial = mp.get("dev") or mp.get("meterNumber") or "Unknown"

            # Address: from agreement, or use meter name as fallback
            address = ag.get("address")
            if not address and mp.get("name") and mp.get("name") != serial:
                address = mp.get("name")

            # Custom meter name from portal (#35)
            portal_name = mp.get("name")
            meter_name = (
                portal_name
                if portal_name and str(portal_name) != str(serial)
                else None
            )

            # Contract date from top-level agreement (dealer.start)
            c_date = None
            try:
                start_ts = (ag.get("dealer") or {}).get("start")
                if start_ts:
                    c_date = datetime.fromtimestamp(
                        int(start_ts) / 1000, tz=TIMEZONE
                    ).date()
            except (ValueError, TypeError, OSError):
                pass

            meter_obj = {
                "meter_point_id": mp.get("id"),
                "ppe": ppe,
                "meter_serial": serial,
                "meter_name": meter_name,
                "tariff": mp.get("tariff"),
                "address": address,
                "contract_date": c_date,
                "daily_pobor": None,
                "daily_produkcja": None,
                "total_plus": None,
                "total_minus": None,
                "total_plus_1": None,
                "total_plus_2": None,
                "total_minus_1": None,
                "total_minus_2": None,
                "obis_plus": None,
                "obis_minus": None,
                "zone_count": 1,
            }

            # Sum all A+ and A- zones; detect multi-zone tariffs (G12w)
            # Track presence separately so genuine 0.0 readings remain 0.0 (#47)
            total_plus_sum = 0.0
            total_minus_sum = 0.0
            saw_plus = False
            saw_minus = False
            zone_numbers_seen = set()
            for m in mp.get("lastMeasurements") or []:
                zone_name = m.get("zone") or ""
                raw_val = m.get("value")
                if raw_val is None:
                    continue
                value = float(raw_val)
                if "A+" in zone_name:
                    total_plus_sum += value
                    saw_plus = True
                    if "strefa 1" in zone_name:
                        meter_obj["total_plus_1"] = value
                        zone_numbers_seen.add(1)
                    elif "strefa 2" in zone_name:
                        meter_obj["total_plus_2"] = value
                        zone_numbers_seen.add(2)
                if "A-" in zone_name:
                    total_minus_sum += value
                    saw_minus = True
                    if "strefa 1" in zone_name:
                        meter_obj["total_minus_1"] = value
                    elif "strefa 2" in zone_name:
                        meter_obj["total_minus_2"] = value

            if saw_plus:
                meter_obj["total_plus"] = total_plus_sum
            if saw_minus:
                meter_obj["total_minus"] = total_minus_sum

            # Detect zone count from lastMeasurements, with fallback to tariff name (#45)
            if len(zone_numbers_seen) > 1:
                meter_obj["zone_count"] = len(zone_numbers_seen)
                _LOGGER.info(
                    "Meter %s: multi-zone tariff detected (%s), %d zones",
                    serial,
                    mp.get("tariff"),
                    meter_obj["zone_count"],
                )
            elif is_two_zone_tariff(mp.get("tariff")):
                meter_obj["zone_count"] = 2
                _LOGGER.info(
                    "Meter %s: multi-zone tariff detected from tariff name (%s, lastMeasurements zones=%s) -> 2 zones",
                    serial,
                    mp.get("tariff"),
                    sorted(zone_numbers_seen),
                )

            for obj in mp.get("meterObjects") or []:
                obis = obj.get("obis") or ""
                if obis.startswith("1-0:1.8.0"):
                    meter_obj["obis_plus"] = obis
                elif obis.startswith("1-0:2.8.0"):
                    meter_obj["obis_minus"] = obis
            meters_found.append(meter_obj)
        return meters_found

    @staticmethod
    def _extract_chart_points(
        main_chart: list,
        zone_index: int | None = None,
        include_timestamps: bool = False,
    ) -> list:
        """Extract values (or (value, tm_ms) tuples) from raw mainChart points."""
        results = []
        for p in main_chart or []:
            zones = p.get("zones") or []
            if zone_index is not None:
                val = zones[zone_index] if zone_index < len(zones) else None
                val = val or 0.0
            else:
                val = sum(z or 0.0 for z in zones)

            if include_timestamps:
                tm_ms = int(p.get("tm", 0))
                results.append((val, tm_ms))
            else:
                results.append(val)
        return results

    @staticmethod
    def _extract_chart_points_with_metadata(
        main_chart: list,
        zone_index: int | None = None,
    ) -> list[dict[str, Any]]:
        """Extract hourly points preserving real 0.0, null zones, est, and cplt (#47)."""
        results: list[dict[str, Any]] = []
        for p in main_chart or []:
            zones = p.get("zones") or []
            tm_ms = int(p.get("tm", 0))
            est = bool(p.get("est", False))
            cplt = bool(p.get("cplt", True))
            has_any_numeric = any(z is not None for z in zones)

            if zone_index is not None:
                raw_val = zones[zone_index] if zone_index < len(zones) else None
                if raw_val is None:
                    val = None
                    quality = "inactive_zone" if has_any_numeric else "missing"
                else:
                    val = float(raw_val)
                    if est:
                        quality = "estimated"
                    elif not cplt:
                        quality = "incomplete"
                    else:
                        quality = "measured"
            else:
                numeric = [float(z) for z in zones if z is not None]
                if not numeric:
                    val = None
                    quality = "missing"
                else:
                    val = sum(numeric)
                    if est:
                        quality = "estimated"
                    elif not cplt:
                        quality = "incomplete"
                    else:
                        quality = "measured"

            results.append(
                {
                    "value": val,
                    "tm_ms": tm_ms,
                    "quality": quality,
                    "est": est,
                    "cplt": cplt,
                }
            )
        return results

    async def _fetch_chart_raw(
        self,
        meter_id: str,
        obis: str,
        timestamp: int,
        raise_on_error: bool = False,
    ) -> list:
        """Fetch raw mainChart list once for a meter/OBIS/day."""
        params = {
            "meterPoint": meter_id,
            "type": "DAY",
            "meterObject": obis,
            "mainChartDate": str(timestamp),
        }
        # Only add token if it exists, otherwise rely on cookies
        if self._token:
            params["token"] = self._token
        try:
            data = await self._api_get(CHART_ENDPOINT, params=params)
            if not isinstance(data, dict) or not isinstance(data.get("response"), dict):
                raise ValueError("Malformed chart response")
            main_chart = data["response"].get("mainChart")
            return main_chart if isinstance(main_chart, list) else []
        except EnergaTokenExpiredError:
            raise  # Propagate to coordinator for re-login
        except Exception as e:
            _LOGGER.error("Error fetching chart for %s: %s", meter_id, e)
            if raise_on_error:
                raise EnergaChartFetchError(f"Error fetching chart for {meter_id}: {e}") from e
            return []

    async def _fetch_chart(
        self, meter_id: str, obis: str, timestamp: int,
        zone_index: int | None = None, include_timestamps: bool = False,
    ) -> list:
        """Fetch chart data for a meter.

        Args:
            meter_id: Meter point ID
            obis: OBIS code (e.g. 1-0:1.8.0*255)
            timestamp: Day timestamp in milliseconds
            zone_index: None=sum all zones, 0=zone 1, 1=zone 2
            include_timestamps: If True, return list of (value, tm_ms) tuples
                               instead of just values. Used for statistics
                               to correctly handle DST transitions (#26).
        """
        raw = await self._fetch_chart_raw(meter_id, obis, timestamp)
        return self._extract_chart_points(
            raw, zone_index=zone_index, include_timestamps=include_timestamps
        )

    async def _api_get(self, path, params=None):
        for attempt in range(2):
            # Recover from closed session
            if self._session.closed:
                _LOGGER.warning(
                    "Session closed (attempt %d), creating new session and re-logging in",
                    attempt + 1,
                )
                self._session = self._create_session_fn()
                await self.async_login()

            url = f"{BASE_URL}{path}"

            # Build params INSIDE the loop so that after re-login
            # the fresh token is used (fixes stale token on retry)
            final_params = params.copy() if params else {}
            if self._token and "token" not in final_params:
                final_params["token"] = self._token

            try:
                self._request_count += 1
                async with self._session.get(
                    url, headers=HEADERS, params=final_params
                ) as resp:
                    if resp.status in (401, 403):
                        if attempt == 0:
                            self._auth_retry_count += 1
                            _LOGGER.debug(
                                "Token expired (HTTP %d), re-logging in", resp.status
                            )
                            await self.async_login()
                            continue
                        raise EnergaTokenExpiredError(
                            f"API returned {resp.status} for {url}"
                        )
                    resp.raise_for_status()
                    data = await resp.json()

                    # Capture API warnings/errors for HA notifications
                    api_warning = data.get("warning") if isinstance(data, dict) else None
                    api_error = data.get("error") if isinstance(data, dict) else None
                    if api_warning and api_warning != self._api_warning:
                        self._api_warning = api_warning
                        _LOGGER.warning("Energa API warning: %s", api_warning)
                        if self._hass:
                            from homeassistant.components import persistent_notification
                            persistent_notification.async_create(
                                self._hass,
                                str(api_warning),
                                title="Energa: Komunikat",
                                notification_id="energa_api_warning",
                            )
                    if api_error and api_error != self._api_error:
                        self._api_error = api_error
                        _LOGGER.error("Energa API error: %s", api_error)
                        if self._hass:
                            from homeassistant.components import persistent_notification
                            persistent_notification.async_create(
                                self._hass,
                                str(api_error),
                                title="Energa: Błąd API",
                                notification_id="energa_api_error",
                            )

                    return data
            except (aiohttp.ClientError, RuntimeError) as err:
                if attempt == 0 and (
                    self._session.closed or "Session is closed" in str(err)
                ):
                    _LOGGER.warning("Request failed (session issue: %s), retrying", err)
                    continue
                raise EnergaConnectionError(str(err)) from err
        # Should not reach here, but safety net
        raise EnergaConnectionError("Max retries exceeded in _api_get")
