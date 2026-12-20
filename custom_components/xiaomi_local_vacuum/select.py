"""Water level used while mopping, and what to clean.

Writing the water level works on the real robot. The cleaning mode follows upstream and was not
yet tried on one.
"""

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
    coordinator = entry.runtime_data
    entities: list[SelectEntity] = []
    if coordinator.data.get("mop_water_level") is not None:
        entities.append(MopWaterLevel(coordinator, "mop_water_level"))
    if coordinator.profile.cleaning_modes and coordinator.data.get("cleaning_mode") is not None:
        entities.append(CleaningMode(coordinator, "cleaning_mode"))
    async_add_entities(entities)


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


class CleaningMode(VacuumKeyEntity, SelectEntity):
    """Vacuum only, mop only, or both."""

    def __init__(self, coordinator, key: str) -> None:
        super().__init__(coordinator, key)
        self._attr_options = [name for _, name in coordinator.profile.cleaning_modes]

    @property
    def current_option(self) -> str | None:
        return self.coordinator.profile.cleaning_mode_key(self._value)

    async def async_select_option(self, option: str) -> None:
        profile = self.coordinator.profile
        value = profile.cleaning_mode_value(option, self._value)
        if value is None:
            raise HomeAssistantError("Unknown cleaning mode")
        await self._async_send(self.coordinator.device.set_property, profile.properties[self._key], value)
