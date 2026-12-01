"""The map picture. It shows the floor plan of the home, with each room numbered."""

from __future__ import annotations

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import VacuumConfigEntry
from .api.vacuum_map import ZONE_TOO_SMALL
from .entity import device_info
from .map_coordinator import MapCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: VacuumConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    # 2026-12-06: robots without a readable map get no picture.
    if entry.runtime_data.map is not None:
        async_add_entities([MapImage(hass, entry.runtime_data)])


class MapImage(CoordinatorEntity[MapCoordinator], ImageEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "map"
    _attr_content_type = "image/png"
    # The floor plan is shown live, but kept out of the history database.
    _unrecorded_attributes = frozenset({"rooms", "room_shapes", "shape_size", "zone_min_size", "room_labels"})

    def __init__(self, hass: HomeAssistant, vacuum) -> None:
        coordinator: MapCoordinator = vacuum.map
        CoordinatorEntity.__init__(self, coordinator)
        ImageEntity.__init__(self, hass)
        self._attr_unique_id = f"{vacuum.did}_map"
        self._attr_device_info = device_info(vacuum)
        self._attr_image_last_updated = coordinator.updated_at

    @callback
    def _handle_coordinator_update(self) -> None:
        self._attr_image_last_updated = self.coordinator.updated_at
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        # The last map stays visible when the cloud cannot be reached. The state is its date.
        return self.coordinator.data is not None

    @property
    def extra_state_attributes(self) -> dict | None:
        """The rooms and where they are on the picture, so they can be tapped on a dashboard."""
        data = self.coordinator.data
        if data is None:
            return None
        attributes = {"rooms": data.rooms, "room_shapes": data.shapes, "shape_size": list(data.shape_size)}
        # 2026-11-30: only maps that can place zones say how small a zone may be.
        # 2026-12-01: where the card writes the room names.
        if data.labels:
            attributes["room_labels"] = data.labels
        if data.calibration:
            attributes["zone_min_size"] = ZONE_TOO_SMALL + 1
        return attributes

    async def async_image(self) -> bytes | None:
        return self.coordinator.data.png if self.coordinator.data else None
