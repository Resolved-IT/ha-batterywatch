"""Pairing with a code from the BatteryWatch app."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.batterywatch.const import CONF_CONNECTOR_ID, CONF_SALT, CONF_TOKEN, CONF_URL, DOMAIN, PRODUCTION_URL

from .conftest import URL

PAIR = f"{PRODUCTION_URL}/connector/v1/pair"
PAIRED = {"connector_id": "c-1", "token": "bwc_secret", "config": {"heartbeat_seconds": 900}}


@pytest.fixture(autouse=True)
def no_setup():
    with patch("custom_components.batterywatch.async_setup_entry", return_value=True):
        yield


async def test_pair(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.post(PAIR, json=PAIRED)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "k7qm 2xpa"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == PRODUCTION_URL
    assert result["data"][CONF_TOKEN] == "bwc_secret"
    assert result["data"][CONF_CONNECTOR_ID] == "c-1"
    assert len(result["data"][CONF_SALT]) == 32

    sent = aioclient_mock.mock_calls[0][2]
    assert sent["code"] == "K7QM2XPA"
    assert sent["platform"] == "home_assistant"


@pytest.mark.parametrize(
    ("status", "body", "field", "error"),
    [
        (400, {"code": "pairing_code_invalid"}, "code", "invalid_code"),
        (429, {"code": "rate_limited"}, "base", "rate_limited"),
        (503, {}, "base", "cannot_connect"),
    ],
)
async def test_pair_errors(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status, body, field, error) -> None:
    aioclient_mock.post(PAIR, status=status, json=body)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "K7QM-2XPA"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {field: error}


async def test_malformed_code_is_not_sent(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "IOIO-0000"})
    assert result["errors"] == {"code": "invalid_code"}
    assert aioclient_mock.call_count == 0


async def test_local_server_only_on_the_local_network(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.post(f"{URL}/connector/v1/pair", json=PAIRED)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})

    refused = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "K7QM-2XPA", "advanced": {"server_url": "https://evil.example.com"}}
    )
    assert refused["errors"] == {"base": "invalid_server"}
    assert aioclient_mock.call_count == 0

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "K7QM-2XPA", "advanced": {"server_url": URL + "/"}})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == URL


async def test_reauth_keeps_salt_and_server(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    aioclient_mock.post(f"{URL}/connector/v1/pair", json={**PAIRED, "connector_id": "c-2", "token": "bwc_new"})
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "K7QM-2XPA"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_TOKEN] == "bwc_new"
    assert config_entry.data[CONF_CONNECTOR_ID] == "c-2"
    assert config_entry.data[CONF_SALT] == "test-salt"  # same pseudonyms → same devices on the server
