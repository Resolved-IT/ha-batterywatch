"""Device discovery and battery readings from registries and states."""

from __future__ import annotations

from typing import Any

import jsonschema
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.batterywatch import collector

from .conftest import MATCH_SECRET, SALT, SMOKE_ADDRESS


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


def test_homematic_address_normalization() -> None:
    assert collector.homematic_address("000a1b2c3d4e5f:0") == "000A1B2C3D4E5F"
    assert collector.homematic_address("LEQ1234567") == "LEQ1234567"
    # SGTIN of a Homematic IP device (access point) → the 14-digit address the CCU uses
    assert collector.homematic_address("3014-F711-A000-0A1B-2C3D-4E5F") == "000A1B2C3D4E5F"
    # virtual CCU devices are unique only per CCU; other identifiers are no Homematic address
    for value in ("INT0000001", "CUX2801001", "BidCoS-RF", "HmIP-RCV-1", "1234", "", None):
        assert collector.homematic_address(value) is None


async def test_match_key_only_for_devices_with_a_known_serial(hass: HomeAssistant, home: dict[str, Any]) -> None:
    devices = dr.async_get(hass)
    assert collector.device_serial(home["smoke"]) == ("homematic", SMOKE_ADDRESS)
    assert collector.device_serial(home["window"]) is None
    assert collector.match_key(None, home["smoke"]) is None  # older server: no secret, no key

    # Reference vector shared with the server (DeviceMatching.Key) and the CCU connector (collect.MatchKey)
    assert collector.match_key("test-secret", home["smoke"]) == "5b214bbfe2360f595090511dd0e769cf065fbd6bab61058558b0138e6ac467d7"
    key = collector.match_key(MATCH_SECRET, home["smoke"])
    assert key is not None and len(key) == 64 and SMOKE_ADDRESS.lower() not in key
    assert key != collector.match_key("other-household", home["smoke"])

    # serial number of a non-Homematic device is not used: its format is not the same across systems
    other = devices.async_get_or_create(
        config_entry_id=home["source"].entry_id, identifiers={("test", "aqara")}, manufacturer="Aqara", serial_number="000A1B2C3D4E5F"
    )
    assert collector.match_key(MATCH_SECRET, other) is None
    # Homematic IP access point integration: the SGTIN gives the same key as the CCU address
    cloud = devices.async_get_or_create(
        config_entry_id=home["source"].entry_id, identifiers={("homematicip_cloud", f"3014F711A0{SMOKE_ADDRESS}")}
    )
    assert collector.match_key(MATCH_SECRET, cloud) == key

    found = collector.discover(hass, SALT, MATCH_SECRET)
    assert found[collector.external_id(SALT, home["smoke"].id)].inventory()["match_key"] == key
    assert "match_key" not in found[collector.external_id(SALT, home["window"].id)].inventory()
