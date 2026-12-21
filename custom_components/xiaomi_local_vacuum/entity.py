"""Shared device information and command handling."""

from __future__ import annotations

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api.errors import VacuumError
from .const import DOMAIN, MANUFACTURER
from .coordinator import VacuumCoordinator


def device_info(coordinator: VacuumCoordinator) -> DeviceInfo:
    # 2026-12-06: model and name come from the robot of the entry, not from one fixed model.
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.did)},
        manufacturer=MANUFACTURER,
        model=coordinator.profile.model,
        name=coordinator.config_entry.title,
    )


class VacuumBaseEntity(CoordinatorEntity[VacuumCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: VacuumCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = device_info(coordinator)

    async def _async_send(self, function, *args) -> None:
        """Send one command and show a robot error to the user."""
        try:
            await self.coordinator.async_command(function, *args)
        except VacuumError as err:
            raise HomeAssistantError(str(err)) from None

    async def _async_set(self, key: str, value) -> None:
        """Write one robot property and show it at once."""
        try:
            await self.coordinator.async_set_value(key, value)
        except VacuumError as err:
            raise HomeAssistantError(str(err)) from None


class VacuumKeyEntity(VacuumBaseEntity):
    """An entity tied to one robot property or action, named through its translation key."""

    def __init__(self, coordinator: VacuumCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.did}_{key}"

    @property
    def _value(self):
        return self.coordinator.data.get(self._key)
