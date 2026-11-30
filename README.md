# BatteryWatch für Home Assistant

Sendet die Batteriewerte deiner Geräte an [BatteryWatch](https://batterywatch.resolved-it.de): Ladestand, Spannung, „Batterie schwach“
und Erreichbarkeit. BatteryWatch warnt dich rechtzeitig, bevor eine Batterie leer ist.

*English below.*

## Was übertragen wird

- Pro Gerät mit Batterie-Entität: Name, Raum, Hersteller, Modell (mit Modell-ID und Hardware-Version, damit der Batteriekatalog das richtige Gerät findet) und eine pseudonyme ID (nicht die Home-Assistant-ID).
- Werte von Entitäten mit Geräteklasse `battery` (Prozent), `battery` (binär, „schwach“), `battery_charging` und —
  nur bei Geräten, die eine dieser Entitäten haben — `voltage`.
- Bei Homematic(IP)-Geräten (ab 0.4) ein Abgleichschlüssel: ein HMAC der Geräteadresse mit einem Schlüssel deines
  Haushalts. Sieht auch die CCU dasselbe Gerät, führt BatteryWatch beide zu einem Gerät zusammen. Die Adresse selbst
  verlässt Home Assistant nicht.
- **Nicht** übertragen werden andere Zustände (Temperatur, Bewegung, Schalter …), Seriennummern oder IP-Adressen.
- BatteryWatch kann nichts steuern. Die Integration ruft keine Dienste auf, öffnet keinen Port und fragt keine
  Funkgeräte aktiv ab.

## Installieren

Über [HACS](https://hacs.xyz): **HACS → ⋮ → Benutzerdefinierte Repositories** → `https://github.com/Resolved-IT/ha-batterywatch`,
Typ **Integration** → BatteryWatch herunterladen → Home Assistant neu starten.

## Einrichten

1. In der BatteryWatch-App: **Einstellungen → Connectoren → Connector koppeln** → Code erzeugen.
2. In Home Assistant: **Einstellungen → Geräte & Dienste → Integration hinzufügen → BatteryWatch**, Code eingeben.
3. Nach wenigen Sekunden erscheinen deine Geräte in der App.

**Widerrufen:** in der App unter Einstellungen → Connectoren. Home Assistant hört dann auf zu senden und bittet um
einen neuen Code. Integration löschen entfernt die lokale Warteschlange.

**Eigener Server (Entwicklung):** Unter **Erweitert** lässt sich ein BatteryWatch-Server im lokalen Netz eintragen
(z. B. `http://192.168.178.50:8088`). Adressen im Internet außer der BatteryWatch-Cloud werden abgelehnt.

## Zeitverhalten

Erster Abgleich: alle Geräte und aktuellen Werte. Danach Änderungen gesammelt alle 5 Minuten; fällt ein Wert unter
25 % oder 12 % oder meldet ein Gerät „schwach“, geht er nach 30 Sekunden raus. Heartbeat alle 15 Minuten, voller
Abgleich täglich und nach Änderungen an Geräten. Ohne Verbindung bleiben bis zu 5000 Werte bzw. 7 Tage in einer
Warteschlange, die einen Neustart übersteht.

## Entwicklung

```bash
python3.14 -m venv .venv && .venv/bin/pip install pytest-homeassistant-custom-component jsonschema ruff
.venv/bin/python -m pytest -q                                   # Unit-, Flow- und Vertragstests
BW_LIVE_URL=http://127.0.0.1:5021 .venv/bin/python -m pytest -m live   # gegen den lokalen Dev-Server
```

Die Vertragstests prüfen jede gesendete Nachricht gegen `docs/integrations/schemas/*-v1.schema.json`.

---

# BatteryWatch for Home Assistant (English)

Sends your devices' battery values (charge, voltage, low-battery flag, reachability) plus name, room, manufacturer and
model to BatteryWatch; for Homematic(IP) devices (0.4+) also a match key (HMAC of the device address with a key of
your household) so the same device seen by the CCU becomes one device. No other states, no serial numbers;
BatteryWatch cannot control anything. Pair with a code from
the app (Settings → Connectors); revoke there at any time. A server on the local network can be set under **Advanced**
for development; other internet addresses are refused.
