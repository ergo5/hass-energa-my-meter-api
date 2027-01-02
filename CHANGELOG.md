# Changelog

## v4.19.0 (2027-01-02)

### Features & Bug Fixes (#48A)
- **Versioned rate engine (`pricing.py`):** Offline date-range-aware tariff resolution per meter, direction (`import`/`export`), zone, and component (`energy`/`distribution`) with explicit precedence `MANUAL > LIVE_API > CATALOG > LEGACY`. Existing flat `entry.options` prices are preserved automatically as open-ended `LEGACY` fallback rates.
- **True incremental cost accumulation:** Replaced `running_energy_sum * current_price` in `statistics.py` and `data_updater.py` with independent `running_cost_sum += hourly_energy * rate_at(dt_utc)` anchored from the recorder's cost series (`*_cost`). Changing prices today preserves all prior historical costs (2 kWh @ 1 PLN + 3 kWh @ 2 PLN = 8 PLN, including across history repair and restarts).
- **Incomplete rate safety:** When no rate covers an hour, the cost point is skipped (marked incomplete in logs) instead of writing a misleading `0 PLN`.
- **Coordinator cost anchoring:** `EnergaCoordinator` now pre-fetches recent `*_cost` records in the same batched `statistics_during_period` executor query.

### Tests
- Added `#48A` tests in `tests/test_pr3_pricing.py` covering `2×1 + 3×2 = 8 PLN`, history repair, restart anchoring, export pricing, tariff/zone changes, DST transitions, manual override precedence, and incomplete rates.

## v4.18.2 (2027-01-01)

### Bug Fixes & Diagnostics (#46, #47)
- **Advance smart-fetch cursor past known `inactive_zone` hours:** `EnergaCoordinator._get_smart_start_date()` now uses `max(last_stat, latest_inactive_zone) + 1h` so holidays/weekends running entirely in zone 2 do not force zone 1 to re-fetch the previous day after midnight.
- **Avoid clearing `_meters_data` before `_fetch_all_meters()` completes:** Fixes transient `meter_count: 0` in diagnostics and preserves cached meter metadata if a refresh fails.
- **Track `login_count` and `auth_retry_count` in API metrics:** Measures real 401/403 re-login frequency to evaluate session persistence objectively (#46).

## v4.18.1 (2027-01-01)

### Bug Fixes (#46, #47)
- **Persist `inactive_zone` markers (`z`) in `QualityStore`:** Prevents false gap-healing loops on multi-zone meters (G12w) where inactive-zone hours intentionally have no fake `0.0` row in Recorder (caught live on Lab during `v4.18.0` verification). `detect_gaps_in_window()` now ignores known `INACTIVE_ZONE` hours while still allowing confirmed measurements to override them.

## v4.18.0 (2027-01-01)

### Bug Fixes & Refactoring (#46, #47)
- **Unified `statistics.py` pipeline:** Both manual `fetch_history` imports and automatic coordinator updates now share `reconcile_statistics_series()` (conservative DST duplicate merging, monotonic sum recalculation on gap healing and confirmed corrections, and idempotent no-op re-imports).
- **Real zero vs inactive zone vs missing vs estimate (#47):** `api.py` now preserves `est`, `cplt`, `0.0` (confirmed zero), `null` (`inactive_zone` / `missing`), and genuine `0.0` meter totals in `lastMeasurements` instead of coercing missing values to `0.0`.
- **Distinct fetch errors:** Added `EnergaChartFetchError` with `raise_on_error=True` for statistics fetches so HTTP/parse errors are retried instead of masquerading as empty days.
- **Per-series smart cursor & automatic gap/estimate healing:** `EnergaCoordinator` now inspects all active series (`import`/`export`), detects interior gaps within the last 72 hours in a single batched executor job, and persists compact hourly quality markers via HA `Store` (`QualityStore`, cleaned up in `async_remove_entry()`). Confirmed measurements are never overwritten by missing, incomplete, or estimated points.

### Tests
- Added comprehensive `#47` and reconciliation tests in `tests/test_pr2_statistics_quality.py`.

## v4.17.1 (2027-01-01)

### Performance (#46)
- **Avoid redundant synchronous refresh during HA setup:** Changed `async_add_entities(sensors, update_before_add=True)` to `update_before_add=False` in `sensor.py` so `CoordinatorEntity` does not trigger an extra 5-request coordinator refresh inside setup (startup drops from 10 → 5 requests and 3 → 2 refreshes on G12w).
- **Reuse today's raw `mainChart` within the same cycle:** `EnergaAPI.async_get_data()` now caches non-empty raw today `mainChart` payloads in a single-cycle dict (cleared on `force_refresh=True` and popped on consumption), and `async_get_hourly_statistics()` consumes them via `use_cache=True` for `target_date == today`. Regular hourly refreshes drop from 5 → 3 requests on G12w.

### Tests
- Added regression tests in `tests/test_v4171_perf.py`.

## v4.17.0 (2027-01-01)

### Refactoring & Diagnostics (#46)
- **Extracted `coordinator.py`:** Moved `EnergaCoordinator` out of `sensor.py` (re-exported from `sensor.py` for backwards compatibility) and added non-sensitive baseline refresh metrics (`refresh_count`, `initial_refresh_duration_ms`, `initial_refresh_requests`, `last_refresh_duration_ms`, `last_refresh_requests`).
- **Extracted `services.py`:** Moved `fetch_history` service registration and schema handling out of `__init__.py`; registration is now idempotent, iterates all loaded config entries instead of overwriting the previous handler, and unregisters only when the last entry unloads.
- **Added `diagnostics.py`:** Standard Home Assistant config entry diagnostics with redaction of credentials, tokens, PPE, addresses, meter names, serials (including `meter_{serial}_*` option keys), and meter point IDs. Exposes version, startup/API/coordinator metrics, meter capabilities, and hourly point counts.
- **API request metrics:** Added `get_metrics()` in `api.py` tracking `request_count` and `last_login_duration_ms` without exposing secrets.

### Docs
- **Updated `docs/ENERGA_API_REFERENCE.md`:** Documented live-verified `/resources/mchart` fields (`est`, `cplt`, `tarAvg`, `response.zones`, `tz`, `unit`, `precision`, `tariffName`) using synthetic examples only, plus observed export-vs-import lag and `0.0` vs `null` zone semantics (#46, #47).

### Tests
- Added 6 tests in `tests/test_pr1_modules.py` covering diagnostics redaction, API/coordinator metrics, multi-entry service handling, and invalid-date notifications (167 total passing).

## v4.16.5 (2027-01-01)

### Bug Fixes
- **Per-meter price lookup by serial:** `EnergaStatisticsSensor` and `EnergaPriceSensor` now resolve per-meter option keys using `meter_serial` (matching how `config_flow.py` saves `meter_{serial}_{key}`) instead of `meter_point_id`.
- **History import bounds & timezone safety:** Unified `_import_meter_history()` into a single pass across requested + extension days, clamped spans to `MAX_HISTORY_DAYS` (365), guarded future start dates, validated `days` in the `fetch_history` service schema, and centralized `TIMEZONE` (`Europe/Warsaw`) across modules (including `contract_date` parsing).

### Performance
- **Single chart fetch per OBIS in `async_get_data()`:** Halves daily chart requests for G12/G12w meters by fetching `mainChart` once per OBIS and splitting zones locally.
- **Batched recorder lookup in `EnergaCoordinator`:** `_fetch_last_stats_for_meter()` queries `get_last_statistics()` in a single executor job and `_get_smart_start_date()` reuses pre-fetched results.

### Tests
- Added 10 regression tests in `tests/test_optimizations_audit.py` (161 total passing).

## v4.16.4 (2026-12-29)

### Bug Fixes
- **#45 — Two-zone detection after switching from G11 to G12W:** Added `is_two_zone_tariff()` fallback in `api.py` (`_fetch_all_meters()`). When `lastMeasurements` is empty or incomplete, supported two-zone tariffs (`G12`, `G12W`, `G12R`, `G12N`, `G12AS`, `C12A`, `C12B`) are still detected as 2 zones, while missing meter totals remain `None` (`unknown`).
- **Docs — Energy Dashboard import cost tracking:** Updated `README.md` and `site/` to use total cost statistics (`stat_cost`: `Panel Energia ... Koszt`) instead of `entity_energy_price` (`Cena Poboru`), which stays at `0.00 PLN` for externally imported statistics.

### Performance & Metadata
- **#44 — 3x fewer hourly history requests on G12/G12w:** `async_get_history_hourly()` now fetches `mainChart` once per OBIS and splits zones locally (2 requests/day instead of 6).
- **#44 — Clean background refresh:** Switched startup background task in `sensor.py` to `async_request_refresh()`.
- **HA Marketplace (2026.11+):** Added `categories: ["energy.meters_monitoring"]` and `connectivity: ["cloud"]` to `manifest.json`.

### Tests
- Added 20 tests in `tests/test_issue_45_tariff_detection.py` and 1 test in `tests/test_issue_43_startup.py` (151 total passing).

## v4.16.3 (2026-12-27)

### 🐛 Bug Fixes
- **#43 — Non-blocking Home Assistant startup:** Initial `async_config_entry_first_refresh()` now fetches only current meter readings (`_fetch_hourly_stats = False`) instead of running the full multi-day hourly statistics backfill synchronously during startup (which could block HA boot for several minutes on G12w meters). Hourly statistics backfill now runs in the background via `entry.async_create_background_task()`.
- **Eliminated redundant API fetch on setup:** `sensor.async_setup_entry()` now reuses `coordinator.data` from the initial refresh (when available) instead of calling `api.async_get_data(force_refresh=False)` a second time.

### 🧪 Tests
- Added 3 regression tests in `tests/test_issue_43_startup.py` covering startup deferral, background refresh execution, and normal coordinator updates (130 total passing).

## v4.16.2 (2026-12-19)

### 🐛 Bug Fixes
- **#41 — Meters without initial readings (`total_plus <= 0` / `None`):** Added shared `filter_active_meters()` helper across `sensor.py`, `__init__.py`, and `config_flow.py`. When at least one meter has `total_plus > 0`, inactive meters are skipped with a `WARNING` log; when no meter has readings yet (e.g. a brand-new contract), sensors are still created using OBIS-capable meters or all returned meters.
- **Additional `null` guards in `api.py`:** Guarded `dealer`, `zone`, `obis`, and `zones` against explicit `null` values in Energa JSON responses.

## v4.16.1 (2026-12-11)

### 🐛 Bug Fixes
- **#41 / #42 — Guard against `null` lists in API responses:** Replaced `dict.get(key, [])` with `dict.get(key) or []` in `api.py` (`meterPoints`, `lastMeasurements`, `meterObjects`, and hourly chart keys). Prevents setup crash (`'NoneType' object is not iterable`) when the Energa API returns explicit `null` values (e.g., new contracts with no readings yet). Thanks to `@kbkawalec42-prog` for the report and PR!

### 🎨 Assets & Docs
- **#39 — Local brand assets:** Added `brand/icon.png`, `brand/icon@2x.png`, and `brand/logo.png` inside `custom_components/energa_mobile/brand/`.
- **README:** Added "Which Edition to Choose" section linking to the `lkusinski/hass-energa-my-meter-api-net` Pro fork.

## v4.15.2 (2026-07-15)

### 🐛 Bug Fixes
- **#34 — Cost always 0 PLN for G12w tariff:** The options form for configuring energy prices displayed only a single "import price" field (G11 mode) when `_has_multi_zone_meters()` returned `False` on first entry after HA restart (API data not yet loaded). This caused `import_price_1`/`import_price_2` keys to never be saved, resulting in cost statistics always being written as 0 PLN. Fixed by adding two additional detection paths: (1) a persistent `has_multi_zone` hint saved to options when prices are successfully configured, and (2) a check for the presence of an existing `import_price_1` key in options. The live API query remains as final fallback. Affects users with G12w tariff and no photovoltaics.

## v4.15.1 (2026-05-17)

### 🐛 Bug Fixes
- **#31 — `ConfigEntryNotReady` on Energa server outage:** When the Energa API returns `success=false` due to a temporary server outage (not invalid credentials), the integration now raises `ConfigEntryNotReady` (automatic retry) instead of `ConfigEntryAuthFailed` (permanent block requiring manual re-authentication). The fix checks whether the API error message contains auth-related keywords (`login`, `password`, `credentials`, `auth`). Plain `success=false` without an auth error is treated as a server issue.

## v4.13.0 (2026-03-30) - DST Hour Fix & Prosumer Balance Redesign

### 🐛 Bug Fixes
- **#26 — DST hour mapping:** On spring-forward days, Energa API returns 23 hourly points with correct Unix timestamps. Previous code used array indices as hour numbers, causing all hours after the 2→3 AM gap to shift by −1h and hour 23 data to be dropped. Fixed by using API-provided `tm` timestamps instead of index-based hour construction.

### ✨ New Features
- **#27 — Prosumer balance with configurable baselines:** Redesigned `Bilans Prosumencki` to use meter totals minus user-configured baselines instead of incomplete statistics sums. New formula: `(export − baseline_export) × coefficient − (import − baseline_import)`. New config options `Baseline Import/Export (kWh)` in Options → Prices. Default 0 = lifetime calculation (backward compatible).

### 🔧 Changes
- Removed complex `_get_stats_sums()` and entity_registry lookups from prosumer balance (~50 lines removed)
- Rich state attributes on balance sensor: full breakdown of meter, baseline, net, effective values
- Added `include_timestamps` mode to `_fetch_chart()` for timestamp-based hour mapping
- Added baseline field translations (strings.json, en.json, pl.json)

### 🧪 Tests
- **40 tests** (was 24): +16 DST tests (`test_dst.py`), +1 G11 Lab real-world test, +3 baseline tests
- New `TestDSTHourMapping` class: spring-forward (23h), fall-back (25h), normal day coverage

## v4.12.1 (2026-03-29) - Critical G12W Bug Fixes

### 🐛 Bug Fixes
- **Export price mapping (G12W):** `export_1`/`export_2` zones were incorrectly charged at **import price** (1.188 PLN/kWh) instead of export price (0.95 PLN/kWh). Fixed `get_price_for_key()` to explicitly map per-zone export keys.
- **Prosumer balance (G12W):** For multi-zone tariffs, export sum was always **0** because the code searched for a single `export` entity instead of summing `export_1` + `export_2`. Prosumer balance now correctly aggregates per-zone exports.
- **DST spring-forward crash:** During DST transition (e.g. March 29), local hours 02:00 and 03:00 both mapped to the same UTC hour after `as_utc()` conversion, causing duplicate `start_ts` entries. The recorder crashed with `StaleDataError`. Fixed by merging duplicate UTC timestamps in `build_statistics()`.
- **Token expired log noise:** Downgraded "Token expired" messages from WARNING to DEBUG across `api.py`, `sensor.py`, and `__init__.py` to reduce log clutter from normal API session rotation.

### 📝 Documentation
- Fixed cost sensor names in README: `Cost` → `Koszt` (import) / `Rekompensata` (export) to match actual code
- Fixed Troubleshooting section: removed stale `*_cost` entity_id references
- Fixed API Reference: `zones[]` was documented as a request parameter, but the integration reads per-zone data from the response array client-side
- Fixed API Reference response example: now shows multi-zone `zones` array
- Fixed CHANGELOG: corrected HACS PR reference (#5416 → #5727)

## v4.12.0 (2026-03-28) - Per-Zone Export Sensors

### ✨ New Features
- **Per-zone export sensors for G12W:** New sensors `Panel Energia Produkcja Strefa 1` and `Panel Energia Produkcja Strefa 2` for multi-zone tariffs (G12W, G12, G12AS, G12R). Export data is fetched from the chart API using the `zones[]` array, matching the import zone pattern.
- **Per-zone export statistics:** Chart data for export is now fetched per zone (zone_index=0/1), enabling proper per-zone per-hour energy tracking in HA's long-term statistics.

### 🔧 Changes
- Coordinator totals now include `export_1`/`export_2` for multi-zone meters.
- Pre-fetched statistics now cover `export_1`/`export_2` suffixes for smart fetch optimization.
- G11 (single-zone) meters continue to use a single `export` sensor (no behavior change).

### 🧪 Tests
- 53 tests (was 46). Added `TestChartZoneData` class with 6 tests based on real API data from G12W account.
- Updated sensor creation logic tests to verify per-zone export keys.


## v4.11.0 (2026-03-27) - Bug Fixes & Prosumer Balance

### 🐛 Bug Fixes
- **#25 — HTTP 403 loop:** After re-login on token expiry, retry request still used the old (expired) token because params were built before the retry loop. Fixed by moving params computation inside the loop.
- **#25 — Database executor warning:** Changed `hass.async_add_executor_job(get_last_statistics, ...)` to `recorder.get_instance(hass).async_add_executor_job()` — HA requires DB operations to go through the recorder's own executor pool.
- **#23 — "Unknown error" on login:** `AbortFlow` from `_abort_if_unique_id_configured()` was caught by the generic `except Exception` handler, showing "Unknown error" instead of "Already configured". Added explicit `AbortFlow` re-raise.
- **Prosumer balance sensor:** Removed incompatible `device_class=ENERGY` (balance can be negative, incompatible with `state_class=measurement`).
- **Duplicate attributes:** `EnergaProsumerBalanceSensor` had two `extra_state_attributes` definitions — the second (generic meter info) was overriding the first (prosumer balance breakdown).

### ✨ New Features
- **Prosumer Balance sensor:** `Bilans Prosumencki` — tracks net billing balance (export × coefficient − import) in kWh.
- **Prosumer coefficient:** Configurable via Options Flow (default 0.8 = 80%).
- **Per-meter pricing:** Support for meter-specific price overrides in Options Flow.

## v4.10.2 (2026-03-25) - Stale Device Cleanup
- Auto-remove stale devices after account change

## v4.10.1 (2026-03-25) - Meter Readings Fix
- Fix: auto-refresh meter total readings on every cycle (closes #20, #22)

## v4.10.0 (2026-03-24) - Per-Meter Pricing UI
- Per-meter pricing UI in config_flow with `_get_active_meters` helper

## v4.9.0 (2026-03-24) - Per-Meter Pricing Wiring
- Wire `meter_id` to `get_price_for_key` in all callers (3 files)

## v4.8.0 (2026-03-24) - Per-Meter Pricing Foundation
- Per-meter pricing support in `get_price_for_key` (backward compatible)

## v4.7.2 (2026-03-21) - Login Timeout
- Add 30s login timeout + session cleanup on error

## v4.7.1 (2026-03-20) - Spike Guard
- Prevent spike on partial import — extend to today for sum continuity
- Add spike guard to history import

## v4.7.0 (2026-03-20) - Options Flow Fixes
- Add `async_unload_entry` and update listener (closes #17, #19)
- API warning/error capture with persistent notifications

## v4.6.0 (2026-03-19) - Options Preservation
- Fix: Options flow now preserves prices (closes #18)

## v4.5.1 (2026-03-14) - Name Unification
- Rename integration to "Energa My Meter API (Mój Licznik API)"
- Update README for HACS Default, clean up .gitignore

## v4.5.0 (2026-03-08) - Session Resilience
- Session resilience — auto-recovery on closed session and token expiry
- Unified tariff documentation (G12/G12w/G12r)

## v4.4.1 (2026-02-21) - G12w Bugfixes & Code Cleanup

### 🐛 Bug Fixes
- **Statistics spike fix:** `_get_anchor()` was double-counting already-imported data, causing cumulative sum to grow exponentially each coordinator cycle
- **Zero-consumption hours:** `bool(0.0)` evaluates to `False` in Python — hours with 0 kWh were silently skipped. Fixed to `if hourly_value is not None and hourly_value >= 0:`
- **Negative deltas at boundary:** Backward-from-meter_total calculation created negative deltas at the boundary between `fetch_history` and coordinator data
- **Negative sums for new zones:** Backward calculation caused negative sums for newly activated tariff zones (e.g., G12w zone 2 started at -12.886 kWh)
- **Clear stats now includes costs:** `async_clear_statistics()` was missing `_cost` statistic IDs, leaving orphaned cost data

### 🔧 Code Quality
- **Forward-from-zero calculation:** Replaced backward anchor-based calculation with forward-from-zero approach — guarantees monotonically increasing, non-negative sums
- **Deduplicated price logic:** Extracted `get_price_for_key()` helper in `const.py`, replacing identical code in 3 files
- **Rate limiting:** Added 0.3s delay between API requests in coordinator path to prevent throttling
- **Spike guard constant:** Replaced hardcoded `100` with `MAX_HOURLY_KWH` constant, added warning log
- **Dead code cleanup:** Removed unused `resolve_entity_id()`, `_tz`, `UTC` constant, anchor parameters

> **Note:** Forward-from-zero produces identical Energy Dashboard results (HA uses sum differences). No user action required after update.

## v4.4.0 (2026-02-19) - G12w Multi-Zone Tariff Support

### ✨ New Features
- **G12w multi-zone tariff support:** Automatic detection and separate tracking of peak (zone 1) and off-peak (zone 2) consumption
- **Zone-specific pricing:** Configurable prices per zone via Options Flow
- **New sensors for G12w:** `Panel Energia Strefa 1`, `Panel Energia Strefa 2` with corresponding cost sensors
- **Zone-aware history import:** Downloads and imports zone-specific hourly data

### 🔧 Changes
- Options Flow dynamically shows zone-specific or single price fields based on detected meter type
- `clear_stats` extended to include zone-specific statistic IDs

## v4.3.10 (2026-02-13) - Negative Cost Fix

- Fixed: Negative cost values appearing in Energy Dashboard
- Root cause: Cost statistics not being cleared/recalculated when energy statistics were updated
- Affects: Users who previously ran history import and saw negative PLN values

## v4.3.9 (2026-02-11) - Hour Offset Fix

- Fixed: Hourly statistics were shifted +1 hour compared to Energa app
- API index 0 = 00:00-01:00, was incorrectly mapped to 01:00 (now correctly maps to 00:00)
- Affects: Energy Dashboard hourly bars, Panel Energia statistics
- After update: clear statistics and reimport history (30 days) for correct alignment

## v4.3.8 (2026-02-11) - Session Isolation Fix

- Fixed: Use dedicated HTTP session instead of shared HA session
- Prevents `cookie_jar.clear()` from affecting other integrations
- Session properly closed on entry unload and HA shutdown

## v4.3.7 (2026-02-10) - HACS Validation Fix

- Fixed: Removed extra keys from `hacs.json` (only `name`, `render_readme`, `country` allowed)
- Version bump for clean release tag

## v4.3.6 (2026-02-06) - HACS Compliance Release

- Documentation: Native API emphasis in README, English API reference
- Security: Removed sensitive keys and credentials from repository
- Branding: Updated logo and icon to Energa | GRUPA ORLEN identity
- Submitted to HACS default repository (PR #5727 — merged 2026-03-12)

## v4.3.5 (2026-01-28) - Energy Dashboard Spike Fix

- Synced LAB-verified code to fix remaining Energy Dashboard spikes
- Validated on both prosumer and consumer accounts

## v4.3.4 (2026-01-27) - StatisticsBuilder

- Added `StatisticsBuilder` class for incremental sum calculation
- Prevents negative statistics spikes caused by backup/restore cycles
- Anchor-based backward calculation from current meter reading

## v4.3.3 (2026-01-26) - Negative Statistics Fix

- Resolved negative statistics appearing in Energy Dashboard
- Root cause: sum resets after HA backup restoration
- Statistics now rebuild cleanly from meter totals

## v4.2.4 (2026-01-25) - Entity ID Pattern Fix

- Corrected `entity_id` pattern in history import to match PROD sensors
- Changed from `energa_zuzycie` to `panel_energia_zuzycie` pattern

## v4.2.3 (2025-12-28) - State Class Restoration

- Restored `state_class` for Energy Dashboard compatibility

## v4.2.2 (2025-12-28) - Entity Filter Fix

- Corrected entity_id filter to match `panel_energia_` pattern
- Removed incorrect `_stats` requirement from clear_stats filter

## v4.2.1 (2025-12-27) - Statistics Initialization

- Simplified statistics fix with forward calculation in `build_statistics`
- Removed `state_class` from Panel Energia sensors to prevent UNIQUE constraint errors
- Accepted history catch-up spike as expected behavior on first import

---

## v4.2.0 (2025-12-27) - Cost Statistics Fixes & Documentation

> **Note:** This is a **minor release** after v4.1.0, including critical bugfixes and comprehensive documentation improvements.

### 🐛 Critical Bug Fixes

#### 1. NULL Timestamps in Cost Statistics

**Problem:** Cost statistics were being imported to the database but with NULL `start_ts` timestamps, 
making them invisible in the Energy Dashboard (0.00 zł displayed for all periods).

**Root Cause:**

The issue was caused by incorrect creation of `StatisticData` objects in the `build_statistics()` function:

```python
# WRONG - Constructor syntax creates object, not TypedDict
StatisticData(start=datetime_obj, sum=value, state=value)

# CORRECT - Plain dict, as expected by Home Assistant's internal API
{"start": datetime_obj, "sum": value, "state": value}
```

Home Assistant's `StatisticData` is defined as a `TypedDict` (in `homeassistant/components/recorder/models/statistics.py`).
When called as a constructor like `StatisticData(...)`, Python does NOT create a dict - it creates a TypedDict 
type hint object. The internal HA code in `db_schema.py` uses `stats["start"].timestamp()` to convert the 
datetime to a Unix timestamp. When `stats` is not a proper dict, this access fails silently and `start_ts` 
becomes NULL.

**Solution:**
- Changed from `StatisticData(...)` constructor to plain dict `{...}` format
- Added `homeassistant.util.dt` import for proper timezone handling
- Used `dt_util.as_utc()` for UTC timezone conversion

#### 2. Incorrect Meter ID in Entity Names

**Problem:** Historical statistics were imported under wrong sensor names (e.g. `sensor.energa_123456_*` 
stead of `sensor.energa_12345678_*`), causing Energy Dashboard to show only partial data.

**Root Cause:**

The `_import_meter_history()` function was using `meter["meter_point_id"]` for building entity IDs:

```python
# WRONG - meter_point_id is API-internal identifier (e.g. 123456)
meter_id = meter["meter_point_id"]
entity_id = f"sensor.energa_{meter_id}_energa_zuzycie"
```

Two identifiers exist in meter data:
- `meter_point_id` (e.g. 123456) - API-internal identifier for communication
- `meter_serial` (e.g. 12345678) - Real meter number visible to user

**Solution:**
- Separated the two identifiers:
  - `meter_point_id` - used only for API calls (`async_get_history_hourly()`)
  - `meter_serial` - used for building user-facing entity IDs
- This matches the original v4.0.2 logic

### 🔧 Additional Fixes
- Fixed Energy Dashboard entity references (removed incorrect `_2` suffix from cost sensor names)
- Updated dictionary access pattern from attribute notation (`.start`, `.state`) to key notation (`["start"]`, `["state"]`)
- Added token expiry handling in Options Flow history import
- Renamed "Reimportuj Statystyki" button to "Wyczyść Statystyki Panelu Energia" for clarity

### 📝 Files Modified
- `__init__.py` - Fixed StatisticData creation, timezone handling, and meter ID usage
- `config_flow.py` - Added token expiry handling, renamed clear_stats button
- `translations/pl.json` - Updated Polish translations
- `translations/en.json` - Added missing English translations

---

## v4.0.2 (2025-12-22) - STABLE RELEASE

**This is a complete rewrite of the integration (Clean Rebuild).**

### 🚀 Key Changes
*   **Architecture:** Simplified sensor logic. Split into "Live Sensors" (for viewing current data) and "Statistics Sensors" (invisible, strictly for Energy Dashboard).
*   **Statistics Repair:** Implemented "Anchor-Based Backward Calculation". Statistics are now calculated by taking the *current* meter reading and subtracting hourly values backwards. This guarantees that **cumulative sums in Home Assistant always match the physical meter reading**, eliminating "negative spikes" and data corruption.
*   **Self-Healing:** The "Download History" (Pobierz Historię) tool now acts as a **repair mechanism**. If your Energy Dashboard shows incorrect spikes, running "Download History" will overwrite the bad data with correctly calculated statistics.

### ✨ New Features
*   **6 Sensors:** 
    *   `Import Total` & `Export Total` (Live readings)
    *   `Daily Import` & `Daily Export` (Live daily counters)
    *   `Panel Energia Import` & `Panel Energia Export` (Invisible, for Dashboard only)
*   **Options Flow:** Configure credentials and run history import directly from Integration Settings.

### 🐛 Bug Fixes
*   Fixed critical bug where `api.py` was generating cumulative sums starting from 0, causing massive spikes when compared to lifetime totals.
*   Fixed `AwesomeVersion` comparison error.
*   Fixed "Unknown" state for live sensors by adding proper `SensorEntity` inheritance.

### 🧹 Cleanup
*   Removed all beta simulation scripts and legacy debug tools.
*   Removed complex "source switching" logic - v4.0 uses a single, robust source of truth.

---

## v3.x Legacy
*   Archived. Please upgrade to v4.0.2 and run "Download History" to clean up your database.
