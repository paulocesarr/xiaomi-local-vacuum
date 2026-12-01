"""Dock station actions and consumable counter resets. Only emptying the dust bin is confirmed on the real robot so far."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VacuumConfigEntry
from .entity import VacuumKeyEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: VacuumConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    # 2026-12-06: only the commands this model has in its specification.
    actions = coordinator.profile.actions
    buttons = [ActionButton(coordinator, key, actions[key]) for key in STATION if key in actions]
    buttons += [
        ResetButton(coordinator, key, actions[key])
        for key, resets in RESETS.items()
        if key in actions and coordinator.data.get(resets) is not None
    ]
    async_add_entities(buttons)


STATION = ("empty_dust_bin", "wash_mop", "start_drying", "stop_drying")
# Resetting a counter cannot be undone. Maps the button to the property it resets.
RESETS = {
    "reset_main_brush": "main_brush_life",
    "reset_side_brush": "side_brush_life",
    "reset_filter": "filter_life",
    "reset_mop": "mop_life",
}


class ActionButton(VacuumKeyEntity, ButtonEntity):
    def __init__(self, coordinator, key: str, action: tuple[int, int]) -> None:
        super().__init__(coordinator, key)
        self._action = action

    async def async_press(self) -> None:
        await self._async_send(self.coordinator.device.action, self._action)


class ResetButton(ActionButton):
    # Off by default: a stray press erases a wear counter for good.
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
