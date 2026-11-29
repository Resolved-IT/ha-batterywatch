"""End-to-end against a running BatteryWatch dev server (dev login enabled), e.g.

    BW_LIVE_URL=http://localhost:5173 .venv/bin/python -m pytest -m live

Pairs through the real config flow, syncs the synthetic home, checks the app's view, sends a new warning and finally
revokes the connector in the app: the integration must stop and ask to pair again. Skipped without BW_LIVE_URL.
"""

from __future__ import annotations

import os
import time
from datetime import timedelta
from typing import Any

import aiohttp
import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.batterywatch.const import DOMAIN

LIVE_URL = os.environ.get("BW_LIVE_URL")
pytestmark = [pytest.mark.live, pytest.mark.skipif(not LIVE_URL, reason="needs BW_LIVE_URL")]


class App:
    """The BatteryWatch app as a person uses it (cookie session, CSRF header)."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session

    async def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        async with self.session.request(method, LIVE_URL + path, json=body, headers={"X-BatteryWatch": "1"}) as r:
            r.raise_for_status()
            return await r.json() if r.status != 204 else None


@pytest.fixture
async def app(socket_enabled: None) -> Any:
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as session:
        a = App(session)
        await a.call("POST", "/auth/dev-login", {"email": f"ha-live-{int(time.time())}@example.test", "name": "HA Live"})
        yield a


async def test_pair_sync_warn_revoke(hass: HomeAssistant, home: dict[str, Any], app: App) -> None:
    location = (await app.call("GET", "/api/locations"))[0]["id"]
    code = (await app.call("POST", "/api/connectors/pairing-codes", {"locationId": location}))["code"]

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": code, "advanced": {"server_url": LIVE_URL}})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result.get("errors")
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    connector = entry.runtime_data
    assert connector.last_error is None and connector.queue == []

    devices = {d["name"]: d for d in await app.call("GET", "/api/devices")}
    assert set(devices) == {"Fensterkontakt Küche", "Rauchmelder Flur", "Fernbedienung"}
    assert devices["Fensterkontakt Küche"]["room"] == "Küche"
    assert devices["Fensterkontakt Küche"]["slots"][0]["percentage"] == 17
    assert devices["Rauchmelder Flur"]["slots"][0]["voltage"] == 2.65
    assert devices["Rauchmelder Flur"]["status"] == "low"  # low flag, never a percentage from the voltage
    assert devices["Rauchmelder Flur"]["slots"][0]["percentage"] is None
    assert devices["Fernbedienung"]["status"] == "unknown"

    # a new warning goes out after the short prompt delay
    hass.states.async_set(home["ids"]["window_battery"], "4", {"device_class": "battery", "unit_of_measurement": "%"})
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    devices = {d["name"]: d for d in await app.call("GET", "/api/devices")}
    assert devices["Fensterkontakt Küche"]["status"] == "critical"
    assert devices["Fensterkontakt Küche"]["alert"]["level"] == "critical"

    # revoked in the app: the next upload is refused, the integration stops and asks to pair again
    connector_id = (await app.call("GET", "/api/connectors"))[0]["id"]
    await app.call("DELETE", f"/api/connectors/{connector_id}")
    hass.states.async_set(home["ids"]["window_battery"], "3", {"device_class": "battery", "unit_of_measurement": "%"})
    await hass.async_block_till_done()
    await connector.async_flush()
    await hass.async_block_till_done()
    assert connector.stopped
    assert [f["context"]["source"] for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)] == ["reauth"]
