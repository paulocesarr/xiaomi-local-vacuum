"""What one robot model offers: its properties, actions, suction levels and so on.

The profiles come from api/profiles.json, which tools/build_profiles.py generates from the
public MIoT specification of each model. Only the xiaomi.vacuum.c102gl was tried on a real robot.
The others are inferred from the specification, so they are marked as not verified.

The file is read once, when this module is imported. Home Assistant imports integration modules
in a worker thread, so the event loop is never blocked by it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

MODEL = "xiaomi.vacuum.c102gl"

_DOCUMENT = json.loads((Path(__file__).with_name("profiles.json")).read_text(encoding="utf-8"))


@dataclass(frozen=True, repr=False)
class Profile:
    model: str
    raw: dict

    @property
    def verified(self) -> bool:
        return bool(self.raw["verified"])

    @property
    def properties(self) -> dict[str, tuple[int, int]]:
        """Role name to (siid, piid), for the properties read from the robot."""
        return {role: (ids[0], ids[1]) for role, ids in self.raw["properties"].items()}

    def action(self, name: str) -> tuple[int, int] | None:
        ids = self.raw["actions"].get(name)
        return (ids[0], ids[1]) if ids else None

    @property
    def actions(self) -> dict[str, tuple[int, int]]:
        return {name: (ids[0], ids[1]) for name, ids in self.raw["actions"].items()}

    @property
    def units(self) -> dict[str, str]:
        return self.raw["units"]

    @property
    def volume_range(self) -> tuple[int, int]:
        low, high = self.raw.get("volume_range", (0, 100))
        return low, high

    # Suction levels. Empty for a robot without a writable level.
    @property
    def fan(self) -> list[tuple[int, str]]:
        return [(value, label) for value, label in self.raw.get("fan", [])]

    def fan_label(self, value) -> str | None:
        return next((label for number, label in self.fan if number == value), None)

    def fan_value(self, label: str) -> int | None:
        return next((number for number, name in self.fan if name == label), None)

    # Water level of the mop, with the names Home Assistant shows.
    @property
    def water(self) -> list[tuple[int, str]]:
        return [(value, key) for value, key in self.raw.get("water", [])]

    def water_key(self, value) -> str | None:
        return next((key for number, key in self.water if number == value), None)

    def water_value(self, key: str) -> int | None:
        return next((number for number, name in self.water if name == key), None)

    # What to clean: sweep only, mop only or both. The robot keeps other station settings in the
    # higher bits of the same value, so only the bits of the mode are read and replaced.
    @property
    def cleaning_modes(self) -> list[tuple[int, str]]:
        return [(value, key) for value, key in self.raw.get("cleaning_mode", [])]

    def cleaning_mode_key(self, raw) -> str | None:
        if not isinstance(raw, int) or isinstance(raw, bool):
            return None
        return next((key for number, key in self.cleaning_modes if number == raw & CLEANING_MODE_BITS), None)

    def cleaning_mode_value(self, key: str, raw) -> int | None:
        """The value to write for the mode, keeping the other bits of the current value."""
        number = next((number for number, name in self.cleaning_modes if name == key), None)
        if number is None or not isinstance(raw, int) or isinstance(raw, bool):
            return None
        return (raw & ~CLEANING_MODE_BITS) | number

    @property
    def charging(self) -> dict[int, str]:
        return {int(value): state for value, state in self.raw["charging"].items()}

    def activity_for(self, status, fault) -> str | None:
        """The vacuum activity for the raw values. A fault wins over the status where the model reports one."""
        if self.raw["fault_is_error"] and isinstance(fault, int) and not isinstance(fault, bool) and fault > 0:
            return "error"
        # Only a whole number is a status. A text such as "13" is not one.
        if not isinstance(status, int) or isinstance(status, bool):
            return None
        return self.raw["activity"].get(str(status))

    # Rooms, zones and the map: only robots that take the Dreame start-clean action.
    @property
    def has_map(self) -> bool:
        return "map" in self.raw

    @property
    def map_property(self) -> tuple[int, int] | None:
        return tuple(self.raw["map"]["property"]) if self.has_map else None

    @property
    def map_event(self) -> tuple[int, int] | None:
        return tuple(self.raw["map"]["event"]) if self.has_map else None

    @property
    def map_iv(self) -> str | None:
        return self.raw["map"].get("iv") if self.has_map else None

    @property
    def start_custom(self) -> tuple[int, int] | None:
        ids = self.raw.get("start_custom")
        return (ids[0], ids[1]) if ids else None

    def room_clean_params(self, room_ids: list[int], suction: int, water: int, per_room_settings: bool) -> list[dict]:
        """Parameters of start-clean for rooms, with the work mode set to "cleaning rooms"."""
        # Each room is [id, times, suction, water, order]. Robots with per-room settings want order 1
        # for every room (upstream says another value breaks them). Others take the position.
        selects = [
            [room, 1, suction, water, 1 if per_room_settings else position]
            for position, room in enumerate(room_ids, start=1)
        ]
        return [
            {"piid": 1, "value": WORK_MODE_ROOMS},
            {"piid": 10, "value": json.dumps({"selects": selects}, separators=(",", ":"))},
        ]

    def per_room_settings(self, data: dict) -> bool:
        """Whether the robot has per-room settings. Fixed for the verified model, probed for the others."""
        return self.raw.get("room_order") == "one" or data.get("custom_clean") is not None

    @staticmethod
    def zone_clean_params(zone: list[int], suction: int, water: int) -> list[dict]:
        """One rectangle in robot coordinates, cleaned once. Each area is [x0, y0, x1, y1, times, suction, water]."""
        areas = [[*zone, 1, suction, water]]
        return [
            {"piid": 1, "value": WORK_MODE_ZONE},
            {"piid": 10, "value": json.dumps({"areas": areas}, separators=(",", ":"))},
        ]


# The two lowest bits of the Dreame cleaning-mode property hold the mode itself.
CLEANING_MODE_BITS = 0x03

# Work modes of start-clean (upstream values).
WORK_MODE_ROOMS = 18
WORK_MODE_ZONE = 19

PROFILES: dict[str, Profile] = {model: Profile(model, raw) for model, raw in _DOCUMENT["models"].items()}


def profile_for(model: str | None) -> Profile | None:
    return PROFILES.get(model or "")
