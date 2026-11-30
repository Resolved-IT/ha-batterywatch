"""Runtime of one paired connector: inventory, event queue, batching, heartbeat and error handling.

Timing (CONNECTORS.md "Timing and resilience"): first sync sends inventory and all current values; changes are
batched (server config, default 5 min) but a new warning goes out after 30 s; heartbeat every 15 min; full
reconciliation daily and after registry changes. The queue survives restarts (HA storage), is bounded by count and
age, and collapses unchanged observations. Offline means no data, never invented values.
"""

from __future__ import annotations

import random
import uuid
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import collector
from .api import AuthError, BatteryWatchApi, BatteryWatchError, RateLimited, Rejected
from .const import (
    BACKOFF_MAX_SECONDS,
    BACKOFF_MIN_SECONDS,
    CONF_SALT,
    DEFAULT_BATCH,
    DEFAULT_HEARTBEAT,
    DEFAULT_MAX_DEVICES,
    DEFAULT_MAX_EVENTS,
    DOMAIN,
    LOGGER,
    PROMPT_DELAY,
    PROMPT_PERCENTAGES,
    QUEUE_MAX_AGE,
    QUEUE_MAX_EVENTS,
    RECONCILE_INTERVAL,
    REGISTRY_DEBOUNCE_SECONDS,
    SLOT_MAIN,
    STORAGE_VERSION,
)


class BatteryWatchConnector:
    """Sends battery values of this Home Assistant to BatteryWatch. Executes no commands of any kind."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: BatteryWatchApi) -> None:
        self.hass = hass
        self.entry = entry
        self.api = api
        self._salt: str = entry.data[CONF_SALT]
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.devices: dict[str, collector.BatteryDevice] = {}
        self._by_entity: dict[str, str] = {}
        self._last: dict[str, collector.Reading] = {}
        self.queue: list[dict[str, Any]] = []
        self.dropped_events = 0
        self.batch_interval = DEFAULT_BATCH
        self.heartbeat_interval = DEFAULT_HEARTBEAT
        self.max_events = DEFAULT_MAX_EVENTS
        self.max_devices = DEFAULT_MAX_DEVICES
        # Household key for serial match keys (server config, BatteryWatch 2026-11-30+); None with older servers
        self.match_secret: str | None = None
        self.last_success: datetime | None = None
        self.last_error: str | None = None
        self.stopped = False
        self._backoff = 0
        self._not_before: datetime | None = None
        self._unsubs: list[CALLBACK_TYPE] = []
        self._state_unsub: CALLBACK_TYPE | None = None
        self._prompt_unsub: CALLBACK_TYPE | None = None
        self._retry_unsub: CALLBACK_TYPE | None = None
        self._registry_debouncer = Debouncer(
            hass, LOGGER, cooldown=REGISTRY_DEBOUNCE_SECONDS, immediate=False, function=self._async_reconcile
        )

    # ---- lifecycle -------------------------------------------------------------------------------------------

    async def async_start(self) -> None:
        """Load the stored queue, sync inventory and current values, then listen for changes."""
        stored = await self._store.async_load() or {}
        self.queue = list(stored.get("queue", []))
        self.dropped_events = int(stored.get("dropped_events", 0))
        self._prune_queue()

        await self._async_load_config()
        await self._async_reconcile()

        self._unsubs += [
            async_track_time_interval(self.hass, self._async_flush_tick, self.batch_interval),
            async_track_time_interval(self.hass, self._async_heartbeat, self.heartbeat_interval),
            async_track_time_interval(self.hass, self._async_reconcile_tick, RECONCILE_INTERVAL),
            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed),
            self.hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._registry_changed),
            # Room renamed or moved to another floor: names and floors in the inventory change
            self.hass.bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, self._registry_changed),
            self.hass.bus.async_listen(fr.EVENT_FLOOR_REGISTRY_UPDATED, self._registry_changed),
        ]

    async def async_stop(self) -> None:
        """Unload: stop listening and keep unsent events for the next start."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for name in ("_state_unsub", "_prompt_unsub", "_retry_unsub"):
            if (unsub := getattr(self, name)) is not None:
                unsub()
                setattr(self, name, None)
        self._registry_debouncer.async_cancel()
        await self._async_save()

    # ---- discovery and events --------------------------------------------------------------------------------

    async def _async_reconcile(self) -> None:
        """Rediscover devices, send a complete inventory snapshot and the current value of every device."""
        if self.stopped:
            return
        self.devices = collector.discover(self.hass, self._salt, self.match_secret)
        self._by_entity = {entity_id: ext for ext, d in self.devices.items() for entity_id in d.entity_ids}
        self._track_states()

        if not await self._async_send_inventory():
            return
        for device in self.devices.values():
            self._enqueue(device, collector.read(self.hass, device), collapse=False)
        await self.async_flush()

    async def _async_reconcile_tick(self, _now: datetime) -> None:
        await self._async_reconcile()

    @callback
    def _registry_changed(self, event: Event) -> None:
        # Renames, new or removed devices and entities: debounced full reconciliation
        self._registry_debouncer.async_schedule_call()

    def _track_states(self) -> None:
        if self._state_unsub is not None:
            self._state_unsub()
        self._state_unsub = async_track_state_change_event(self.hass, list(self._by_entity), self._state_changed)

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        ext = self._by_entity.get(event.data["entity_id"])
        device = self.devices.get(ext) if ext else None
        if device is None:
            return
        previous = self._last.get(ext)
        reading = collector.read(self.hass, device)
        if self._enqueue(device, reading) and _looks_like_new_warning(previous, reading):
            self._schedule_prompt_flush()

    def _enqueue(self, device: collector.BatteryDevice, reading: collector.Reading, collapse: bool = True) -> bool:
        """Queue one event; unchanged observations are collapsed. Returns True when something was queued."""
        if collapse and reading.same_values(self._last.get(device.external_id)):
            return False
        if not reading.has_value and reading.available:
            # entities exist but report nothing yet (unknown): nothing to tell the server
            return False
        self._last[device.external_id] = reading
        observed = reading.observed_at or dt_util.utcnow()
        event = {
            "event_id": f"{device.external_id}-{uuid.uuid4().hex[:16]}",
            "external_id": device.external_id,
            "slot_key": SLOT_MAIN,
            "observed_at": observed.astimezone(dt_util.UTC).isoformat().replace("+00:00", "Z"),
            "available": reading.available,
            "battery": {
                "percentage": reading.percentage,
                "voltage": reading.voltage,
                "low_battery": reading.low_battery,
                "charging": reading.charging,
            },
        }
        self.queue.append(event)
        self._prune_queue()
        return True

    def _prune_queue(self) -> None:
        """Bounded queue: drop events older than 7 days and the oldest beyond the size limit; count them."""
        cutoff = dt_util.utcnow() - QUEUE_MAX_AGE
        kept = [e for e in self.queue if (_parse(e.get("observed_at")) or cutoff) >= cutoff]
        if len(kept) > QUEUE_MAX_EVENTS:
            kept = kept[-QUEUE_MAX_EVENTS:]
        self.dropped_events += len(self.queue) - len(kept)
        self.queue = kept

    # ---- sending ---------------------------------------------------------------------------------------------

    def _schedule_prompt_flush(self) -> None:
        if self._prompt_unsub is None:
            self._prompt_unsub = async_call_later(self.hass, PROMPT_DELAY, self._async_prompt_flush)

    async def _async_prompt_flush(self, _now: datetime) -> None:
        self._prompt_unsub = None
        await self.async_flush()

    async def _async_flush_tick(self, _now: datetime) -> None:
        await self.async_flush()

    async def async_flush(self) -> None:
        """Send queued events in batches; keep them on errors that allow a retry."""
        while self.queue and self._may_send():
            batch = self.queue[: self.max_events]
            try:
                result = await self.api.async_telemetry(batch)
            except BatteryWatchError as err:
                self._handle_error(err, dropping=batch)
                break
            self._succeeded()
            del self.queue[: len(batch)]
            rejected = [r for r in result.get("results", []) if r.get("result") == "rejected"]
            if rejected:
                LOGGER.warning("BatteryWatch rejected %d of %d events: %s", len(rejected), len(batch), rejected[:3])
        await self._async_save()

    async def _async_send_inventory(self) -> bool:
        if not self._may_send():
            return False
        snapshot_id = uuid.uuid4().hex
        payload = [d.inventory() for d in self.devices.values()]
        chunks = [payload[i : i + self.max_devices] for i in range(0, len(payload), self.max_devices)] or [[]]
        try:
            for index, chunk in enumerate(chunks):
                await self.api.async_inventory(snapshot_id, index, index == len(chunks) - 1, chunk)
        except BatteryWatchError as err:
            self._handle_error(err)
            return False
        self._succeeded()
        return True

    async def _async_heartbeat(self, _now: datetime | None = None) -> None:
        if not self._may_send():
            return
        try:
            config = await self.api.async_heartbeat(len(self.queue), self.dropped_events)
        except BatteryWatchError as err:
            self._handle_error(err)
            return
        self._succeeded()
        self._apply_config(config)

    async def _async_load_config(self) -> None:
        try:
            self._apply_config(await self.api.async_config())
        except AuthError as err:
            self._handle_error(err)
        except BatteryWatchError as err:
            LOGGER.debug("Config not loaded, using defaults: %s", err)

    def _apply_config(self, config: dict[str, Any]) -> None:
        def seconds(key: str, default: timedelta) -> timedelta:
            value = config.get(key)
            return timedelta(seconds=value) if isinstance(value, int) and 30 <= value <= 86400 else default

        self.batch_interval = seconds("batch_seconds", self.batch_interval)
        self.heartbeat_interval = seconds("heartbeat_seconds", self.heartbeat_interval)
        if isinstance(config.get("max_events_per_batch"), int) and config["max_events_per_batch"] > 0:
            self.max_events = config["max_events_per_batch"]
        if isinstance(config.get("max_devices_per_chunk"), int) and config["max_devices_per_chunk"] > 0:
            self.max_devices = config["max_devices_per_chunk"]
        secret = config.get("match_secret")
        if isinstance(secret, str) and 16 <= len(secret) <= 64 and secret != self.match_secret:
            self.match_secret = secret
            if self.devices:
                # Already synced without (or with other) keys: send a new inventory soon
                self._registry_debouncer.async_schedule_call()

    # ---- errors ----------------------------------------------------------------------------------------------

    def _may_send(self) -> bool:
        return not self.stopped and (self._not_before is None or dt_util.utcnow() >= self._not_before)

    def _succeeded(self) -> None:
        self._backoff = 0
        self._not_before = None
        self.last_success = dt_util.utcnow()
        self.last_error = None

    def _handle_error(self, err: BatteryWatchError, dropping: list[dict[str, Any]] | None = None) -> None:
        self.last_error = str(err)
        if isinstance(err, AuthError):
            # Revoked in the app or token invalid: stop uploading and ask for a new pairing code
            LOGGER.warning("BatteryWatch refused the connector token; pair again")
            self.stopped = True
            self.entry.async_start_reauth(self.hass)
            return
        if isinstance(err, Rejected):
            # Sending it again would fail again: quarantine (count, log) instead of blocking the queue
            if dropping:
                LOGGER.error("BatteryWatch rejected a batch of %d events: %s", len(dropping), err)
                self.queue = [e for e in self.queue if e not in dropping]
                self.dropped_events += len(dropping)
            return
        if isinstance(err, RateLimited):
            delay = err.retry_after
        else:
            self._backoff += 1
            base = min(BACKOFF_MAX_SECONDS, BACKOFF_MIN_SECONDS * 2 ** (self._backoff - 1))
            delay = base * random.uniform(0.8, 1.2)
        LOGGER.debug("BatteryWatch not reachable (%s); retry in %.0f s", err, delay)
        self._not_before = dt_util.utcnow() + timedelta(seconds=delay)
        if self._retry_unsub is None:
            self._retry_unsub = async_call_later(self.hass, delay, self._async_retry)

    async def _async_retry(self, _now: datetime) -> None:
        self._retry_unsub = None
        if self.last_success is None:
            # never got through since start: inventory first
            await self._async_reconcile()
        else:
            await self.async_flush()

    async def _async_save(self) -> None:
        await self._store.async_save({"queue": self.queue, "dropped_events": self.dropped_events})

    # ---- diagnostics -----------------------------------------------------------------------------------------

    def diagnostics(self) -> dict[str, Any]:
        return {
            "devices": len(self.devices),
            # How many devices can be merged with another connector's view by serial (no keys, no serials here)
            "devices_with_match_key": sum(1 for d in self.devices.values() if d.match_key),
            "entities": len(self._by_entity),
            "queue_length": len(self.queue),
            "dropped_events": self.dropped_events,
            "stopped": self.stopped,
            "last_success": self.last_success.isoformat() if self.last_success else None,
            "last_error": self.last_error,
            "batch_seconds": self.batch_interval.total_seconds(),
            "heartbeat_seconds": self.heartbeat_interval.total_seconds(),
        }


def _looks_like_new_warning(previous: collector.Reading | None, current: collector.Reading) -> bool:
    """Low flag switched on, or the percentage crossed a prompt threshold downwards: send soon, not with the batch."""
    if current.low_battery and not (previous and previous.low_battery):
        return True
    if current.percentage is None:
        return False
    before = previous.percentage if previous and previous.percentage is not None else 101.0
    return any(current.percentage <= t < before for t in PROMPT_PERCENTAGES)


def _parse(value: Any) -> datetime | None:
    return dt_util.parse_datetime(value) if isinstance(value, str) else None
