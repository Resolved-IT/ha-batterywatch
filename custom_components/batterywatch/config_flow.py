"""Pairing: the person creates a code in the BatteryWatch app (Settings → Connectors) and enters it here."""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.data_entry_flow import section
from homeassistant.helpers import instance_id
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import collector
from .api import BatteryWatchApi, BatteryWatchError, PairingCodeInvalid, RateLimited
from .const import CONF_CONNECTOR_ID, CONF_SALT, CONF_TOKEN, CONF_URL, DOMAIN, LOGGER, PRODUCTION_URL
from .url import InvalidServerUrl, normalize_server_url

CONF_CODE = "code"
CONF_SERVER = "server_url"
CONF_ADVANCED = "advanced"

# Same alphabet as the server: 8 characters without look-alikes, shown as XXXX-XXXX
_CODE = re.compile(r"^[A-HJ-NP-Z2-9]{8}$")


def _normalize_code(value: str) -> str | None:
    code = re.sub(r"[\s-]", "", value).upper()
    return code if _CODE.match(code) else None


class BatteryWatchConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pair this Home Assistant as a connector; re-pair when the connector was revoked."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._pair_step("user", user_input)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._pair_step("reauth_confirm", user_input)

    async def _pair_step(self, step_id: str, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        reauth = step_id == "reauth_confirm"
        current_url = self._get_reauth_entry().data[CONF_URL] if reauth else PRODUCTION_URL

        if user_input is not None:
            code = _normalize_code(user_input[CONF_CODE])
            try:
                url = normalize_server_url((user_input.get(CONF_ADVANCED) or {}).get(CONF_SERVER) or current_url)
            except InvalidServerUrl:
                errors["base"] = "invalid_server"
                url = current_url
            if code is None:
                errors[CONF_CODE] = "invalid_code"
            if not errors:
                api = BatteryWatchApi(async_get_clientsession(self.hass), url)
                try:
                    result = await api.async_pair(code, self.hass.config.location_name or "Home Assistant")
                except PairingCodeInvalid:
                    errors[CONF_CODE] = "invalid_code"
                except RateLimited:
                    errors["base"] = "rate_limited"
                except BatteryWatchError as err:
                    LOGGER.debug("Pairing failed: %s", err)
                    errors["base"] = "cannot_connect"
                else:
                    data = {CONF_URL: url, CONF_TOKEN: result["token"], CONF_CONNECTOR_ID: str(result["connector_id"])}
                    if reauth:
                        entry = self._get_reauth_entry()
                        return self.async_update_reload_and_abort(entry, data={**entry.data, **data})
                    # One connector per Home Assistant installation
                    await self.async_set_unique_id(await instance_id.async_get(self.hass))
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title="BatteryWatch", data={**data, CONF_SALT: secrets.token_hex(16)})

        server = ((user_input or {}).get(CONF_ADVANCED) or {}).get(CONF_SERVER, current_url)
        fields: dict[Any, Any] = {
            vol.Required(CONF_CODE, default=(user_input or {}).get(CONF_CODE, "")): str,
            # Collapsed: a BatteryWatch server on the local network (development, self-hosting); see url.py
            vol.Optional(CONF_ADVANCED): section(vol.Schema({vol.Optional(CONF_SERVER, default=server): str}), {"collapsed": True}),
        }
        devices = collector.discover(self.hass, "preview")
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"devices": str(len(devices)), "app": PRODUCTION_URL},
        )
