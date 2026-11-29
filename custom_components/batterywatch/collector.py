"""Find battery-powered devices in Home Assistant and read their battery values.

Read-only: uses the entity, device and area registries and the state machine — never calls a service, never polls a
radio device. Devices are identified by their stable device registry id (pseudonymized with a per-installation
salt), not by display names, so renames do not create new devices.

Relevant entities per device (CONNECTORS.md "HA implementation"):
- sensor, device_class battery, unit %            → percentage
- binary_sensor, device_class battery             → low_battery (on = low)
- binary_sensor, device_class battery_charging    → charging
- sensor, device_class voltage (V or mV)          → voltage, only on devices that already have one of the above;
  a voltage sensor alone may measure anything (mains, solar), so it does not make a device battery-powered.
Voltage is sent in volts and never converted to a percentage.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from homeassistant.const import PERCENTAGE, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfElectricPotential
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr

from .const import SLOT_MAIN

ROLE_PERCENTAGE = "percentage"
ROLE_LOW = "low_battery"
ROLE_CHARGING = "charging"
ROLE_VOLTAGE = "voltage"
_PRIMARY_ROLES = {ROLE_PERCENTAGE, ROLE_LOW}


@dataclass
class BatteryDevice:
    """One device as the server knows it, plus the local entities that feed its battery slot."""

    external_id: str
    device_id: str
    name: str | None
    room: str | None
    manufacturer: str | None
    model: str | None
    model_id: str | None = None
    hw_version: str | None = None
    floor: str | None = None
    floor_level: int | None = None
    # role → entity ids (several entities may report the same role; the freshest valid one wins)
    entities: dict[str, list[str]] = field(default_factory=dict)

    def inventory(self) -> dict[str, Any]:
        """Inventory entry (inventory-v1 schema). No battery type: Home Assistant has no standard field for it."""
        return {
            "external_id": self.external_id,
            "name": _clip(self.name, 200),
            "room": _clip(self.room, 100),
            "manufacturer": _clip(self.manufacturer, 200),
            "model": _clip(self.model, 200),
            "model_id": _clip(self.model_id, 200),
            "hw_version": _clip(self.hw_version, 100),
            "floor": _clip(self.floor, 100),
            "floor_level": self.floor_level if self.floor_level is not None and -50 <= self.floor_level <= 200 else None,
            "slots": [{"slot_key": SLOT_MAIN}],
        }

    @property
    def entity_ids(self) -> set[str]:
        return {entity_id for ids in self.entities.values() for entity_id in ids}


def external_id(salt: str, device_id: str) -> str:
    """Stable pseudonym of a device registry id: the server never sees Home Assistant's own ids."""
    return "ha_" + hashlib.sha256(f"{salt}:{device_id}".encode()).hexdigest()[:32]


def entity_role(entry: er.RegistryEntry) -> str | None:
    """Which battery value an entity reports, by domain, device class and unit — never by its name."""
    device_class = entry.device_class or entry.original_device_class
    unit = entry.unit_of_measurement
    if entry.domain == "sensor":
        if device_class == "battery" and unit == PERCENTAGE:
            return ROLE_PERCENTAGE
        if device_class == "voltage" and unit in (UnitOfElectricPotential.VOLT, UnitOfElectricPotential.MILLIVOLT):
            return ROLE_VOLTAGE
    elif entry.domain == "binary_sensor":
        if device_class == "battery":
            return ROLE_LOW
        if device_class == "battery_charging":
            return ROLE_CHARGING
    return None


def discover(hass: HomeAssistant, salt: str) -> dict[str, BatteryDevice]:
    """All enabled devices with at least one battery entity, keyed by external id."""
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    areas = ar.async_get(hass)
    floors = fr.async_get(hass)
    found: dict[str, BatteryDevice] = {}

    for entry in entities.entities.values():
        if entry.disabled_by is not None or entry.device_id is None:
            continue
        role = entity_role(entry)
        if role is None:
            continue
        device = devices.async_get(entry.device_id)
        if device is None or device.disabled_by is not None:
            continue
        ext = external_id(salt, device.id)
        if ext not in found:
            area_id = device.area_id or entry.area_id
            area = areas.async_get_area(area_id) if area_id else None
            floor = floors.async_get_floor(area.floor_id) if area and area.floor_id else None
            found[ext] = BatteryDevice(
                external_id=ext,
                device_id=device.id,
                name=device.name_by_user or device.name,
                room=area.name if area else None,
                manufacturer=device.manufacturer,
                model=device.model,
                model_id=device.model_id,
                hw_version=device.hw_version,
                floor=floor.name if floor else None,
                floor_level=floor.level if floor else None,
            )
        found[ext].entities.setdefault(role, []).append(entry.entity_id)

    # A voltage sensor alone does not make a device battery-powered
    return {ext: d for ext, d in found.items() if _PRIMARY_ROLES & d.entities.keys() or ROLE_CHARGING in d.entities}


@dataclass(frozen=True)
class Reading:
    """Battery values of one slot as Home Assistant currently reports them; None = not reported."""

    percentage: float | None
    voltage: float | None
    low_battery: bool | None
    charging: bool | None
    available: bool
    observed_at: datetime | None

    def same_values(self, other: Reading | None) -> bool:
        """Unchanged observation (collapsed instead of queued again)."""
        return other is not None and (self.percentage, self.voltage, self.low_battery, self.charging, self.available) == (
            other.percentage,
            other.voltage,
            other.low_battery,
            other.charging,
            other.available,
        )

    @property
    def has_value(self) -> bool:
        return self.percentage is not None or self.voltage is not None or self.low_battery is not None or self.charging is not None


def read(hass: HomeAssistant, device: BatteryDevice) -> Reading:
    """Combine the device's battery entities into one reading."""
    states: dict[str, list[State]] = {
        role: [s for entity_id in ids if (s := hass.states.get(entity_id)) is not None] for role, ids in device.entities.items()
    }
    all_states = [s for ss in states.values() for s in ss]
    available = any(s.state != STATE_UNAVAILABLE for s in all_states)

    percentage = _freshest(states.get(ROLE_PERCENTAGE, []), _percentage)
    voltage = _freshest(states.get(ROLE_VOLTAGE, []), _voltage)
    low = _freshest(states.get(ROLE_LOW, []), _boolean)
    charging = _freshest(states.get(ROLE_CHARGING, []), _boolean)

    valid = [s for s in all_states if s.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)]
    observed = max((_observed(s) for s in valid or all_states), default=None)
    return Reading(
        percentage=percentage[0] if percentage else None,
        voltage=voltage[0] if voltage else None,
        low_battery=low[0] if low else None,
        charging=charging[0] if charging else None,
        available=available,
        observed_at=observed,
    )


def _freshest(states: list[State], parse) -> tuple[Any, datetime] | None:
    """Value of the most recently reported entity whose state parses; ignores unknown/unavailable."""
    best: tuple[Any, datetime] | None = None
    for state in states:
        value = parse(state)
        if value is None:
            continue
        when = _observed(state)
        if best is None or when > best[1]:
            best = (value, when)
    return best


def _observed(state: State) -> datetime:
    # last_reported: the device reported (even an unchanged value); last_updated as fallback
    return getattr(state, "last_reported", None) or state.last_updated


def _number(state: State) -> float | None:
    if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        return float(state.state)
    except ValueError:
        return None


def _percentage(state: State) -> float | None:
    value = _number(state)
    return value if value is not None and 0 <= value <= 100 else None


def _voltage(state: State) -> float | None:
    value = _number(state)
    if value is None:
        return None
    if state.attributes.get("unit_of_measurement") == UnitOfElectricPotential.MILLIVOLT:
        value /= 1000
    return round(value, 3) if 0 <= value <= 60 else None


def _boolean(state: State) -> bool | None:
    if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    return state.state == STATE_ON


def _clip(value: str | None, length: int) -> str | None:
    return value[:length] if value else None
