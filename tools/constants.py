"""Fixed lists and thresholds shared by the data generator and the signal tools."""

# Countries treated as high risk (FATF call-for-action and increased-monitoring style list).
# Fixed on purpose: the generator and tools.signals must agree on it.
HIGH_RISK_COUNTRIES = ("AF", "IR", "KP", "LY", "MM", "SO", "SS", "SY", "VE", "YE")

# Offshore centres that are NOT on the high-risk list. Used for round-trip counterparties.
OFFSHORE_COUNTRIES = ("PA", "CY", "VG", "KY", "HK", "MT")

# Cash reporting threshold (USD).
CASH_REPORTING_THRESHOLD = 10_000.00

# Signal thresholds. A signal is emitted only when its value reaches the threshold.
SUB_THRESHOLD_CASH_MIN = 8_000.00
SUB_THRESHOLD_CASH_MAX = 9_999.99
SUB_THRESHOLD_CASH_DAYS = 14
SUB_THRESHOLD_CASH_COUNT = 3

ROUND_AMOUNT_UNIT = 1_000
ROUND_AMOUNT_MIN = 1_000.00
ROUND_AMOUNTS_COUNT = 3

VELOCITY_RATIO = 3.0
VELOCITY_MIN_BASELINE_DAYS = 14
VELOCITY_BASELINE_FLOOR = 1.0  # USD per day, avoids dividing by ~0

PASS_THROUGH_MIN_AMOUNT = 5_000.00
PASS_THROUGH_RATIO = 0.80
PASS_THROUGH_HOURS = 48

FAN_IN_COUNT = 10
FAN_OUT_COUNT = 10

HIGH_RISK_COUNTRY_COUNT = 2

INCOME_MISMATCH_RATIO = 5.0  # window inbound turnover / monthly declared income

# Signal name -> typology it mainly points to (documentation and tests).
SIGNAL_NAMES = (
    "sub_threshold_cash",
    "round_amounts",
    "velocity_spike",
    "pass_through",
    "fan_in",
    "fan_out",
    "high_risk_country",
    "income_mismatch",
)

# Advisory signals are computed outside compute_all and never drive the recall rule.
ADVISORY_SIGNAL_NAMES = ("adverse_media",)
ADVERSE_MEDIA_THRESHOLD = 1.0
MEDIA_HIGH_CATEGORIES = ("sanctions", "money_laundering", "terrorism_financing")

TYPOLOGY_IDS = (
    "TYP-STRUCTURING",
    "TYP-RAPID_MOVEMENT",
    "TYP-FAN_IN_OUT",
    "TYP-HIGH_RISK_GEO",
    "TYP-ROUND_TRIP",
    "TYP-PROFILE_MISMATCH",
)

RULE_TO_TYPOLOGY = {t[4:]: t for t in TYPOLOGY_IDS}

MAX_TRANSACTIONS = 500
MAX_RECORD_IDS = 50
