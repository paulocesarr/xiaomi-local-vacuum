"""The profile of the verified robot must equal what was confirmed on the real robot.

The values below are frozen copies of the constants the integration used before profiles existed.
If this fails, the generator (tools/build_profiles.py) is wrong, not these values.
"""

import json
import unittest
from pathlib import Path

PROFILES = Path(__file__).resolve().parent.parent / "custom_components/xiaomi_local_vacuum/api/profiles.json"
MODEL = "xiaomi.vacuum.c102gl"

PROPERTIES = {
    "status": (2, 1), "fault": (2, 2), "mode": (2, 3), "dry_left_time": (2, 5),
    "battery_level": (3, 1), "charging_state": (3, 2), "cleaning_time": (4, 2), "cleaned_area": (4, 3),
    "mop_water_level": (4, 5), "water_tank": (4, 6), "task_status": (4, 7), "resume_cleaning": (4, 11),
    "carpet_boost": (4, 12), "wash_station": (4, 25), "child_lock": (4, 27), "do_not_disturb": (5, 1),
    "volume": (7, 1), "main_brush_hours": (9, 1), "main_brush_life": (9, 2), "side_brush_hours": (10, 1),
    "side_brush_life": (10, 2), "filter_life": (11, 1), "filter_hours": (11, 2), "first_cleaning": (12, 1),
    "total_cleaning_time": (12, 2), "total_cleanings": (12, 3), "total_cleaned_area": (12, 4),
    "mop_life": (18, 1), "mop_hours": (18, 2),
    # Added after the others, from upstream: not yet confirmed on the real robot.
    "cleaning_mode": (4, 23),
}
ACTIONS = {
    "start": (2, 1), "pause": (2, 2), "stop": (4, 2), "return_home": (3, 1), "locate": (7, 1),
    "empty_dust_bin": (2, 4), "wash_mop": (2, 6), "start_drying": (2, 8), "stop_drying": (2, 9),
    "reset_main_brush": (9, 1), "reset_side_brush": (10, 1), "reset_filter": (11, 1), "reset_mop": (18, 1),
}
ACTIVITY = {
    **dict.fromkeys((1, 7, 11, 12, 23), "cleaning"), 2: "idle", **dict.fromkeys((3, 21), "paused"), 4: "error",
    **dict.fromkeys((5, 10), "returning"), **dict.fromkeys((6, 8, 9, 13, 19, 22), "docked"),
}


class VerifiedProfile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.all = json.loads(PROFILES.read_text(encoding="utf-8"))["models"]
        cls.profile = cls.all[MODEL]

    def test_properties(self):
        self.assertEqual({k: tuple(v) for k, v in self.profile["properties"].items()}, PROPERTIES)

    def test_actions(self):
        self.assertEqual({k: tuple(v) for k, v in self.profile["actions"].items()}, ACTIONS)

    def test_fan_speeds(self):
        self.assertEqual(self.profile["fan"], [[0, "Silent"], [1, "Basic"], [2, "Strong"], [3, "Full Speed"]])

    def test_water_levels(self):
        self.assertEqual(self.profile["water"], [[1, "low"], [2, "medium"], [3, "high"]])

    def test_cleaning_modes(self):
        # Robots that lift their mops: 0 both, 1 mop only, 2 sweep only (upstream).
        self.assertEqual(self.profile["cleaning_mode"], [[2, "sweeping"], [1, "mopping"], [0, "sweeping_and_mopping"]])

    def test_cleaning_mode_only_on_the_verified_model(self):
        self.assertEqual([m for m, p in self.all.items() if "cleaning_mode" in p], [MODEL])

    def test_status_and_charging(self):
        self.assertEqual({int(k): v for k, v in self.profile["activity"].items()}, ACTIVITY)
        self.assertEqual(self.profile["charging"], {"1": "charging", "2": "not_charging", "5": "going_to_charge"})
        self.assertTrue(self.profile["fault_is_error"])

    def test_rooms_and_map(self):
        self.assertEqual(self.profile["start_custom"], [4, 1])
        self.assertEqual(self.profile["room_order"], "one")
        self.assertEqual(self.profile["map"], {"property": [6, 3], "event": [4, 1], "iv": "OFULk9To37qRdXY3"})
        self.assertTrue(self.profile["verified"])

    def test_only_one_model_is_verified(self):
        self.assertEqual([m for m, p in self.all.items() if p["verified"]], [MODEL])

    def test_every_model_has_basic_control(self):
        for model, profile in self.all.items():
            with self.subTest(model=model):
                self.assertIn("status", profile["properties"])
                self.assertIn("start", profile["actions"])

    def test_maps_only_where_rooms_can_be_sent(self):
        for model, profile in self.all.items():
            with self.subTest(model=model):
                if "map" in profile:
                    self.assertEqual(profile["layout"], "dreame")
                    self.assertIn("fan", profile)
                    self.assertIn("water", profile)


if __name__ == "__main__":
    unittest.main()
