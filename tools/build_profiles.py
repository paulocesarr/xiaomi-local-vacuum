"""Builds api/profiles.json: what each Xiaomi robot vacuum model offers, from its public MIoT spec.

Development tool only. Nothing here runs inside Home Assistant and nothing is downloaded.

Inputs (both read as plain data, no code of either is imported or run):
  1. A folder with one MIoT spec per model, named "<model>.json", as published by miot-spec.org.
  2. The device table of Tasshack/dreame-vacuum (MIT, see THIRD_PARTY_NOTICES.md), only to read
     the per-model map decryption keys. It is parsed with ast and never executed.

Run with:  python3 -I tools/build_profiles.py <spec folder> <upstream dreame/const.py>

Only xiaomi.vacuum.c102gl was ever tried on a real robot. Every other profile is inferred
from the specification and is marked unverified.
"""

from __future__ import annotations

import ast
import base64
import json
import re
import sys
import zlib
from pathlib import Path

VERIFIED = "xiaomi.vacuum.c102gl"
OUT = Path(__file__).resolve().parent.parent / "custom_components/xiaomi_local_vacuum/api/profiles.json"

# Status of the Dreame firmware family, confirmed on the c102gl for the values it lists and
# taken from the upstream state list for the others. Spec words override it per model.
DREAME_STATUS = {
    **dict.fromkeys((1, 7, 11, 12, 23), "cleaning"),
    2: "idle",
    **dict.fromkeys((3, 21), "paused"),
    4: "error",
    **dict.fromkeys((5, 10), "returning"),
    **dict.fromkeys((6, 8, 9, 13, 19, 22), "docked"),
}

# Spec status words (lower case, spaces removed) to a Home Assistant vacuum activity.
# A word not listed here means "unknown": a wrong "cleaning" is worse than no state.
WORDS = {
    **dict.fromkeys(
        ("sweeping", "mopping", "sweepingandmopping", "building", "buildingmap", "mapping", "remoteclean", "remote"),
        "cleaning",
    ),
    **dict.fromkeys(("idle", "sleep"), "idle"),
    **dict.fromkeys(("paused", "mappingpause", "washbreak", "washingmoppause"), "paused"),
    "error": "error",
    **dict.fromkeys(
        ("gocharging", "gowash", "gowashing", "gochargebreak", "gochargebuildingmap", "backinstallmop", "backremovemop"),
        "returning",
    ),
    **dict.fromkeys(
        (
            "charging", "charged", "chargingcompleted", "chargedone", "breakcharging", "drying", "washing",
            "dustcollecting", "inthewash", "inthedry", "inthedust", "stationworking", "waterinspecting",
            "selfstationclean", "airdrypaused",
        ),
        "docked",
    ),
}

CHARGING_WORDS = {
    "charging": "charging",
    "notcharging": "not_charging",
    "gocharging": "going_to_charge",
    "notchargeable": "not_chargeable",
    "chargecomplet": "charged",
    "chargingfinish": "charged",
}

UNITS = {"seconds": "s", "minutes": "min", "hours": "h", "hour": "h", "days": "d", "percentage": "%"}

# role -> spec names "service.property", in order of preference.
READ = {
    "status": ["vacuum.status"],
    "fault": ["vacuum.fault"],
    "dry_left_time": ["vacuum.dry-left-time"],
    "battery_level": ["battery.battery-level"],
    "charging_state": ["battery.charging-state"],
    "cleaning_time": ["vacuum-extend.cleaning-time", "vacuum.cleaning-time", "sweep.cleaning-time"],
    "cleaned_area": ["vacuum-extend.cleaning-area", "vacuum.cleaning-area", "sweep.cleaning-area"],
    "water_tank": ["vacuum-extend.waterbox-status"],
    "task_status": ["vacuum-extend.task-status"],
    "resume_cleaning": ["vacuum-extend.break-point-restart", "vacuum.sweep-break-switch"],
    "carpet_boost": ["vacuum-extend.carpet-press", "vacuum.carpet-boost", "sweep.carpet-booster"],
    "wash_station": ["vacuum-extend.wash-station"],
    "child_lock": [
        "vacuum-extend.child-lock", "physical-controls-locked.physical-controls-locked", "sweep.child-lock",
    ],
    "do_not_disturb": ["do-not-disturb.enable", "no-disturb.no-disturb"],
    "volume": ["audio.volume", "alarm.volume"],
    "first_cleaning": ["clean-logs.first-clean-time"],
    "total_cleaning_time": [
        "clean-logs.total-clean-time", "vacuum.statistical-cleaning-duration", "clean.total-clean-time",
    ],
    "total_cleanings": ["clean-logs.total-clean-times", "vacuum.statistical-cleaning-times", "clean.total-clean-times"],
    "total_cleaned_area": ["clean-logs.total-clean-area", "vacuum.statistical-clean-area", "clean.total-clean-area"],
    "filter_life": ["filter.filter-life-level", "sweep.hypa-life"],
    "filter_hours": ["filter.filter-left-time", "sweep.hypa-hours"],
    "mop_life": ["mop.mop-life-level", "sweep.mop-life"],
    "mop_hours": ["mop.mop-left-time", "sweep.mop-hours"],
}
# These roles also exist in "sweep" with other names. Brushes in "brush-cleaner" are told apart below.
SWEEP_BRUSH = {
    "main_brush_life": "sweep.main-brush-life",
    "main_brush_hours": "sweep.main-brush-hours",
    "side_brush_life": "sweep.side-brush-life",
    "side_brush_hours": "sweep.side-brush-hours",
}

SWITCH_ROLES = ("resume_cleaning", "carpet_boost", "child_lock", "do_not_disturb")


def load_specs(folder: Path) -> dict[str, dict]:
    return {
        f.stem: json.loads(f.read_text(encoding="utf-8"))
        for f in sorted(folder.glob("*.vacuum.*.json"))
    }


def index(spec: dict) -> tuple[dict, dict, list]:
    """Return ({"service.property": (siid, piid, prop)}, {"service.action": (siid, aiid, action)}, brushes)."""
    props, actions, brushes = {}, {}, []
    for service in spec["services"]:
        name = service["type"].split(":")[3]
        for prop in service.get("properties", []):
            props.setdefault(f"{name}.{prop['type'].split(':')[3]}", (service["iid"], prop["iid"], prop))
        for action in service.get("actions", []):
            actions.setdefault(f"{name}.{action['type'].split(':')[3]}", (service["iid"], action["iid"], action))
        if name == "brush-cleaner":
            brushes.append(service)
    return props, actions, brushes


def readable(prop: dict) -> bool:
    return "read" in prop.get("access", [])


def writable(prop: dict) -> bool:
    return "write" in prop.get("access", [])


def values(prop: dict) -> dict[int, str]:
    return {v["value"]: str(v.get("description", "")).strip() for v in prop.get("value-list", [])}


def words(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower())


def unit_of(prop: dict, default: str | None) -> str | None:
    return UNITS.get(prop.get("unit", ""), default)


def fan_options(props: dict) -> tuple[str, list] | None:
    """The suction levels: (role source name, [[value, label], ...]) for the first suitable property."""
    for name in ("vacuum.mode", "vacuum.suction-level", "sweep.suction-state", "vacuum-extend.cleaning-mode"):
        found = props.get(name)
        if not found or not (readable(found[2]) and writable(found[2])):
            continue
        listed = values(found[2])
        # A mode list that talks about sweeping or mopping is a cleaning type, not a suction level.
        if len(listed) < 2 or any(re.search(r"sweep|mop", d, re.I) for d in listed.values()):
            continue
        return name, [[v, label_for(i, v, d, len(listed))] for i, (v, d) in enumerate(listed.items())]
    return None


QUAD = ("Quiet", "Standard", "Strong", "Turbo")
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "forth": 4, "five": 5}


def label_for(position: int, value: int, description: str, count: int) -> str:
    text = description
    if not text or not text.isascii():
        return QUAD[position] if count == 4 else f"Level {position + 1}"
    if text.lower().startswith("mode"):
        text = text[4:]
    if text.lower() == "close":
        return "Off"
    if text.lower() in NUMBER_WORDS:
        return f"Level {NUMBER_WORDS[text.lower()]}"
    return text


def water_options(props: dict, dreame: bool) -> tuple[str, list] | None:
    order = ("vacuum-extend.mop-mode", "vacuum.mop-water-output-level") if dreame else (
        "vacuum.mop-water-output-level", "sweep.water-state")
    for name in order:
        found = props.get(name)
        if not found or not (readable(found[2]) and writable(found[2])):
            continue
        listed = sorted(values(found[2]))
        if not listed and dreame and name == "vacuum-extend.mop-mode":
            # Upstream treats this Dreame property as 1 low, 2 medium, 3 high without listing it.
            listed = [1, 2, 3]
        keys = ("low", "medium", "high")
        if len(listed) == 3:
            return name, [[v, k] for v, k in zip(listed, keys)]
        if len(listed) == 4:
            return name, [[v, k] for v, k in zip(listed, ("off", *keys))]
    return None


def status_map(props: dict, dreame: bool) -> dict[str, str]:
    table = dict(DREAME_STATUS) if dreame else {}
    for value, word in values(props["vacuum.status"][2]).items():
        activity = WORDS.get(words(word))
        if activity:
            table[value] = activity
        else:
            table.pop(value, None)
    return {str(v): a for v, a in sorted(table.items())}


def charging_map(props: dict) -> dict[str, str]:
    found = props.get("battery.charging-state")
    table = {}
    if found:
        for value, word in values(found[2]).items():
            if state := CHARGING_WORDS.get(words(word)):
                table[str(value)] = state
    return table


def fault_means_error(props: dict, dreame: bool) -> bool:
    if dreame:
        return True
    listed = values(props["vacuum.fault"][2])
    return bool(re.search(r"no fault|none|normal", listed.get(0, ""), re.I))


def build(model: str, spec: dict, keys: dict[str, str]) -> dict:
    props, actions, brushes = index(spec)
    dreame = (
        actions.get("vacuum-extend.start-clean", (0, 0))[:2] == (4, 1)
        and props.get("vacuum-extend.clean-extend-data", (0, 0))[:2] == (4, 10)
    )
    roles: dict[str, list[int]] = {}
    units: dict[str, str] = {}

    def add(role: str, found, default_unit: str | None = None) -> None:
        if found and readable(found[2]):
            roles[role] = [found[0], found[1]]
            if unit := unit_of(found[2], default_unit):
                units[role] = unit

    for role, names in READ.items():
        for name in names:
            if name in props and readable(props[name][2]):
                add(role, props[name], "min" if role in ("cleaning_time", "total_cleaning_time") else None)
                break
    # Brushes: the services called "Side" are the side brush, the first other one is the main brush.
    mains = [b for b in brushes if "side" not in b.get("description", "").lower()]
    sides = [b for b in brushes if "side" in b.get("description", "").lower()]
    generic = [b for b in brushes if b not in mains and b not in sides]
    if not mains and generic:
        mains.append(generic.pop(0))
    if not sides and generic:
        sides.append(generic.pop(0))
    for part, service in (("main_brush", mains[:1]), ("side_brush", sides[:1])):
        for suffix, prop_name in (("life", "brush-life-level"), ("hours", "brush-left-time")):
            found = None
            if service:
                for prop in service[0].get("properties", []):
                    if prop["type"].split(":")[3] == prop_name:
                        found = (service[0]["iid"], prop["iid"], prop)
            found = found or props.get(SWEEP_BRUSH[f"{part}_{suffix}"])
            add(f"{part}_{suffix}", found, "h" if suffix == "hours" else None)
    for role in ("filter_hours", "mop_hours"):
        if role in roles:
            units.setdefault(role, "h")

    fan = fan_options(props)
    if fan:
        add("mode", props[fan[0]])
    water = water_options(props, dreame)
    if water:
        add("mop_water_level", props[water[0]])

    # Only on and off settings become switches; the others stay unused.
    for role in SWITCH_ROLES:
        found = next((props[n] for n in READ[role] if n in props), None)
        if role in roles and found:
            listed = values(found[2])
            if not (found[2].get("format") == "bool" or (listed and set(listed) <= {0, 1})):
                roles.pop(role)
    rewritable = [r for r in (*SWITCH_ROLES, "volume", "mode", "mop_water_level") if r in roles]
    rewritable = [
        r for r in rewritable
        if writable(next(p[2] for p in props.values() if [p[0], p[1]] == roles[r]))
    ]
    # A read only on/off value is still shown as a sensor-free setting: leave it out entirely.
    for role in SWITCH_ROLES:
        if role in roles and role not in rewritable:
            roles.pop(role)

    # Actions.
    have = {k: [v[0], v[1]] for k, v in actions.items()}
    plain = {k for k, v in actions.items() if not v[2].get("in")}

    def action(*names: str):
        return next((have[n] for n in names if n in plain), None)

    chosen: dict[str, list[int]] = {}
    chosen["start"] = action("vacuum.start-sweep")
    chosen["pause"] = action("vacuum.stop-sweeping") if dreame else action("vacuum.pause-sweeping")
    chosen["stop"] = action("vacuum-extend.stop-clean") if dreame else action("vacuum.stop-sweeping")
    chosen["return_home"] = action("battery.start-charge", "vacuum.stop-and-gocharge")
    chosen["locate"] = action("audio.position", "identify.identify")
    chosen["empty_dust_bin"] = action("vacuum.start-dust-arrest")
    chosen["wash_mop"] = action("vacuum.start-mop-wash")
    chosen["start_drying"] = action("vacuum.start-dry")
    chosen["stop_drying"] = action("vacuum.stop-dry")
    for key, part_actions, source in (
        ("reset_main_brush", "main", mains), ("reset_side_brush", "side", sides),
    ):
        if source:
            for act in source[0].get("actions", []):
                if act["type"].split(":")[3] == "reset-brush-life" and not act.get("in"):
                    chosen[key] = [source[0]["iid"], act["iid"]]
    chosen["reset_filter"] = action("filter.reset-filter-life")
    chosen["reset_mop"] = action("mop.reset-mop-life")
    # A reset needs the counter it resets.
    for key, role in (
        ("reset_main_brush", "main_brush_life"), ("reset_side_brush", "side_brush_life"),
        ("reset_filter", "filter_life"), ("reset_mop", "mop_life"),
    ):
        if role not in roles:
            chosen.pop(key, None)

    profile: dict = {
        "verified": model == VERIFIED,
        "layout": "dreame" if dreame else "other",
        "properties": roles,
        "actions": {k: v for k, v in chosen.items() if v},
        "activity": status_map(props, dreame),
        "charging": charging_map(props),
        "fault_is_error": fault_means_error(props, dreame),
        "units": units,
    }
    if fan:
        profile["fan"] = fan[1]
    if model == VERIFIED:
        # What to clean (vacuum-extend.cleaning-mode). The numbers depend on whether the robot lifts
        # its mops, which the spec does not say, so only the verified model has it. It lifts them,
        # and on such robots upstream reads the two lowest bits as 0 both, 1 mop only, 2 sweep only.
        roles["cleaning_mode"] = [4, 23]
        profile["cleaning_mode"] = [[2, "sweeping"], [1, "mopping"], [0, "sweeping_and_mopping"]]
    if water:
        profile["water"] = water[1]
    if "volume" in roles:
        rng = props["audio.volume" if "audio.volume" in props else "alarm.volume"][2].get("value-range")
        profile["volume_range"] = rng[:2] if rng else [0, 100]
    # Rooms, zones and the map need the Dreame start-clean action and a map object name.
    if dreame and "vacuum-extend.start-clean" in actions and "map.object-name" in props and fan and water:
        short = model.rpartition(".")[2]
        profile["map"] = {
            "property": [props["map.object-name"][0], props["map.object-name"][1]],
            "event": [4, 1],
            "iv": keys.get(short),
        }
        profile["start_custom"] = [4, 1]
        # Rooms are numbered 1 on robots with per-room settings. The property that says so.
        # The verified robot has the rule fixed, so it is not probed.
        if model != VERIFIED and "vacuum-extend.custom-enable" in props:
            profile["properties"]["custom_clean"] = [props["vacuum-extend.custom-enable"][0], props["vacuum-extend.custom-enable"][1]]
        profile["room_order"] = "one" if model == VERIFIED else "auto"
    return profile


def read_keys(const_path: Path) -> dict[str, str]:
    """Model name (short) to map key, from the upstream table. The table is parsed, never run."""
    blob = None
    for node in ast.parse(const_path.read_text(encoding="utf-8")).body:
        target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0] if isinstance(node, ast.Assign) else None
        if getattr(target, "id", "") == "DEVICE_INFO":
            blob = ast.literal_eval(node.value)
    text = zlib.decompressobj(zlib.MAX_WBITS | 32).decompress(base64.b64decode(blob), 20_000_000)
    devices, _, key_list, models = json.loads(text)
    found = {}
    for short, row_index in models.items():
        row = devices[row_index]
        if row and len(row) == 4 and 0 <= row[3] < len(key_list) and key_list[row[3]]:
            found[short] = key_list[row[3]]
    return found


def main() -> None:
    specs = load_specs(Path(sys.argv[1]))
    keys = read_keys(Path(sys.argv[2]))
    profiles = {model: build(model, spec, keys) for model, spec in specs.items()}
    document = {
        "_source": (
            "Generated by tools/build_profiles.py from the public MIoT specifications (miot-spec.org) "
            "and the map keys of Tasshack/dreame-vacuum (MIT, see THIRD_PARTY_NOTICES.md). "
            "Only xiaomi.vacuum.c102gl is verified on a real robot."
        ),
        "models": profiles,
    }
    OUT.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(len(profiles), "models,", sum(1 for p in profiles.values() if "map" in p), "with a map")


if __name__ == "__main__":
    main()
