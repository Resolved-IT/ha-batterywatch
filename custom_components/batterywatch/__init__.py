"""BatteryWatch: sends the battery values of this Home Assistant to BatteryWatch.

Read-only connector: reads registries and states, sends them outbound over HTTPS, opens no port and executes no
command. See docs/integrations/CONNECTORS.md in the BatteryWatch repository.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, Event, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .api import BatteryWatchApi
from .connector import BatteryWatchConnector
from .const import CONF_TOKEN, CONF_URL, DOMAIN, STORAGE_VERSION

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type BatteryWatchConfigEntry = ConfigEntry[BatteryWatchConnector]


async def async_setup_entry(hass: HomeAssistant, entry: BatteryWatchConfigEntry) -> bool:
    """Start the connector once Home Assistant runs, so all integrations have registered their devices."""
    api = BatteryWatchApi(async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN])
    connector = BatteryWatchConnector(hass, entry, api)
    entry.runtime_data = connector

    if hass.state is CoreState.running:
        await connector.async_start()
    else:

        async def start(_event: Event) -> None:
            await connector.async_start()

        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, start))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BatteryWatchConfigEntry) -> bool:
    """Stop listening; unsent events stay in storage for the next start."""
    await entry.runtime_data.async_stop()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: BatteryWatchConfigEntry) -> None:
    """Integration deleted: drop the stored queue. The connector itself is revoked in the BatteryWatch app."""
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
