"""The Brew Brain non-official integration (extended fork for BierSensor)."""

import logging
import re
from datetime import timedelta

import aiohttp
from bs4 import BeautifulSoup

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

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
        _LOGGER.debug("Logged into Brew Brain")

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
        for div in soup.find_all("div", class_=CLASS_FLOAT_IDENTIFIER):
            a_el = div.find("a")
            if a_el is None or not a_el.get("href"):
                continue
            floats.append({"name": a_el.get_text(strip=True), "id": a_el["href"].rstrip("/").split("/")[-1]})
        return floats

    async def fetch_float_data(self, float_id: str) -> dict:
        page = await self.fetch(URL_FLOAT + float_id)
        soup = BeautifulSoup(page, "html.parser")
        found_url = ""
        for script in soup.find_all("script"):
            if script.string:
                matches = LATEST_URL_RE.findall(script.string)
                if matches:
                    found_url = matches[-1]
        if not found_url:
            # Kein aktiver Brew -> keine "latest measurements" auf der Seite
            _LOGGER.debug("No latest-measurements URL for float %s (no active brew?)", float_id)
            return {}
        data = parse_latest_measurements(await self.fetch(URL_BASE + found_url))
        _LOGGER.debug("Float %s measurements: %s", float_id, data)
        return data


class BrewBrainCoordinator(DataUpdateCoordinator):
    def __init__(self, hass: HomeAssistant, api: BrewBrainApi, floats: list):
        super().__init__(hass, _LOGGER, name="Brew Brain", update_interval=timedelta(seconds=SCAN_INTERVAL))
        self.api = api
        self.floats = floats
        self._logged_keys = set()

    async def _async_update_data(self):
        try:
            data = {}
            for flt in self.floats:
                measurements = await self.api.fetch_float_data(flt["id"])
                new_keys = set(measurements) - self._logged_keys
                if new_keys:
                    _LOGGER.info("Brew Brain Float %s liefert Werte: %s", flt["name"], ", ".join(sorted(measurements)))
                    self._logged_keys |= new_keys
                data[flt["id"]] = {"id": flt["id"], "name": flt["name"], "measurements": measurements}
            return data
        except Exception as err:  # noqa: BLE001
            raise UpdateFailed(f"Error fetching data: {err}") from err
