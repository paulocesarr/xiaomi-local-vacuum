"""Polls the robot on the local network. The cloud is only used if it does not answer during setup."""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api.errors import AuthError, VacuumError
from .api.const import MODEL
from .api.profile import Profile, profile_for
from .api.miio import MiioDevice
from .const import (
    CONF_DEVICE_TOKEN,
    CONF_DID,
    CONF_LOCAL_IP,
    CONF_MODEL,
    DOMAIN,
    UPDATE_INTERVAL_SECONDS,
)
from .map_coordinator import MapCoordinator, cloud_for

_LOGGER = logging.getLogger(__name__)


class VacuumCoordinator(DataUpdateCoordinator[dict]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device: MiioDevice, profile: Profile) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
        )
        self.device = device
        self.profile = profile
        # 2026-12-06: only robots that can send a readable map have one.
        self.map = MapCoordinator(hass, entry, profile) if profile.has_map else None
        self.did: str = entry.data[CONF_DID]

    async def _async_update_data(self) -> dict:
        try:
            return await self.hass.async_add_executor_job(self.device.get_properties)
        except VacuumError as err:
            raise UpdateFailed(str(err)) from None

    async def async_command(self, function, *args) -> None:
        """Run one blocking robot command, then read the new state."""
        await self.hass.async_add_executor_job(function, *args)
        await self.async_request_refresh()

    async def async_set_value(self, key: str, value) -> None:
        """Write one property. The entities show the new value as soon as the robot accepts it.

        The full read that follows can wait up to 10 seconds (the refresh cooldown of Home
        Assistant) after an earlier change, so it only confirms the value.
        """
        await self.hass.async_add_executor_job(self.device.set_property, self.profile.properties[key], value)
        self.data = {**self.data, key: value}
        self.async_update_listeners()
        await self.async_request_refresh()


async def _async_refresh_from_cloud(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update the robot address and token, which change with DHCP or a new pairing."""
    data = entry.data
    for device in await cloud_for(hass, entry).find_vacuums():
        if str(device.get("did")) == data[CONF_DID]:
            hass.config_entries.async_update_entry(
                entry,
                data={**data, CONF_LOCAL_IP: device.get("localip"), CONF_DEVICE_TOKEN: device.get("token")},
            )


def _device_from(entry: ConfigEntry, profile: Profile) -> MiioDevice:
    return MiioDevice(entry.data[CONF_LOCAL_IP] or "", entry.data[CONF_DEVICE_TOKEN] or "", profile.properties)


async def async_create_coordinator(hass: HomeAssistant, entry: ConfigEntry) -> VacuumCoordinator:
    # 2026-12-06: an entry without a model was made for the c102gl.
    profile = profile_for(entry.data.get(CONF_MODEL, MODEL))
    if profile is None:
        raise ConfigEntryError("This robot model is not supported")
    try:
        device = _device_from(entry, profile)
        await hass.async_add_executor_job(device.get_properties)
    except VacuumError:
        try:
            await _async_refresh_from_cloud(hass, entry)
            device = _device_from(entry, profile)
        except AuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from None
        except VacuumError as err:
            raise ConfigEntryNotReady(str(err)) from None
    coordinator = VacuumCoordinator(hass, entry, device, profile)
    await coordinator.async_config_entry_first_refresh()
    if coordinator.map is None:
        return coordinator
    # A plain refresh: a cloud problem leaves the saved map in place and local control working.
    if await coordinator.map.async_load_copy():
        # With a copy at hand, setup does not wait for the cloud.
        entry.async_create_background_task(hass, coordinator.map.async_refresh(), f"{DOMAIN}_map_refresh")
    else:
        await coordinator.map.async_refresh()
    return coordinator
