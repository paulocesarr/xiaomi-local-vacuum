"""On/off settings of the robot. Writing them works on the real robot."""

from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VacuumConfigEntry
from .entity import VacuumKeyEntity

SWITCHES = ("resume_cleaning", "carpet_boost", "child_lock", "do_not_disturb")


async def async_setup_entry(
    hass: HomeAssistant, entry: VacuumConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(VacuumSwitch(coordinator, key) for key in SWITCHES if coordinator.data.get(key) is not None)


class VacuumSwitch(VacuumKeyEntity, SwitchEntity):
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def is_on(self) -> bool | None:
        return None if self._value is None else bool(self._value)

    async def _async_write(self, state: bool) -> None:
        # The value is written in the type the robot reports: a boolean or 0/1.
        value = state if isinstance(self._value, bool) else int(state)
        await self._async_send(self.coordinator.device.set_property, self.coordinator.profile.properties[self._key], value)

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_write(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_write(False)
