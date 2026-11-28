# BrewBrain (BierSensor)

Erweiterter Fork der inoffiziellen Home-Assistant-Integration
[plleopart/brewbrain_hass_integration](https://github.com/plleopart/brewbrain_hass_integration)
für den Brewbrain Float.

## Änderungen gegenüber dem Original
- Für jeden Wert unter „Latest Measurements“ im Portal entsteht automatisch ein Sensor
  (SG, Temperatur, Spannung, WiFi-Signal, Float RH, …), auch für Werte, die erst später auftauchen.
- Abfrage alle 5 Minuten statt 15.
- Session bleibt erhalten, neuer Login nur bei Ablauf.
- Temperatur in °C, Werte als Zahlen; Spannung/WiFi/RH als Diagnose-Sensoren.
- Gleiche Domain und unique_ids wie das Original: bestehende Entitäten bleiben erhalten.

## Installation über HACS
1. HACS → ⋮ → **Benutzerdefinierte Repositories**
2. URL `https://github.com/Roman6325-735/brewbrain-biersensor`, Typ **Integration** → Hinzufügen
3. „BrewBrain (BierSensor)“ öffnen → **Herunterladen** → Home Assistant neu starten

Lizenz: MIT (siehe LICENSE, Original © 2025 Pol).
