"""Voice volume. Writing it works on the real robot."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VacuumConfigEntry
from .entity import VacuumKeyEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: VacuumConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    if entry.runtime_data.data.get("volume") is not None:
        async_add_entities([Volume(entry.runtime_data, "volume")])


class Volume(VacuumKeyEntity, NumberEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_step = 1

    def __init__(self, coordinator, key: str) -> None:
        super().__init__(coordinator, key)
        # 2026-12-06: the range is the one of the model (some count 0 to 10).
        self._attr_native_min_value, self._attr_native_max_value = coordinator.profile.volume_range
        if coordinator.profile.units.get(key) == "%":
            self._attr_native_unit_of_measurement = PERCENTAGE

    @property
    def native_value(self):
        return self._value

    async def async_set_native_value(self, value: float) -> None:
        await self._async_send(self.coordinator.device.set_property, self.coordinator.profile.properties[self._key], int(value))
