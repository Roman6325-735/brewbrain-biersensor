"""Sensor platform for Brew Brain integration.

Legt fuer jeden Wert, den das Portal unter 'Latest Measurements' zeigt,
automatisch einen Sensor an (SG, Temperatur, Spannung, WiFi, RH, ...).
Neue Werte, die erst spaeter auftauchen, werden ebenfalls ergaenzt.
"""

import logging

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfElectricPotential,
    UnitOfTemperature,
)
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def describe(name: str, raw: str):
    """Einheit/Geraeteklasse/Icon anhand von Name und Rohtext raten."""
    n = name.lower()
    r = (raw or "").lower()
    if "temp" in n:
        return UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE, "mdi:thermometer", None
    if "volt" in n or "batt" in n:
        return UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE, "mdi:flash", EntityCategory.DIAGNOSTIC
    if "rssi" in n or "wifi" in n or "signal" in n or "dbm" in r or r.endswith(" db"):
        return SIGNAL_STRENGTH_DECIBELS_MILLIWATT, SensorDeviceClass.SIGNAL_STRENGTH, "mdi:wifi", EntityCategory.DIAGNOSTIC
    if n.endswith(" rh") or n == "rh" or "humid" in n or "feucht" in n:
        return PERCENTAGE, SensorDeviceClass.HUMIDITY, "mdi:water-percent", EntityCategory.DIAGNOSTIC
    if "plato" in n or "°p" in r:
        return "°P", None, "mdi:scale", None
    if n in ("sg", "gravity") or "gravity" in n:
        return None, None, "mdi:scale", None
    if "%" in r:
        return PERCENTAGE, None, "mdi:percent", None
    return None, None, "mdi:gauge", None


def display_precision(name: str, dev_class):
    """Nachkommastellen fuer die Anzeige."""
    n = name.lower()
    if n in ("sg", "gravity") or "gravity" in n:
        return 3
    if "plato" in n or "stammw" in n:
        return 1
    if dev_class == SensorDeviceClass.VOLTAGE:
        return 2
    if dev_class == SensorDeviceClass.SIGNAL_STRENGTH:
        return 0
    if dev_class in (SensorDeviceClass.TEMPERATURE, SensorDeviceClass.HUMIDITY):
        return 1
    return None


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    known = set()

    @callback
    def add_new_entities():
        new = []
        for float_id, fdata in (coordinator.data or {}).items():
            for name, meas in fdata.get("measurements", {}).items():
                key = (float_id, name)
                if key in known:
                    continue
                known.add(key)
                new.append(BrewBrainSensor(coordinator, float_id, fdata["name"], entry.entry_id, name, meas.get("raw", "")))
        if new:
            async_add_entities(new)

    # Status-Sensor pro Float ist immer da, damit man sieht, was los ist
    async_add_entities(
        [BrewBrainStatusSensor(coordinator, flt["id"], flt["name"]) for flt in coordinator.floats]
        + [BrewBrainLastMeasurementSensor(coordinator, flt["id"], flt["name"]) for flt in coordinator.floats]
    )
    add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(add_new_entities))


class BrewBrainSensor(CoordinatorEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, float_id, float_name, entry_id, sensor_type, raw):
        super().__init__(coordinator)
        self.float_id = float_id
        self.sensor_type = sensor_type
        unit, dev_class, icon, category = describe(sensor_type, raw)
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = dev_class
        self._attr_icon = icon
        self._attr_entity_category = category
        self._attr_suggested_display_precision = display_precision(sensor_type, dev_class)
        self._attr_name = f"{float_name} {sensor_type}"
        # gleiche unique_id wie die Original-Integration -> bestehende Entitaeten bleiben erhalten
        self._attr_unique_id = f"{float_id}_{sensor_type}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, float_id)},
            name=float_name,
            manufacturer="Brew Brain",
            model="Float",
        )

    def _meas(self):
        fdata = (self.coordinator.data or {}).get(self.float_id) or {}
        return fdata.get("measurements", {}).get(self.sensor_type)

    @property
    def available(self) -> bool:
        return super().available and self._meas() is not None

    @property
    def native_value(self):
        meas = self._meas()
        return meas.get("value") if meas else None

    @property
    def extra_state_attributes(self):
        meas = self._meas()
        return {"portal_text": meas.get("raw")} if meas else None


class BrewBrainStatusSensor(CoordinatorEntity, SensorEntity):
    """Zeigt, ob das Portal Messwerte liefert (z. B. 'kein aktiver Brew')."""

    _attr_icon = "mdi:information-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, float_id, float_name):
        super().__init__(coordinator)
        self.float_id = float_id
        self._attr_name = f"{float_name} Status"
        self._attr_unique_id = f"{float_id}_portal_status"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, float_id)}, name=float_name, manufacturer="Brew Brain", model="Float"
        )

    @property
    def native_value(self):
        fdata = (self.coordinator.data or {}).get(self.float_id) or {}
        return fdata.get("status")

    @property
    def extra_state_attributes(self):
        fdata = (self.coordinator.data or {}).get(self.float_id) or {}
        return {"werte": sorted(fdata.get("measurements", {}))}


class BrewBrainLastMeasurementSensor(CoordinatorEntity, SensorEntity):
    """Zeitpunkt der letzten neuen Messung (wenn sich ein Portal-Wert geaendert hat).

    Nach einem HA-Neustart startet der Zeitpunkt mit dem ersten Abruf.
    """

    _attr_icon = "mdi:clock-check-outline"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator, float_id, float_name):
        super().__init__(coordinator)
        self.float_id = float_id
        self._attr_name = f"{float_name} Letzte Messung"
        self._attr_unique_id = f"{float_id}_last_measurement"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, float_id)}, name=float_name, manufacturer="Brew Brain", model="Float"
        )

    @property
    def native_value(self):
        fdata = (self.coordinator.data or {}).get(self.float_id) or {}
        return fdata.get("last_measurement")
