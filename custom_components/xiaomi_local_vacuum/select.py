"""Water level used while mopping. Writing it works on the real robot."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VacuumConfigEntry
from .entity import VacuumKeyEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: VacuumConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    if entry.runtime_data.data.get("mop_water_level") is not None:
        async_add_entities([MopWaterLevel(entry.runtime_data, "mop_water_level")])


class MopWaterLevel(VacuumKeyEntity, SelectEntity):
    def __init__(self, coordinator, key: str) -> None:
        super().__init__(coordinator, key)
        # 2026-12-06: the levels are the ones of the model.
        self._attr_options = [name for _, name in coordinator.profile.water]

    @property
    def current_option(self) -> str | None:
        return self.coordinator.profile.water_key(self._value)

    async def async_select_option(self, option: str) -> None:
        profile = self.coordinator.profile
        value = profile.water_value(option)
        if value is None:
            raise HomeAssistantError("Unknown water level")
        await self._async_send(self.coordinator.device.set_property, profile.properties[self._key], value)
