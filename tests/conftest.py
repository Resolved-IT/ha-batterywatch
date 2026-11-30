"""Fixtures: a small synthetic home with battery devices, and a paired config entry."""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.batterywatch.const import CONF_CONNECTOR_ID, CONF_SALT, CONF_TOKEN, CONF_URL, DOMAIN

URL = "http://192.168.178.50:8088"
SALT = "test-salt"
MATCH_SECRET = "household-match-secret-for-tests"
SMOKE_ADDRESS = "000A1B2C3D4E5F"

# Shared protocol schemas of the BatteryWatch repository (contract tests)
# Protocol schemas: the monorepo's originals when available, else the copy shipped with the standalone HACS repo
_MONOREPO_SCHEMAS = Path(__file__).resolve().parents[3] / "docs" / "integrations" / "schemas"
SCHEMAS = _MONOREPO_SCHEMAS if _MONOREPO_SCHEMAS.is_dir() else Path(__file__).resolve().parent / "schemas"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> Generator[None]:
    yield


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="BatteryWatch",
        unique_id="instance-1",
        data={CONF_URL: URL, CONF_TOKEN: "bwc_test", CONF_CONNECTOR_ID: "c-1", CONF_SALT: SALT},
    )


@pytest.fixture
def schema() -> Any:
    def load(name: str) -> dict[str, Any]:
        return json.loads((SCHEMAS / f"{name}-v1.schema.json").read_text())

    return load


def add_entity(
    hass: HomeAssistant,
    device: dr.DeviceEntry,
    domain: str,
    key: str,
    device_class: str | None,
    unit: str | None,
    state: str,
    source: MockConfigEntry,
) -> str:
    """Register an entity of `device` and set its state."""
    entry = er.async_get(hass).async_get_or_create(
        domain,
        "test",
        f"{device.id}-{key}",
        device_id=device.id,
        config_entry=source,
        original_device_class=device_class,
        unit_of_measurement=unit,
    )
    attributes: dict[str, Any] = {}
    if device_class:
        attributes["device_class"] = device_class
    if unit:
        attributes["unit_of_measurement"] = unit
    hass.states.async_set(entry.entity_id, state, attributes)
    return entry.entity_id


@pytest.fixture
async def home(hass: HomeAssistant) -> dict[str, Any]:
    """Five devices: percentage, low flag + voltage, voltage only (not battery-powered), unavailable, disabled."""
    source = MockConfigEntry(domain="test")
    source.add_to_hass(hass)
    devices = dr.async_get(hass)
    ground = fr.async_get(hass).async_create("Erdgeschoss", level=0)
    kitchen = ar.async_get(hass).async_create("Küche", floor_id=ground.floor_id)

    def device(key: str, name: str, identifiers: set[tuple[str, str]] | None = None, **kwargs: Any) -> dr.DeviceEntry:
        ids = {("test", key)} | (identifiers or set())
        return devices.async_get_or_create(config_entry_id=source.entry_id, identifiers=ids, name=name, **kwargs)

    window = device("window", "Fensterkontakt Küche", manufacturer="Aqara", model="MCCGQ11LM", suggested_area="Küche")
    devices.async_update_device(window.id, area_id=kitchen.id)
    # Homematic IP device as Homematic(IP) Local registers it: address@interface, address as serial number
    smoke = device(
        "smoke",
        "Rauchmelder Flur",
        identifiers={("homematicip_local", f"{SMOKE_ADDRESS}@ccu-HmIP-RF")},
        manufacturer="eQ-3",
        model="HmIP-SWSD",
        model_id="Homematic IP Rauchmelder",
        hw_version="1.4",
        serial_number=SMOKE_ADDRESS,
    )
    plug = device("plug", "Steckdose Büro")
    remote = device("remote", "Fernbedienung")
    hidden = device("hidden", "Altes Gerät")

    ids = {
        "window_battery": add_entity(hass, window, "sensor", "battery", "battery", "%", "17", source),
        "window_temp": add_entity(hass, window, "sensor", "temp", "temperature", "°C", "21.5", source),
        "smoke_low": add_entity(hass, smoke, "binary_sensor", "low", "battery", None, "on", source),
        "smoke_voltage": add_entity(hass, smoke, "sensor", "voltage", "voltage", "mV", "2650", source),
        "plug_voltage": add_entity(hass, plug, "sensor", "voltage", "voltage", "V", "230", source),
        "remote_battery": add_entity(hass, remote, "sensor", "battery", "battery", "%", "unavailable", source),
        "hidden_battery": add_entity(hass, hidden, "sensor", "battery", "battery", "%", "80", source),
    }
    devices.async_update_device(hidden.id, disabled_by=dr.DeviceEntryDisabler.USER)
    return {"source": source, "ids": ids, "window": window, "smoke": smoke, "plug": plug, "remote": remote, "hidden": hidden}
