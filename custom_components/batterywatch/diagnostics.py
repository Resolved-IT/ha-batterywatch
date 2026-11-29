"""Diagnostics download: connection state and counts; never the token or device names."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import BatteryWatchConfigEntry
from .const import CONF_SALT, CONF_TOKEN

TO_REDACT = {CONF_TOKEN, CONF_SALT}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: BatteryWatchConfigEntry) -> dict[str, Any]:
    return {"entry": async_redact_data(dict(entry.data), TO_REDACT), "connector": entry.runtime_data.diagnostics()}
