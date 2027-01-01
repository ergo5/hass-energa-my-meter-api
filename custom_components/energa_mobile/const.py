"""Constants for Energa My Meter integration."""

from zoneinfo import ZoneInfo

DOMAIN = "energa_mobile"
TIMEZONE = ZoneInfo("Europe/Warsaw")
MAX_HISTORY_DAYS = 365
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_DEVICE_TOKEN = "device_token"
CONF_IMPORT_PRICE = "import_price"  # PLN/kWh for consumption (single-zone G11)
CONF_EXPORT_PRICE = "export_price"  # PLN/kWh for production compensation
CONF_IMPORT_PRICE_1 = "import_price_1"  # PLN/kWh zone 1 / peak (G12w)
CONF_IMPORT_PRICE_2 = "import_price_2"  # PLN/kWh zone 2 / off-peak (G12w)
CONF_PROSUMER_COEFFICIENT = "prosumer_coefficient"  # Net billing coefficient (0.0-1.0)
CONF_BALANCE_BASELINE_IMPORT = "balance_baseline_import"  # Meter import reading at period start (kWh)
CONF_BALANCE_BASELINE_EXPORT = "balance_baseline_export"  # Meter export reading at period start (kWh)

# Default prices (PLN/kWh) - G12w tariff from 2026-01-01
DEFAULT_IMPORT_PRICE = 1.188
DEFAULT_IMPORT_PRICE_1 = 1.2453  # Zone 1 (peak)
DEFAULT_IMPORT_PRICE_2 = 0.5955  # Zone 2 (off-peak)
DEFAULT_EXPORT_PRICE = 0.95
DEFAULT_PROSUMER_COEFFICIENT = 0.8
DEFAULT_BALANCE_BASELINE = 0.0  # 0 = count from meter installation (lifetime)

# API endpoints
BASE_URL = "https://api-mojlicznik.energa-operator.pl/dp"
LOGIN_ENDPOINT = "/apihelper/UserLogin"
SESSION_ENDPOINT = "/apihelper/SessionStatus"
DATA_ENDPOINT = "/resources/user/data"
CHART_ENDPOINT = "/resources/mchart"

# API headers (iOS app user agent)
HEADERS = {
    "User-Agent": "Energa/3.1.2 (pl.energa-operator.mojlicznik; build:1; iOS 16.6.1) Alamofire/5.6.4",
    "Accept": "application/json",
    "Accept-Language": "pl-PL;q=1.0, en-PL;q=0.9",
    "Content-Type": "application/json",
}

# Spike guard: maximum plausible hourly energy consumption in kWh
MAX_HOURLY_KWH = 100

# Supported two-zone tariff prefixes (e.g. G12, G12W, G12R, G12N, G12AS, C12A, C12B)
TWO_ZONE_TARIFFS = ("G12", "G12W", "G12R", "G12N", "G12AS", "C12A", "C12B")


def is_two_zone_tariff(tariff: str | None) -> bool:
    """Return True if tariff name denotes a two-zone Energa tariff.

    Normalizes case and whitespace; matches exact codes or codes followed by
    a separator (space, hyphen, slash, underscore) so G11/G13 are excluded.
    """
    if not tariff:
        return False
    normalized = str(tariff).strip().upper()
    if normalized in TWO_ZONE_TARIFFS:
        return True
    for code in TWO_ZONE_TARIFFS:
        if any(normalized.startswith(code + sep) for sep in (" ", "-", "/", "_")):
            return True
    return False


def get_price_for_key(
    options: dict, data_key: str, meter_id: str | None = None
) -> float:
    """Get the configured price for a given data key.

    Supports per-meter pricing: if meter_id is provided, looks for
    meter-specific keys first (e.g. 'meter_30132815_import_price'),
    then falls back to global keys.
    """
    key_map = {
        "import": (CONF_IMPORT_PRICE, DEFAULT_IMPORT_PRICE),
        "import_1": (CONF_IMPORT_PRICE_1, DEFAULT_IMPORT_PRICE_1),
        "import_2": (CONF_IMPORT_PRICE_2, DEFAULT_IMPORT_PRICE_2),
        "export": (CONF_EXPORT_PRICE, DEFAULT_EXPORT_PRICE),
        "export_1": (CONF_EXPORT_PRICE, DEFAULT_EXPORT_PRICE),
        "export_2": (CONF_EXPORT_PRICE, DEFAULT_EXPORT_PRICE),
    }

    conf_key, default_val = key_map.get(
        data_key, (CONF_IMPORT_PRICE, DEFAULT_IMPORT_PRICE)
    )

    # Per-meter override: meter_{serial}_{key}
    if meter_id:
        meter_key = f"meter_{meter_id}_{conf_key}"
        if meter_key in options:
            return float(options[meter_key])

    return float(options.get(conf_key, default_val))


def filter_active_meters(meters: list[dict] | None, logger=None) -> list[dict]:
    """Select active meters from API meter list.

    Prefers meters with positive ``total_plus`` readings so inactive/archived
    PPEs on multi-meter accounts are excluded. If no meter has readings yet
    (e.g. a brand-new contract on day one), falls back to meters with OBIS
    objects or all returned meters so sensors are still created.
    """
    if not meters:
        return []

    active = [
        m
        for m in meters
        if m.get("total_plus") and float(m.get("total_plus", 0)) > 0
    ]

    if active:
        if logger is not None and len(active) < len(meters):
            for m in meters:
                if m not in active:
                    logger.warning(
                        "Energa: Skipping meter %s (PPE: %s) - no positive import reading yet (total_plus=%s)",
                        m.get("meter_serial") or m.get("meter_point_id"),
                        m.get("ppe", "Unknown"),
                        m.get("total_plus"),
                    )
        return active

    with_obis = [m for m in meters if m.get("obis_plus") or m.get("obis_minus")]
    fallback = with_obis if with_obis else list(meters)
    if logger is not None:
        logger.warning(
            "Energa: No meters have positive readings yet; creating sensors for %d meter(s) without initial readings",
            len(fallback),
        )
    return fallback
