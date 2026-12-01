"""Xiaomi Local Vacuum integration."""

from __future__ import annotations

import probatio

from homeassistant.components.vacuum import DOMAIN as VACUUM_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import service
from homeassistant.helpers.typing import ConfigType

from .card import async_register_card
from .const import DOMAIN
from .coordinator import VacuumCoordinator, async_create_coordinator
from .map_coordinator import map_store

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.IMAGE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.VACUUM,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type VacuumConfigEntry = ConfigEntry[VacuumCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    # Once per start, however many times the entry is reloaded.
    await async_register_card(hass)
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        "clean_rooms",
        entity_domain=VACUUM_DOMAIN,
        schema={probatio.Required("rooms"): probatio.All(cv.ensure_list, [cv.string], probatio.Length(min=1))},
        func="async_clean_rooms",
    )
    # 2026-11-30: clean a rectangle drawn on the map picture.
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        "clean_zone",
        entity_domain=VACUUM_DOMAIN,
        schema={
            # Two opposite corners [x0, y0, x1, y1], in the units of the "shape_size" of the map.
            probatio.Required("zone"): probatio.All(
                cv.ensure_list, [probatio.Coerce(float)], probatio.Length(min=4, max=4)
            ),
            probatio.Required("map_date"): cv.string,
        },
        func="async_clean_zone",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: VacuumConfigEntry) -> bool:
    entry.runtime_data = await async_create_coordinator(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the saved floor plan together with the integration."""
    await map_store(hass, entry).async_remove()


async def async_unload_entry(hass: HomeAssistant, entry: VacuumConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
