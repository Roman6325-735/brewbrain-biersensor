"""The Brew Brain non-official integration (extended fork for BierSensor)."""

import logging
import re
from datetime import datetime, timedelta, timezone

import aiohttp
from bs4 import BeautifulSoup

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CLASS_BREW_LATES_MEASUREMENTS,
    CLASS_FLOAT_IDENTIFIER,
    CLASS_MEASUEMENT_SINGLE_PAGE,
    CLASS_MEASUREMENT,
    DOMAIN,
    SCAN_INTERVAL,
    URL_BASE,
    URL_FLOAT,
    URL_FLOATS,
    URL_LOGIN,
)

_LOGGER = logging.getLogger(__name__)

NUMBER_RE = re.compile(r"[-+]?\d+(?:[.,]\d+)?")
LATEST_URL_RE = re.compile(r"/APIKey/latestMeasurements/\d+")


class BrewBrainAuthError(Exception):
    """Login failed."""


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Brew Brain integration from a config entry."""
    username = entry.data.get("username")
    password = entry.data.get("password")

    # Eigene Session mit Cookie-Jar: Login-Cookie wird automatisch mitgeschickt
    session = async_create_clientsession(hass, cookie_jar=aiohttp.CookieJar())
    api = BrewBrainApi(session, username, password)

    try:
        await api.login()
        floats = await api.list_floats()
    except Exception as err:  # noqa: BLE001
        _LOGGER.error("Error setting up Brew Brain integration: %s", err)
        return False

    for flt in floats:
        _LOGGER.info("Found Float: %s (%s)", flt["name"], flt["id"])

    coordinator = BrewBrainCoordinator(hass, api, floats)
    await coordinator.async_config_entry_first_refresh()

    entry.async_on_unload(session.close)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    ok = await hass.config_entries.async_unload_platforms(entry, ["sensor"])
    if ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data[DOMAIN]:
            hass.data.pop(DOMAIN)
    return ok


def parse_number(text: str):
    """Erste Zahl aus einem Text wie '1.012 SG' oder '-67 dBm' holen."""
    match = NUMBER_RE.search(text or "")
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", "."))
    except ValueError:
        return None


def parse_latest_measurements(html: str) -> dict:
    """Alle Messwerte aus dem 'Latest Measurements'-Block lesen.

    Ergebnis: {Name: {"value": float|None, "raw": "Originaltext"}}
    """
    result = {}
    soup = BeautifulSoup(html, "html.parser")
    container = soup.find("div", class_=CLASS_MEASUREMENT)
    if container is None:
        return result
    for item in container.find_all("div", class_=CLASS_BREW_LATES_MEASUREMENTS):
        name_el = item.find("span", class_=CLASS_MEASUEMENT_SINGLE_PAGE)
        if name_el is None:
            continue
        name = name_el.get_text(strip=True).rstrip(":").strip()
        bold = item.find("b")
        value_el = bold.find("span") if bold and bold.find("span") else bold
        raw = value_el.get_text(" ", strip=True) if value_el else ""
        if name:
            result[name] = {"value": parse_number(raw), "raw": raw}
    return result


ISO_RE = re.compile(r"(20\d\d)-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d))?(?:\.\d+)?(Z|[+-]\d\d:?\d\d)?")
EU_RE = re.compile(r"\b(\d{1,2})[-./](\d{1,2})[-./](20\d\d)[ ,T]+(\d{1,2}):(\d\d)(?::(\d\d))?")
EPOCH_RE = re.compile(r"(?<!\d)(1[7-9]\d{8})(\d{3})?(?!\d)")
AGO_RE = re.compile(
    r"\b(a|an|one|\d+)\s+(second|minute|hour|day)s?\s+ago\b|\b(a few seconds|just now|now)\b", re.I)
_UNIT = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}


def parse_measured_at(html: str, now: datetime, local_tz):
    """Zeitpunkt der letzten Messung aus einer Portal-Seite schaetzen.

    Gibt (datetime UTC, Genauigkeit in s, Quelle) zurueck oder (None, None, None).
    Genommen wird der juengste plausible Zeitstempel (nicht in der Zukunft, max. 60 Tage alt).
    """
    limit_future = now + timedelta(minutes=10)
    limit_past = now - timedelta(days=60)
    candidates = []

    def add(dt, src):
        if dt is not None and limit_past <= dt <= limit_future:
            candidates.append((dt, src))

    for m in ISO_RE.finditer(html):
        y, mo, d, h, mi, se, tzs = m.groups()
        try:
            dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(se or 0))
        except ValueError:
            continue
        if tzs:
            parsed = dt_util.parse_datetime(m.group(0).replace(" ", "T"))
            add(dt_util.as_utc(parsed) if parsed else None, m.group(0))
        else:
            add(dt.replace(tzinfo=local_tz).astimezone(timezone.utc), m.group(0))
    for m in EU_RE.finditer(html):
        d, mo, y, h, mi, se = m.groups()
        try:
            dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(se or 0), tzinfo=local_tz)
        except ValueError:
            continue
        add(dt.astimezone(timezone.utc), m.group(0))
    for m in EPOCH_RE.finditer(html):
        if html[max(0, m.start() - 3):m.start()].endswith(("v=", "t=", "_=", "?", "&")):
            continue  # Cache-Buster in URLs ignorieren
        try:
            add(datetime.fromtimestamp(int(m.group(1)), tz=timezone.utc), m.group(0))
        except (ValueError, OSError):
            continue
    if candidates:
        dt, src = max(candidates, key=lambda c: c[0])
        return min(dt, now), 60, src

    # Nur relative Angabe ("3 hours ago") vorhanden
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    m = AGO_RE.search(text)
    if m:
        if m.group(3):
            return now, 60, m.group(0)
        n = 1 if m.group(1).lower() in ("a", "an", "one") else int(m.group(1))
        unit = _UNIT[m.group(2).lower()]
        return now - timedelta(seconds=n * unit), unit, m.group(0)
    return None, None, None


# Namens-/Rohtext-Muster fuer die Dichte-Messung (SG oder Plato)
GRAVITY_NAMES = ("sg", "gravity", "dichte")
PLATO_NAMES = ("plato", "stammw", "°p")


def sg_to_plato(sg):
    """SG -> Grad Plato (ASBC-Standardformel)."""
    return -616.868 + 1111.14 * sg - 630.272 * sg ** 2 + 135.997 * sg ** 3


def plato_to_sg(p):
    """Grad Plato -> SG (uebliche Umkehrformel)."""
    return 1.0 + p / (258.6 - (p / 258.2) * 227.1)


def normalize_gravity(measurements):
    """Dichte-Messung vereinheitlichen: liefert immer 'SG' UND 'Plato'.

    Das Portal kann auf SG oder Plato stehen. Der gelieferte Wert gilt als
    massgeblich fuer seine Einheit, die jeweils andere wird umgerechnet. So
    gibt es immer die festen Sensoren sensor.<id>_sg und sensor.<id>_plato,
    egal was im Portal eingestellt ist.
    """
    # Dichte-Messung finden (unter irgendeinem Namen)
    gmeas = None
    is_plato = None
    for name, meas in list(measurements.items()):
        n = name.lower()
        raw = (meas.get("raw") or "").lower()
        v = meas.get("value")
        if any(k in n for k in PLATO_NAMES) or "°p" in raw:
            gmeas, is_plato = meas, True
            measurements.pop(name, None)
            break
        if any(k in n for k in GRAVITY_NAMES) or raw.endswith("sg"):
            gmeas, is_plato = meas, False
            measurements.pop(name, None)
            break
    if gmeas is None:
        # nach Wertebereich raten
        for name, meas in list(measurements.items()):
            n = name.lower()
            if any(x in n for x in ("temp", "volt", "batt", "rssi", "wifi", "signal", "rh", "humid")):
                continue
            v = meas.get("value")
            if v is None:
                continue
            if 0.98 <= v <= 1.2:
                gmeas, is_plato = meas, False
                measurements.pop(name, None)
                break
            if 1.5 < v <= 45:
                gmeas, is_plato = meas, True
                measurements.pop(name, None)
                break
    if gmeas is None or gmeas.get("value") is None:
        return measurements

    val = gmeas["value"]
    if is_plato:
        plato = val
        sg = plato_to_sg(plato)
    else:
        sg = val
        plato = sg_to_plato(sg)
    measurements["SG"] = {"value": round(sg, 4), "raw": f"{sg:.4f} SG"}
    measurements["Plato"] = {"value": round(plato, 2), "raw": f"{plato:.2f} °P"}
    return measurements


class BrewBrainApi:
    """Kleiner Client fuer das Brewbrain-Webportal (kein offizielles API)."""

    def __init__(self, session: aiohttp.ClientSession, username: str, password: str):
        self._session = session
        self._username = username
        self._password = password

    async def login(self) -> None:
        payload = {"name": self._username, "password": self._password, "stay_signed_in": "off"}
        async with self._session.post(URL_LOGIN, data=payload) as resp:
            if resp.status != 200:
                raise BrewBrainAuthError(f"Login failed with HTTP {resp.status}")
            final_url = str(resp.url)
            # Backup: Session-Cookie auch manuell uebernehmen (wie die Original-Integration)
            raw_cookie = resp.headers.get("Set-Cookie")
            if raw_cookie and "=" in raw_cookie:
                name, _, value = raw_cookie.split(";")[0].partition("=")
                self._session.cookie_jar.update_cookies({name.strip(): value.strip()}, resp.url)
        cookies = [c.key for c in self._session.cookie_jar]
        _LOGGER.debug("Login done, final URL %s, cookies %s", final_url, cookies)
        if not cookies:
            _LOGGER.warning("Brew Brain Login: kein Session-Cookie erhalten (Benutzername/Passwort pruefen)")

    async def _fetch(self, url: str) -> str:
        async with self._session.post(url) as resp:
            if resp.status != 200:
                raise UpdateFailed(f"HTTP {resp.status} for {url}")
            text = await resp.text()
            final_url = str(resp.url)
        # Abgelaufene Session -> Portal leitet auf die Login-Seite um
        if "/user/login" in final_url:
            raise BrewBrainAuthError("Session expired")
        return text

    async def fetch(self, url: str) -> str:
        """Holen, bei abgelaufener Session einmal neu einloggen."""
        try:
            return await self._fetch(url)
        except BrewBrainAuthError:
            await self.login()
            return await self._fetch(url)

    async def list_floats(self) -> list:
        soup = BeautifulSoup(await self.fetch(URL_FLOATS), "html.parser")
        floats = []
        if not soup.find_all("div", class_=CLASS_FLOAT_IDENTIFIER):
            _LOGGER.warning("Brew Brain: keine Floats auf %s gefunden (Seitentitel '%s'). Login ok?",
                            URL_FLOATS, soup.title.get_text(strip=True) if soup.title else "?")
        for div in soup.find_all("div", class_=CLASS_FLOAT_IDENTIFIER):
            a_el = div.find("a")
            if a_el is None or not a_el.get("href"):
                continue
            floats.append({"name": a_el.get_text(strip=True), "id": a_el["href"].rstrip("/").split("/")[-1]})
        return floats

    async def fetch_float_data(self, float_id: str) -> dict:
        """Messwerte eines Floats holen. Ergebnis: {"status": str, "measurements": {...}}"""
        page = await self.fetch(URL_FLOAT + float_id)
        soup = BeautifulSoup(page, "html.parser")
        found_url = ""
        for script in soup.find_all("script"):
            text = script.string or script.get_text() or ""
            matches = LATEST_URL_RE.findall(text)
            if matches:
                found_url = matches[-1]
        if not found_url:
            match = LATEST_URL_RE.search(page)
            found_url = match.group(0) if match else ""

        latest_html = await self.fetch(URL_BASE + found_url) if found_url else ""
        data = parse_latest_measurements(latest_html) if latest_html else {}
        if not data:
            # Fallback: Block direkt auf der Float-Seite suchen
            data = parse_latest_measurements(page)
        data = normalize_gravity(data)

        if data:
            _LOGGER.debug("Float %s measurements: %s", float_id, data)
            return {"status": f"ok ({len(data)} Werte)", "measurements": data,
                    "latest_html": latest_html, "page_html": page}

        title = soup.title.get_text(strip=True) if soup.title else "?"
        if not found_url:
            _LOGGER.warning(
                "Float %s: keine 'latestMeasurements'-Adresse auf %s gefunden (Seitentitel '%s'). "
                "Laeuft im Portal ein aktiver Brew?", float_id, URL_FLOAT + float_id, title)
            return {"status": "kein aktiver Brew / keine Messwerte", "measurements": {}}
        _LOGGER.warning("Float %s: Seite %s enthaelt keine Messwerte (Block '%s' fehlt oder leer)",
                        float_id, found_url, CLASS_MEASUREMENT)
        return {"status": "Messwerte-Block leer", "measurements": {}}


class BrewBrainCoordinator(DataUpdateCoordinator):
    def __init__(self, hass: HomeAssistant, api: BrewBrainApi, floats: list):
        super().__init__(hass, _LOGGER, name="Brew Brain", update_interval=timedelta(seconds=SCAN_INTERVAL))
        self.api = api
        self.floats = floats
        self._logged_keys = set()
        # Zeitpunkt, an dem sich die Messwerte zuletzt geaendert haben = letzte Float-Messung
        self._fingerprint = {}
        self._last_measurement = {}
        self._time_source_logged = {}

    async def _async_update_data(self):
        try:
            data = {}
            for flt in self.floats:
                result = await self.api.fetch_float_data(flt["id"])
                measurements = result["measurements"]
                new_keys = set(measurements) - self._logged_keys
                if new_keys:
                    _LOGGER.info("Brew Brain Float %s liefert Werte: %s", flt["name"], ", ".join(sorted(measurements)))
                    self._logged_keys |= new_keys
                if measurements:
                    self._update_last_measurement(flt, result, measurements)
                data[flt["id"]] = {"id": flt["id"], "name": flt["name"], "status": result["status"],
                                  "last_measurement": self._last_measurement.get(flt["id"]),
                                  "measurements": measurements}
            return data
        except Exception as err:  # noqa: BLE001
            raise UpdateFailed(f"Error fetching data: {err}") from err

    def _update_last_measurement(self, flt, result, measurements):
        """Messzeit aus dem Portal lesen, nicht den Abrufzeitpunkt nehmen."""
        fid = flt["id"]
        now = dt_util.utcnow()
        local_tz = dt_util.get_time_zone(self.hass.config.time_zone) or timezone.utc
        when, accuracy, src = parse_measured_at(result.get("latest_html") or "", now, local_tz)
        if when is None:
            when, accuracy, src = parse_measured_at(result.get("page_html") or "", now, local_tz)
        if src and src != self._time_source_logged.get(fid):
            _LOGGER.info("Float %s: Messzeit aus Portal '%s' -> %s", flt["name"], src, when)
            self._time_source_logged[fid] = src
        fp = tuple(sorted((k, v.get("raw")) for k, v in measurements.items()))
        prev = self._last_measurement.get(fid)
        changed = fp != self._fingerprint.get(fid)
        self._fingerprint[fid] = fp
        if when is not None:
            # Grobe Angaben ("3 hours ago") nur uebernehmen, wenn sie deutlich abweichen -> kein Springen
            if prev is None or changed or abs((when - prev).total_seconds()) >= accuracy:
                self._last_measurement[fid] = when
        elif changed and prev is not None:
            # Keine Zeit im Portal gefunden: Wertewechsel waehrend HA laeuft = neue Messung
            self._last_measurement[fid] = now
