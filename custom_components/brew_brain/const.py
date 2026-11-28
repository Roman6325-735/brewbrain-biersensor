DOMAIN = "brew_brain"

# Der Float sendet alle 15 Minuten. Alle 5 Minuten abfragen, damit neue
# Messwerte hoechstens ~5 Minuten verspaetet in Home Assistant ankommen.
SCAN_INTERVAL = 300

COOKIE_HEADER = "Set-Cookie"

URL_BASE = "https://my.brewbrain.nl"
URL_LOGIN = "https://my.brewbrain.nl/user/login"
URL_FLOATS = "https://my.brewbrain.nl/float"
URL_FLOAT = "https://my.brewbrain.nl/mothership/show/"

CLASS_FLOAT_IDENTIFIER = "FloatIdentifier"
CLASS_MEASUREMENT = "LatestMeasurementsContainer"
CLASS_BREW_LATES_MEASUREMENTS = "BrewShowLatestMeasurement"
CLASS_MEASUEMENT_SINGLE_PAGE = "MeasurementMeasurand"

# Schluessel im Daten-Dict, die keine Messwerte sind
META_KEYS = {"id", "name"}
