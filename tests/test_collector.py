"""Device discovery and battery readings from registries and states."""

from __future__ import annotations

from typing import Any

import jsonschema
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.batterywatch import collector

from .conftest import SALT


async def test_discovers_only_battery_devices(hass: HomeAssistant, home: dict[str, Any], schema) -> None:
    devices = collector.discover(hass, SALT)
    names = sorted(d.name for d in devices.values())
    # plug: voltage only (mains); hidden: disabled device
    assert names == ["Fensterkontakt Küche", "Fernbedienung", "Rauchmelder Flur"]

    window = devices[collector.external_id(SALT, home["window"].id)]
    assert window.room == "Küche"
    assert (window.manufacturer, window.model) == ("Aqara", "MCCGQ11LM")
    assert window.entities == {collector.ROLE_PERCENTAGE: [home["ids"]["window_battery"]]}

    # model_id and hardware version narrow the catalog match on the server (connector 0.2)
    smoke = devices[collector.external_id(SALT, home["smoke"].id)].inventory()
    assert (smoke["model_id"], smoke["hw_version"]) == ("Homematic IP Rauchmelder", "1.4")
    assert window.inventory()["model_id"] is None

    # Floor of the area (HA floor registry) for the battery round: name and level for the walking order
    assert (window.inventory()["floor"], window.inventory()["floor_level"]) == ("Erdgeschoss", 0)
    assert smoke["floor"] is None

    payload = {
        "schema_version": 1,
        "snapshot_id": "s",
        "chunk_index": 0,
        "final": True,
        "devices": [d.inventory() for d in devices.values()],
    }
    jsonschema.validate(payload, schema("inventory"))


async def test_external_id_is_pseudonymous_and_stable(hass: HomeAssistant, home: dict[str, Any]) -> None:
    device_id = home["window"].id
    ext = collector.external_id(SALT, device_id)
    assert device_id not in ext
    assert ext == collector.external_id(SALT, device_id)
    assert ext != collector.external_id("other-salt", device_id)

    # renaming keeps the identity
    dr.async_get(hass).async_update_device(device_id, name_by_user="Fenster Küche links")
    devices = collector.discover(hass, SALT)
    assert devices[ext].name == "Fenster Küche links"


async def test_readings(hass: HomeAssistant, home: dict[str, Any]) -> None:
    devices = {d.name: d for d in collector.discover(hass, SALT).values()}

    window = collector.read(hass, devices["Fensterkontakt Küche"])
    assert (window.percentage, window.voltage, window.low_battery, window.available) == (17.0, None, None, True)

    # mV → V (unit conversion, never a percentage)
    smoke = collector.read(hass, devices["Rauchmelder Flur"])
    assert (smoke.percentage, smoke.voltage, smoke.low_battery) == (None, 2.65, True)

    remote = collector.read(hass, devices["Fernbedienung"])
    assert (remote.percentage, remote.available) == (None, False)


async def test_invalid_values_are_not_reported(hass: HomeAssistant, home: dict[str, Any]) -> None:
    devices = {d.name: d for d in collector.discover(hass, SALT).values()}
    hass.states.async_set(home["ids"]["window_battery"], "140", {"device_class": "battery", "unit_of_measurement": "%"})
    assert collector.read(hass, devices["Fensterkontakt Küche"]).percentage is None
    hass.states.async_set(home["ids"]["window_battery"], "unknown", {"device_class": "battery", "unit_of_measurement": "%"})
    reading = collector.read(hass, devices["Fensterkontakt Küche"])
    assert reading.percentage is None and reading.available and not reading.has_value
