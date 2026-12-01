"""Whether the water box is present."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VacuumConfigEntry
from .entity import VacuumKeyEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: VacuumConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    if entry.runtime_data.data.get("water_tank") is not None:
        async_add_entities([WaterTankSensor(entry.runtime_data, "water_tank")])


class WaterTankSensor(VacuumKeyEntity, BinarySensorEntity):
    @property
    def is_on(self) -> bool | None:
        return None if self._value is None else bool(self._value)
