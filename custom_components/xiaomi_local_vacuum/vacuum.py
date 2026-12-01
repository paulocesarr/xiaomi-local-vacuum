"""The vacuum entity. What it offers follows the profile of the robot model (api/profile.py).

On the c102gl, fan speed, start, pause, stop, return to dock, locate and room cleaning (one or two
rooms) work on firmware 4.5.6_1087. For every other model they follow the public specification only.
"""

from __future__ import annotations

from homeassistant.components.vacuum import Segment, StateVacuumEntity, VacuumActivity, VacuumEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import VacuumConfigEntry
from .api.errors import MapError
from .api.vacuum_map import zone_to_robot
from .entity import VacuumBaseEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: VacuumConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([XiaomiVacuum(entry.runtime_data)])


class XiaomiVacuum(VacuumBaseEntity, StateVacuumEntity):
    _attr_name = None  # the entity takes the device name

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = coordinator.did
        profile = coordinator.profile
        # 2026-12-06: the features are what this model offers, so the card and Home Assistant
        # only show buttons that can work. The verified robot has all of them.
        features = VacuumEntityFeature.STATE
        for action, feature in (
            ("start", VacuumEntityFeature.START),
            ("pause", VacuumEntityFeature.PAUSE),
            ("stop", VacuumEntityFeature.STOP),
            ("return_home", VacuumEntityFeature.RETURN_HOME),
            ("locate", VacuumEntityFeature.LOCATE),
        ):
            if profile.action(action):
                features |= feature
        if profile.fan and "mode" in profile.properties:
            features |= VacuumEntityFeature.FAN_SPEED
            self._attr_fan_speed_list = [label for _, label in profile.fan]
        if profile.has_map:
            features |= VacuumEntityFeature.CLEAN_AREA
        self._attr_supported_features = features

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.coordinator.map is not None:
            self.async_on_remove(self.coordinator.map.async_add_listener(self._check_rooms))
            self._check_rooms()

    @callback
    def _check_rooms(self) -> None:
        """Ask the user to link rooms to areas again if the map now lists other rooms."""
        rooms = self.coordinator.map.data
        seen = self.last_seen_segments
        if rooms and seen is not None and {segment.id for segment in seen} != set(rooms.rooms):
            self.async_create_segments_issue()

    def _map_data(self):
        if self.coordinator.map is None:
            raise HomeAssistantError("This robot model has no readable map")
        return self.coordinator.map.data

    async def async_get_segments(self) -> list[Segment]:
        rooms = self._map_data()
        if rooms is None:
            raise HomeAssistantError("The map is not available yet")
        return [Segment(id=room, name=name) for room, name in rooms.rooms.items()]

    async def async_clean_rooms(self, rooms: list[str]) -> None:
        """Action "clean_rooms": clean rooms by their number on the map, without areas."""
        await self.async_clean_segments(rooms)

    async def async_clean_segments(self, segment_ids: list[str], **kwargs) -> None:
        rooms = self._map_data()
        # Ids of an older map must not be sent: they may point to other rooms now.
        if rooms is None or not segment_ids or not set(segment_ids) <= set(rooms.rooms):
            raise HomeAssistantError("Unknown room. Check the room to area mapping")
        mode, water = self._cleaning_settings()
        profile = self.coordinator.profile
        params = profile.room_clean_params(
            [int(room) for room in segment_ids], mode, water, profile.per_room_settings(self.coordinator.data)
        )
        await self._async_send(self.coordinator.device.action, profile.start_custom, params)

    async def async_clean_zone(self, zone: list[float], map_date: str) -> None:
        """Action "clean_zone": clean a rectangle drawn on the map picture (added 2026-11-30)."""
        self._map_data()
        current = self.coordinator.map
        # The rectangle only means something on the map it was drawn on.
        if current.data is None or current.updated_at is None or map_date != current.updated_at.isoformat():
            raise HomeAssistantError("The map changed. Draw the zone again")
        try:
            area = zone_to_robot(current.data, zone)
        except MapError as err:
            raise HomeAssistantError(f"Zone refused: {err}") from None
        mode, water = self._cleaning_settings()
        profile = self.coordinator.profile
        await self._async_send(
            self.coordinator.device.action, profile.start_custom, profile.zone_clean_params(area, mode, water)
        )

    def _cleaning_settings(self) -> tuple[int, int]:
        """Suction and water level, as the robot has them now."""
        mode = self.coordinator.data.get("mode")
        water = self.coordinator.data.get("mop_water_level")
        if mode is None or water is None:
            raise HomeAssistantError("The robot settings could not be read")
        return mode, water

    @property
    def activity(self) -> VacuumActivity | None:
        name = self.coordinator.profile.activity_for(
            self.coordinator.data.get("status"), self.coordinator.data.get("fault")
        )
        return VacuumActivity(name) if name else None

    @property
    def fan_speed(self) -> str | None:
        return self.coordinator.profile.fan_label(self.coordinator.data.get("mode"))

    async def _async_run(self, name: str) -> None:
        action = self.coordinator.profile.action(name)
        if action is None:
            raise HomeAssistantError("This robot model does not support that")
        await self._async_send(self.coordinator.device.action, action)

    async def async_locate(self, **kwargs) -> None:
        await self._async_run("locate")

    async def async_start(self) -> None:
        await self._async_run("start")

    async def async_pause(self) -> None:
        await self._async_run("pause")

    async def async_stop(self, **kwargs) -> None:
        await self._async_run("stop")

    async def async_return_to_base(self, **kwargs) -> None:
        await self._async_run("return_home")

    async def async_set_fan_speed(self, fan_speed: str, **kwargs) -> None:
        profile = self.coordinator.profile
        value = profile.fan_value(fan_speed)
        if value is None:
            raise HomeAssistantError("Unknown fan speed")
        await self._async_send(self.coordinator.device.set_property, profile.properties["mode"], value)
