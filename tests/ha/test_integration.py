"""Runs the integration inside a real Home Assistant core. The cloud and the robot are faked.

Run with: .venv-ha/bin/python -m unittest discover -s tests/ha -v
No third-party test plugin is used: none matched this Home Assistant release.
"""

import asyncio
import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiohttp
import probatio

from homeassistant import auth, bootstrap, config_entries, loader
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from custom_components.xiaomi_local_vacuum import card, map_coordinator  # noqa: E402
from homeassistant.components.vacuum import VacuumEntityFeature  # noqa: E402
from custom_components.xiaomi_local_vacuum.api import const, profile  # noqa: E402
from custom_components.xiaomi_local_vacuum.api.vacuum_map import VacuumMap  # noqa: E402
from custom_components.xiaomi_local_vacuum.api.cloud import QrLogin, Session, XiaomiCloud  # noqa: E402
from custom_components.xiaomi_local_vacuum.api.errors import AuthError, CloudError, LocalError  # noqa: E402
from custom_components.xiaomi_local_vacuum.api.miio import MiioDevice  # noqa: E402
from custom_components.xiaomi_local_vacuum.const import DOMAIN  # noqa: E402
from custom_components.xiaomi_local_vacuum.diagnostics import async_get_config_entry_diagnostics  # noqa: E402

DATA = {
    "server": "de",
    "user_id": "SECRET-USER",
    "ssecurity": "SECRET-SSEC",
    "service_token": "SECRET-SERVICE",
    "did": "424242",
    "local_ip": "192.168.1.20",
    "device_token": "ab" * 16,
}
# 2026-12-06: frozen copies of what was confirmed on the real robot, so the profile cannot drift unseen.
ACTION_START, ACTION_PAUSE, ACTION_STOP, ACTION_RETURN_HOME = (2, 1), (2, 2), (4, 2), (3, 1)
ACTION_LOCATE, ACTION_START_CUSTOM, MODE_PROPERTY = (7, 1), (4, 1), (2, 3)
STATION_ACTIONS = {"empty_dust_bin": (2, 4), "wash_mop": (2, 6), "start_drying": (2, 8), "stop_drying": (2, 9)}
RESET_ACTIONS = ("reset_main_brush", "reset_side_brush", "reset_filter", "reset_mop")
ROBOT = {"did": 424242, "model": const.MODEL, "localip": "192.168.1.20", "token": "ab" * 16}
ROOMS = {"2": "Room 2", "7": "Kitchen"}
VALUES = {
    **dict.fromkeys(profile.PROFILES[const.MODEL].properties, 1),
    "status": 13,
    "fault": 0,
    "mode": 2,
    "battery_level": 100,
    "charging_state": 2,
    "do_not_disturb": False,
    "volume": 40,
    "first_cleaning": 1700000000,
    # Mop only, with other station settings in the higher bits.
    "cleaning_mode": 0x0A0F01,
    # Refused by this fake robot, so no entity may appear for it.
    "carpet_boost": None,
}


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        (Path(folder.name) / "custom_components").symlink_to(ROOT / "custom_components")
        self.hass = hass = HomeAssistant(folder.name)
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await bootstrap.async_load_base_functionality(hass)
        hass.auth = await auth.auth_manager_from_config(hass, [], [])
        self.assertTrue(await async_setup_component(hass, "homeassistant", {}))
        # The image platform needs "http". It gets a free loopback port, so nothing else is disturbed.
        with socket.socket() as probe_socket:
            probe_socket.bind(("127.0.0.1", 0))
            port = probe_socket.getsockname()[1]
        self.assertTrue(
            await async_setup_component(hass, "http", {"http": {"server_host": ["127.0.0.1"], "server_port": port}})
        )
        self.port = port
        await hass.async_start()
        self.addAsyncCleanup(hass.async_stop, force=True)

        # A cloud where the QR code is confirmed when a test sets the event.
        self.confirmed = confirmed = asyncio.Event()

        async def finish(cloud, login, wait=10):
            await confirmed.wait()
            cloud.session = Session("SECRET-USER", "SECRET-SSEC", "SECRET-SERVICE")
            return cloud.session

        # HA's real HTTP session needs zeroconf and network. The cloud is faked, so none is needed.
        for module in ("config_flow.async_create_clientsession", "map_coordinator.async_get_clientsession"):
            patcher = patch(f"custom_components.{DOMAIN}.{module}")
            patcher.start()
            self.addCleanup(patcher.stop)

        login = QrLogin("https://account.xiaomi.com/qr", "https://x.mi.com/lp", float("inf"))
        self.find_vacuums = self.fake(XiaomiCloud, "find_vacuums", AsyncMock(return_value=[ROBOT]))
        self.fake(XiaomiCloud, "start_qr_login", AsyncMock(return_value=login))
        self.fake(XiaomiCloud, "finish_qr_login", finish)
        self.read = self.fake(MiioDevice, "get_properties", return_value=dict(VALUES))
        self.action = self.fake(MiioDevice, "action")
        self.map_objects = self.fake(XiaomiCloud, "map_objects", AsyncMock(return_value=["a/b,dummy"]))
        self.download = self.fake(XiaomiCloud, "download_object", AsyncMock(return_value=b"file"))
        self.draw = self.fake(map_coordinator, "map_from_download", return_value=VacuumMap(b"PNG", dict(ROOMS)))
        self.set_property = self.fake(MiioDevice, "set_property")

    def fake(self, target, name, new=None, **kwargs):
        patcher = patch.object(target, name, new, **kwargs) if new is not None else patch.object(target, name, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    async def init_flow(self):
        return await self.hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})

    async def submit(self, result, data=None):
        return await self.hass.config_entries.flow.async_configure(result["flow_id"], data or {})

    async def confirm_scan(self):
        self.confirmed.set()
        await asyncio.sleep(0.05)

    async def add_entry(self):
        """Set the integration up through its own flow."""
        result = await self.submit(await self.init_flow(), {"server": "de"})
        await self.confirm_scan()
        result = await self.submit(result)
        await self.hass.async_block_till_done()
        return result["result"]

    def entity_id(self, platform, unique_id):
        return er.async_get(self.hass).async_get_entity_id(platform, DOMAIN, unique_id)

    async def test_qr_flow_creates_the_entry(self):
        result = await self.init_flow()
        self.assertEqual(result["step_id"], "user")
        # The frontend receives every form serialised, which running the flow alone does not do.
        form = probatio.to_field_list(result["data_schema"], custom_serializer=cv.custom_serializer)
        self.assertEqual(form[0]["name"], "server")
        result = await self.submit(result, {"server": "de"})
        form = probatio.to_field_list(result["data_schema"], custom_serializer=cv.custom_serializer)
        self.assertEqual(form[0]["selector"]["qr_code"]["data"], "https://account.xiaomi.com/qr")

        result = await self.submit(result)
        self.assertEqual(result["errors"], {"base": "not_confirmed"})
        await self.confirm_scan()
        result = await self.submit(result)
        self.assertIs(result["type"], FlowResultType.CREATE_ENTRY)
        self.assertEqual(result["data"], {**DATA, "model": const.MODEL})
        await self.hass.async_block_till_done()
        self.assertIs(result["result"].state, config_entries.ConfigEntryState.LOADED)

    async def test_entry_made_before_models_were_stored_is_the_c102gl(self):
        entry = await self.add_entry()
        data = dict(entry.data)
        del data["model"]
        self.hass.config_entries.async_update_entry(entry, data=data)
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertIs(entry.state, config_entries.ConfigEntryState.LOADED)
        self.assertEqual(entry.runtime_data.profile.model, const.MODEL)
        self.assertEqual(entry.title, "Xiaomi Robot Vacuum X20+")

    async def test_unknown_model_does_not_load(self):
        entry = await self.add_entry()
        self.hass.config_entries.async_update_entry(entry, data={**entry.data, "model": "acme.vacuum.x1"})
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertIs(entry.state, config_entries.ConfigEntryState.SETUP_ERROR)

    async def add_other(self, model, values):
        """Set up a robot of another model. Its answers are those of the fake robot."""
        self.find_vacuums.return_value = [{**ROBOT, "model": model, "name": "Hall robot"}]
        self.read.return_value = values
        return await self.add_entry()

    async def test_other_layout_model_gets_only_what_it_offers(self):
        # 2026-12-06: the ov71gl numbers its states differently, has no map and has a pause action.
        other = profile.PROFILES["xiaomi.vacuum.ov71gl"]
        values = dict.fromkeys(other.properties)
        values.update(status=4, fault=0, mode=3, battery_level=70, charging_state=1, cleaning_time=600, mop_water_level=2)
        entry = await self.add_other("xiaomi.vacuum.ov71gl", values)
        self.assertIs(entry.state, config_entries.ConfigEntryState.LOADED)
        self.assertEqual(entry.title, "Hall robot")
        self.assertIsNone(entry.runtime_data.map)
        self.assertIsNone(self.entity_id("image", "424242_map"))
        state = self.hass.states.get(self.entity_id("vacuum", "424242"))
        self.assertEqual((state.state, state.attributes["fan_speed"]), ("cleaning", "Strong"))
        self.assertEqual(state.attributes["fan_speed_list"], ["Silent", "Basic", "Strong", "Full Speed"])
        features = state.attributes["supported_features"]
        self.assertTrue(features & 4 and features & 8 and features & 16)  # pause, stop, return to base
        self.assertFalse(features & VacuumEntityFeature.CLEAN_AREA)  # no clean area without a map
        # The time came in seconds on this model.
        time_state = self.hass.states.get(self.entity_id("sensor", "424242_cleaning_time"))
        self.assertEqual(time_state.attributes["unit_of_measurement"], "s")
        self.assertEqual(self.hass.states.get(self.entity_id("select", "424242_mop_water_level")).state, "medium")
        # No drying start action exists in its specification, so no button.
        self.assertIsNotNone(self.entity_id("button", "424242_wash_mop"))
        self.assertIsNone(self.entity_id("button", "424242_start_drying"))
        # Writing goes to this model's own property numbers.
        await self.hass.services.async_call(
            "vacuum", "set_fan_speed", {"entity_id": self.entity_id("vacuum", "424242"), "fan_speed": "Silent"}, blocking=True
        )
        self.set_property.assert_called_with(other.properties["mode"], 1)
        await self.hass.services.async_call(
            "vacuum", "pause", {"entity_id": self.entity_id("vacuum", "424242")}, blocking=True
        )
        self.action.assert_called_with(other.action("pause"))
        # Rooms cannot be cleaned without a readable map.
        with self.assertRaises(HomeAssistantError):
            await self.hass.services.async_call(
                DOMAIN, "clean_rooms", {"entity_id": self.entity_id("vacuum", "424242"), "rooms": ["1"]}, blocking=True
            )

    async def test_basic_model_without_pause_or_fan(self):
        other = profile.PROFILES["dreame.vacuum.ma1808"]
        values = dict.fromkeys(other.properties)
        values.update(status=6, fault=0, battery_level=100)
        entry = await self.add_other("dreame.vacuum.ma1808", values)
        self.assertIs(entry.state, config_entries.ConfigEntryState.LOADED)
        state = self.hass.states.get(self.entity_id("vacuum", "424242"))
        self.assertEqual(state.state, "docked")
        self.assertNotIn("fan_speed_list", state.attributes)
        self.assertFalse(state.attributes["supported_features"] & 4)  # no pause on this model
        with self.assertRaises(HomeAssistantError):
            await self.hass.services.async_call(
                "vacuum", "pause", {"entity_id": self.entity_id("vacuum", "424242")}, blocking=True
            )

    async def test_other_dreame_model_gets_rooms_and_its_own_map_key(self):
        other = profile.PROFILES["dreame.vacuum.r2254"]
        values = dict.fromkeys(other.properties)
        values.update(status=6, fault=0, mode=1, mop_water_level=2, custom_clean=None)
        entry = await self.add_other("dreame.vacuum.r2254", values)
        self.assertIs(entry.state, config_entries.ConfigEntryState.LOADED)
        self.draw.assert_called_once_with(b"file", "dummy", "en", other.map_iv)
        self.assertNotEqual(other.map_iv, "OFULk9To37qRdXY3")
        await self.hass.services.async_call(
            DOMAIN, "clean_rooms", {"entity_id": self.entity_id("vacuum", "424242"), "rooms": ["7", "2"]}, blocking=True
        )
        ids, params = self.action.call_args.args
        self.assertEqual(ids, other.start_custom)
        # The robot did not answer the per-room property, so rooms are numbered by position.
        self.assertIn("[[7,1,1,2,1],[2,1,1,2,2]]", params[1]["value"])

    async def test_closing_the_flow_stops_polling(self):
        result = await self.submit(await self.init_flow(), {"server": "de"})
        flow = self.hass.config_entries.flow._progress[result["flow_id"]]
        self.hass.config_entries.flow.async_abort(result["flow_id"])
        await asyncio.sleep(0.05)
        self.assertTrue(flow._poll.cancelled())

    async def test_entities_and_commands(self):
        entry = await self.add_entry()
        vacuum = self.entity_id("vacuum", "424242")
        state = self.hass.states.get(vacuum)
        self.assertEqual((state.state, state.attributes["fan_speed"]), ("docked", "Strong"))
        self.assertEqual(self.hass.states.get(self.entity_id("sensor", "424242_battery")).state, "100")

        async def call(service, **data):
            await self.hass.services.async_call("vacuum", service, {"entity_id": vacuum, **data}, blocking=True)

        for service, expected in (
            ("start", ACTION_START),
            ("pause", ACTION_PAUSE),
            ("stop", ACTION_STOP),
            ("return_to_base", ACTION_RETURN_HOME),
        ):
            await call(service)
            self.action.assert_called_with(expected)
        await call("set_fan_speed", fan_speed="Silent")
        self.set_property.assert_called_with(MODE_PROPERTY, 0)

        self.action.side_effect = LocalError("no reply from the robot")
        with self.assertRaises(HomeAssistantError):
            await call("start")
        self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))

    async def test_settings_sensors_and_buttons(self):
        await self.add_entry()

        def state(platform, key):
            return self.hass.states.get(self.entity_id(platform, f"424242_{key}")).state

        self.assertEqual(state("sensor", "charging_state"), "not_charging")
        self.assertEqual(state("sensor", "main_brush_life"), "1")
        self.assertEqual(state("binary_sensor", "water_tank"), "on")
        self.assertEqual(state("select", "mop_water_level"), "low")
        self.assertEqual(state("select", "cleaning_mode"), "mopping")
        self.assertEqual(state("number", "volume"), "40")
        self.assertEqual(state("switch", "child_lock"), "on")
        self.assertIsNone(self.entity_id("switch", "424242_carpet_boost"))

        async def call(platform, service, key, **data):
            target = {"entity_id": self.entity_id(platform, f"424242_{key}")}
            await self.hass.services.async_call(platform, service, {**target, **data}, blocking=True)

        for args, expected in (
            (("switch", "turn_off", "child_lock"), ((4, 27), 0)),
            (("switch", "turn_on", "do_not_disturb"), ((5, 1), True)),
        ):
            await call(*args)
            self.set_property.assert_called_with(*expected)
        await call("select", "select_option", "mop_water_level", option="high")
        self.set_property.assert_called_with((4, 5), 3)
        await call("select", "select_option", "cleaning_mode", option="sweeping")
        self.set_property.assert_called_with((4, 23), 0x0A0F02)
        # 2026-12-21: a second change within the 10 second refresh cooldown is shown at once,
        # although the full read that confirms it has not run yet (this fake robot still
        # answers the old values).
        await call("select", "select_option", "cleaning_mode", option="sweeping_and_mopping")
        self.set_property.assert_called_with((4, 23), 0x0A0F00)
        self.assertEqual(state("select", "cleaning_mode"), "sweeping_and_mopping")
        await call("switch", "turn_on", "child_lock")
        self.assertEqual(state("switch", "child_lock"), "on")
        await call("number", "set_value", "volume", value=70)
        self.set_property.assert_called_with((7, 1), 70)
        for key, action in STATION_ACTIONS.items():
            await call("button", "press", key)
            self.action.assert_called_with(action)
        await self.hass.services.async_call(
            "vacuum", "locate", {"entity_id": self.entity_id("vacuum", "424242")}, blocking=True
        )
        self.action.assert_called_with(ACTION_LOCATE)

        # Counter resets cannot be undone, so they start disabled.
        registry = er.async_get(self.hass)
        for key in RESET_ACTIONS:
            self.assertIsNotNone(registry.async_get(self.entity_id("button", f"424242_{key}")).disabled_by, key)

    async def test_rooms_can_be_cleaned(self):
        await self.add_entry()
        vacuum_id = self.entity_id("vacuum", "424242")
        vacuum = self.hass.data["entity_components"]["vacuum"].get_entity(vacuum_id)
        segments = await vacuum.async_get_segments()
        self.assertEqual([(s.id, s.name) for s in segments], [("2", "Room 2"), ("7", "Kitchen")])

        await vacuum.async_clean_segments(["7"])
        self.action.assert_called_once_with(
            ACTION_START_CUSTOM,
            [{"piid": 1, "value": 18}, {"piid": 10, "value": '{"selects":[[7,1,2,1,1]]}'}],
        )
        self.action.reset_mock()
        for wrong in (["99"], []):
            with self.assertRaises(HomeAssistantError):
                await vacuum.async_clean_segments(wrong)
        self.action.assert_not_called()

    async def test_clean_rooms_action_and_map_attributes(self):
        self.draw.return_value = VacuumMap(b"PNG", dict(ROOMS), {"7": "M0 0h1v1h-1z"}, (4, 2))
        entry = await self.add_entry()
        vacuum_id = self.entity_id("vacuum", "424242")

        async def clean(rooms):
            await self.hass.services.async_call(
                DOMAIN, "clean_rooms", {"entity_id": vacuum_id, "rooms": rooms}, blocking=True
            )

        await clean(["7", "2"])
        self.action.assert_called_once_with(
            ACTION_START_CUSTOM,
            [{"piid": 1, "value": 18}, {"piid": 10, "value": '{"selects":[[7,1,2,1,1],[2,1,2,1,1]]}'}],
        )
        self.action.reset_mock()
        for wrong in (["99"], []):
            with self.assertRaises(Exception):
                await clean(wrong)
        self.action.assert_not_called()

        image = self.entity_id("image", "424242_map")
        attributes = self.hass.states.get(image).attributes
        self.assertEqual((attributes["rooms"], attributes["room_shapes"]), (ROOMS, {"7": "M0 0h1v1h-1z"}))
        self.assertEqual(attributes["shape_size"], [4, 2])
        # The shapes are part of the saved copy.
        self.map_objects.side_effect = CloudError("offline")
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(self.hass.states.get(image).attributes["room_shapes"], {"7": "M0 0h1v1h-1z"})

    async def test_clean_zone_action(self):
        self.draw.return_value = VacuumMap(
            b"PNG", dict(ROOMS), {}, (40, 20), (50, 0, -1000, 0, -50, 500)
        )
        entry = await self.add_entry()
        vacuum_id = self.entity_id("vacuum", "424242")
        image = self.entity_id("image", "424242_map")
        state = self.hass.states.get(image)
        self.assertEqual(state.attributes["zone_min_size"], 3)

        async def clean(zone, map_date=state.state):
            await self.hass.services.async_call(
                DOMAIN, "clean_zone", {"entity_id": vacuum_id, "zone": zone, "map_date": map_date}, blocking=True
            )

        await clean([30, 15, 0, 5])
        self.action.assert_called_once_with(
            ACTION_START_CUSTOM,
            [{"piid": 1, "value": 19}, {"piid": 10, "value": '{"areas":[[-1000,-250,500,250,1,2,1]]}'}],
        )
        self.action.reset_mock()
        for arguments in (
            ([0, 0, 1, 10],),  # too small
            ([0, 0, 99, 10],),  # off the map
            ([0, 0, 10],),  # not a rectangle
            ([0, 0, 10, 10], "2020-01-01T00:00:00+00:00"),  # drawn on another map
        ):
            with self.assertRaises(Exception, msg=arguments):
                await clean(*arguments)
        self.action.assert_not_called()
        # Zones still work with the saved copy.
        self.map_objects.side_effect = CloudError("offline")
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done(wait_background_tasks=True)
        await clean([30, 15, 0, 5])
        self.action.assert_called_once()

    async def test_vacuum_area_service_reaches_the_robot(self):
        await self.add_entry()
        vacuum_id = self.entity_id("vacuum", "424242")
        er.async_get(self.hass).async_update_entity_options(
            vacuum_id, "vacuum", {"area_mapping": {"kitchen": ["7"]}}
        )
        await self.hass.services.async_call(
            "vacuum", "clean_area", {"entity_id": vacuum_id, "cleaning_area_id": ["kitchen"]}, blocking=True
        )
        self.assertEqual(self.action.call_args.args[0], ACTION_START_CUSTOM)

    async def test_map_image(self):
        entry = await self.add_entry()
        image = self.entity_id("image", "424242_map")
        self.assertNotEqual(self.hass.states.get(image).state, "unknown")
        coordinator = entry.runtime_data.map
        self.assertEqual(coordinator.data.png, b"PNG")
        self.draw.assert_called_once_with(b"file", "dummy", "en", "OFULk9To37qRdXY3")  # language, map key
        # The same newest file is not downloaded again.
        await coordinator.async_refresh()
        self.assertEqual(self.download.await_count, 1)

    async def test_saved_map_works_after_a_restart_without_cloud(self):
        entry = await self.add_entry()
        image = self.entity_id("image", "424242_map")
        saved_at = self.hass.states.get(image).state
        self.map_objects.side_effect = CloudError("offline")
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done(wait_background_tasks=True)

        coordinator = entry.runtime_data.map
        self.assertFalse(coordinator.last_update_success)
        self.assertEqual((coordinator.data.png, coordinator.data.rooms), (b"PNG", ROOMS))
        # Still available, and dated when it was downloaded.
        self.assertEqual(self.hass.states.get(image).state, saved_at)
        vacuum = self.hass.data["entity_components"]["vacuum"].get_entity(self.entity_id("vacuum", "424242"))
        await vacuum.async_clean_segments(["7"])
        self.assertEqual(self.action.call_args.args[0], ACTION_START_CUSTOM)

        file = Path(self.hass.config.path(".storage", f"{DOMAIN}.{entry.entry_id}.map"))
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        await self.hass.config_entries.async_remove(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertFalse(file.exists())

    async def test_card_is_served_and_registered_once(self):
        self.hass.config.components.add("frontend")
        with patch("homeassistant.components.frontend.add_extra_js_url") as add:
            entry = await self.add_entry()
            await self.hass.config_entries.async_reload(entry.entry_id)
            await self.hass.async_block_till_done()
        add.assert_called_once_with(self.hass, f"{card.CARD_URL}?v=0.5.5")
        client_url = f"http://127.0.0.1:{self.port}{card.CARD_URL}"
        async with aiohttp.ClientSession() as session, session.get(client_url) as response:
            self.assertEqual(response.status, 200)
            self.assertIn("javascript", response.headers["Content-Type"])
            self.assertIn("xiaomi-local-vacuum-card", await response.text())
        # Only that one file is published, not the folder around it.
        async with aiohttp.ClientSession() as session, session.get(
            client_url.replace(card.FILE_NAME, "../manifest.json")
        ) as response:
            self.assertEqual(response.status, 404)

    async def test_translations_have_the_same_keys(self):
        folder = ROOT / "custom_components" / DOMAIN / "translations"

        def keys(node, prefix=""):
            if not isinstance(node, dict):
                return {prefix}
            return set().union(*(keys(value, f"{prefix}.{key}") for key, value in node.items()))

        english, portuguese = (json.loads((folder / f"{name}.json").read_text()) for name in ("en", "pt"))
        self.assertEqual(keys(english), keys(portuguese))

    async def test_damaged_copy_does_not_stop_setup(self):
        entry = await self.add_entry()
        await map_coordinator.map_store(self.hass, entry).async_save({"png": 5})
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertIs(entry.state, config_entries.ConfigEntryState.LOADED)
        self.assertEqual(entry.runtime_data.map.data.rooms, ROOMS)

    async def test_map_failure_leaves_local_control_working(self):
        self.map_objects.side_effect = CloudError("offline")
        entry = await self.add_entry()
        self.assertIs(entry.state, config_entries.ConfigEntryState.LOADED)
        self.assertEqual(self.hass.states.get(self.entity_id("vacuum", "424242")).state, "docked")

    async def test_diagnostics_hold_no_secrets(self):
        entry = await self.add_entry()
        text = str(await async_get_config_entry_diagnostics(self.hass, entry))
        for secret in ("SECRET", "424242", "192.168.1.20", "ab" * 16):
            self.assertNotIn(secret, text)

    async def test_expired_cloud_session_starts_reauth(self):
        entry = await self.add_entry()
        self.read.side_effect = LocalError("no reply")
        self.find_vacuums.side_effect = AuthError("rejected")
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertIs(entry.state, config_entries.ConfigEntryState.SETUP_ERROR)
        flows = self.hass.config_entries.flow.async_progress()
        self.assertEqual([f["context"]["source"] for f in flows], ["reauth"])

    async def test_reauth_updates_the_session(self):
        entry = await self.add_entry()
        self.hass.config_entries.async_update_entry(entry, data={**DATA, "service_token": "old"})
        result = await entry.start_reauth_flow(self.hass) if hasattr(entry, "start_reauth_flow") else None
        if result is None:
            entry.async_start_reauth(self.hass)
            await self.hass.async_block_till_done()
            result = self.hass.config_entries.flow.async_progress()[0]
        result = await self.submit(result)
        await asyncio.sleep(0.05)
        if result["type"] is FlowResultType.FORM:
            result = await self.submit(result)
        self.assertEqual(result["reason"], "reauth_successful")
        await self.hass.async_block_till_done()
        self.assertEqual(entry.data["service_token"], "SECRET-SERVICE")


if __name__ == "__main__":
    unittest.main()
