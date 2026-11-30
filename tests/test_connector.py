"""Runtime: first sync, changes, prompt warnings, retries, revoke, durable queue — payloads checked against the schemas."""

from __future__ import annotations

import hashlib
import hmac
from datetime import timedelta
from typing import Any

import jsonschema
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.batterywatch.const import DOMAIN

from .conftest import MATCH_SECRET, SMOKE_ADDRESS, URL

API = f"{URL}/connector/v1"
CONFIG = {
    "schema_version": 1,
    "heartbeat_seconds": 900,
    "batch_seconds": 300,
    "max_events_per_batch": 100,
    "max_devices_per_chunk": 500,
    "match_secret": MATCH_SECRET,
}


def mock_server(aioclient_mock: AiohttpClientMocker, telemetry_status: int = 200) -> None:
    aioclient_mock.get(f"{API}/config", json=CONFIG)
    aioclient_mock.post(f"{API}/inventory", json={"devices_upserted": 3, "devices_deactivated": 0, "rejected": []})
    aioclient_mock.post(f"{API}/telemetry", status=telemetry_status, json={"accepted": 1, "duplicates": 0, "rejected": 0, "results": []})
    aioclient_mock.post(f"{API}/heartbeat", json=CONFIG)


def calls(aioclient_mock: AiohttpClientMocker, path: str) -> list[dict[str, Any]]:
    return [data for method, url, data, _ in aioclient_mock.mock_calls if str(url).endswith(path) and method == "POST"]


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_first_sync_sends_inventory_and_values(
    hass: HomeAssistant, home: dict[str, Any], config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, schema
) -> None:
    mock_server(aioclient_mock)
    await setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED

    (inventory,) = calls(aioclient_mock, "/inventory")
    jsonschema.validate(inventory, schema("inventory"))
    assert inventory["final"] is True and len(inventory["devices"]) == 3

    (telemetry,) = calls(aioclient_mock, "/telemetry")
    jsonschema.validate(telemetry, schema("telemetry"))
    by_name = {d["name"]: d["external_id"] for d in inventory["devices"]}
    events = {e["external_id"]: e for e in telemetry["events"]}
    assert events[by_name["Fensterkontakt Küche"]]["battery"]["percentage"] == 17.0
    assert events[by_name["Rauchmelder Flur"]]["battery"] == {"percentage": None, "voltage": 2.65, "low_battery": True, "charging": None}
    assert events[by_name["Fernbedienung"]]["available"] is False

    # only battery values leave the house: the temperature sensor of the window contact is not sent
    assert "21.5" not in str(telemetry) and "temperature" not in str(inventory)

    # Homematic device: serial match key (D20) from the household secret; the address itself is never sent
    keys = {d["name"]: d.get("match_key") for d in inventory["devices"]}
    expected = hmac.new(MATCH_SECRET.encode(), f"homematic:{SMOKE_ADDRESS}".encode(), hashlib.sha256).hexdigest()
    assert keys == {"Rauchmelder Flur": expected, "Fensterkontakt Küche": None, "Fernbedienung": None}
    assert SMOKE_ADDRESS not in str(inventory) and SMOKE_ADDRESS not in str(telemetry)
    assert config_entry.runtime_data.diagnostics()["devices_with_match_key"] == 1

    # the token goes in the header, never in the body
    headers = next(h for m, u, d, h in aioclient_mock.mock_calls if str(u).endswith("/telemetry"))
    assert headers["Authorization"] == "Bearer bwc_test"


async def test_changes_are_batched_and_warnings_sent_promptly(
    hass: HomeAssistant, home: dict[str, Any], config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_server(aioclient_mock)
    await setup(hass, config_entry)
    connector = config_entry.runtime_data
    entity = home["ids"]["window_battery"]
    attrs = {"device_class": "battery", "unit_of_measurement": "%"}

    # unchanged value: collapsed, nothing queued
    hass.states.async_set(entity, "17", attrs, force_update=True)
    await hass.async_block_till_done()
    assert connector.queue == []

    # ordinary change above the prompt threshold: waits for the batch
    hass.states.async_set(entity, "60", attrs)
    await hass.async_block_till_done()
    assert len(connector.queue) == 1
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    assert len(connector.queue) == 1

    # drop to the threshold: sent after the short prompt delay together with the queued change
    hass.states.async_set(entity, "20", attrs)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    assert connector.queue == []
    assert [e["battery"]["percentage"] for e in calls(aioclient_mock, "/telemetry")[-1]["events"]] == [60.0, 20.0]


async def test_server_errors_keep_the_queue(
    hass: HomeAssistant, home: dict[str, Any], config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_server(aioclient_mock, telemetry_status=503)
    await setup(hass, config_entry)
    connector = config_entry.runtime_data
    assert len(connector.queue) == 3
    assert connector.last_error is not None and not connector.stopped

    # survives a reload (durable queue)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    aioclient_mock.clear_requests()
    mock_server(aioclient_mock)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.runtime_data.queue == []
    # stored 3 + fresh snapshot 3; event ids of the stored events are kept, so the server dedupes them
    assert sum(len(c["events"]) for c in calls(aioclient_mock, "/telemetry")) == 6


async def test_revoked_token_stops_and_asks_to_pair_again(
    hass: HomeAssistant, home: dict[str, Any], config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{API}/config", status=401, json={"code": "connector_unauthorized"})
    aioclient_mock.post(f"{API}/inventory", status=401, json={"code": "connector_unauthorized"})
    await setup(hass, config_entry)

    connector = config_entry.runtime_data
    assert connector.stopped
    assert calls(aioclient_mock, "/telemetry") == []
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_rejected_batch_is_quarantined(
    hass: HomeAssistant, home: dict[str, Any], config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_server(aioclient_mock, telemetry_status=413)
    await setup(hass, config_entry)
    connector = config_entry.runtime_data
    assert connector.queue == []
    assert connector.dropped_events == 3


async def test_new_device_triggers_reconciliation(
    hass: HomeAssistant, home: dict[str, Any], config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    from homeassistant.helpers import device_registry as dr

    from .conftest import add_entity

    mock_server(aioclient_mock)
    await setup(hass, config_entry)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=home["source"].entry_id, identifiers={("test", "new")}, name="Neuer Sensor"
    )
    add_entity(hass, device, "sensor", "battery", "battery", "%", "99", home["source"])
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()

    inventories = calls(aioclient_mock, "/inventory")
    assert len(inventories) == 2
    assert "Neuer Sensor" in [d["name"] for d in inventories[-1]["devices"]]


async def test_floor_rename_triggers_reconciliation(
    hass: HomeAssistant, home: dict[str, Any], config_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    from homeassistant.helpers import floor_registry as fr

    mock_server(aioclient_mock)
    await setup(hass, config_entry)
    floors = fr.async_get(hass)
    ground = floors.async_get_floor_by_name("Erdgeschoss")
    floors.async_update(ground.floor_id, name="EG")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()

    inventories = calls(aioclient_mock, "/inventory")
    assert len(inventories) == 2
    window = next(d for d in inventories[-1]["devices"] if d["name"] == "Fensterkontakt Küche")
    assert (window["floor"], window["floor_level"]) == ("EG", 0)
