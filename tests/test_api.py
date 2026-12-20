"""Offline tests for the integration client. Home Assistant is not needed."""

import asyncio
import base64
import hashlib
import io
import json
import random
import re
import sys
import time
import unittest
import zlib
from http.cookies import SimpleCookie
from pathlib import Path
from unittest import mock

# The "api" package is imported on its own, so Home Assistant is never loaded.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "custom_components" / "xiaomi_local_vacuum"))

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    from api import cloud, const, errors, miio, profile
except ImportError:  # cryptography is missing
    miio = None
    from api import cloud, const, errors, profile


def covered(path):
    """The cells inside an SVG path made of M, h, v and z, with the nonzero fill rule."""
    sides = []
    for loop in re.findall(r"M[^z]+z", path):
        start_x, start_y, rest = re.match(r"M(\d+) (\d+)(.*)z", loop).groups()
        x, y = int(start_x), int(start_y)
        points = [(x, y)]
        for kind, length in re.findall(r"([hv])(-?\d+)", rest):
            x, y = (x + int(length), y) if kind == "h" else (x, y + int(length))
            points.append((x, y))
        sides += zip(points, points[1:] + points[:1])
    vertical = [(a[0], a[1], b[1]) for a, b in sides if a[0] == b[0]]
    rows = {}
    for x, y0, y1 in vertical:
        for row in range(min(y0, y1), max(y0, y1)):
            rows.setdefault(row, []).append((x, 1 if y1 > y0 else -1))
    for row, crossings in rows.items():
        winding, previous = 0, 0
        for x, direction in sorted(crossings):
            if winding:
                yield from ((column, row) for column in range(previous, x))
            winding, previous = winding + direction, x


PROFILE = profile.PROFILES[const.MODEL]


class CleaningModeTests(unittest.TestCase):
    def test_reads_only_the_mode_bits(self):
        # The higher bits hold other station settings, such as when the mops are washed.
        for raw, key in ((2, "sweeping"), (1, "mopping"), (0, "sweeping_and_mopping"), (0x0A0F01, "mopping")):
            with self.subTest(raw=raw):
                self.assertEqual(PROFILE.cleaning_mode_key(raw), key)
        for raw in (3, None, "2", True):
            with self.subTest(raw=raw):
                self.assertIsNone(PROFILE.cleaning_mode_key(raw))

    def test_writes_the_mode_and_keeps_the_other_bits(self):
        self.assertEqual(PROFILE.cleaning_mode_value("sweeping", 0x0A0F01), 0x0A0F02)
        self.assertEqual(PROFILE.cleaning_mode_value("sweeping_and_mopping", 0x0A0F03), 0x0A0F00)
        self.assertEqual(PROFILE.cleaning_mode_value("mopping", 2), 1)
        self.assertIsNone(PROFILE.cleaning_mode_value("unknown", 2))
        # Without the current value the other bits are unknown, so nothing is written.
        self.assertIsNone(PROFILE.cleaning_mode_value("mopping", None))

    def test_other_models_have_no_cleaning_mode(self):
        self.assertEqual(profile.PROFILES["xiaomi.vacuum.ov71gl"].cleaning_modes, [])


class StatusTests(unittest.TestCase):
    def test_status_values(self):
        self.assertEqual(PROFILE.activity_for(13, 0), "docked")
        self.assertEqual(PROFILE.activity_for(1, 0), "cleaning")
        self.assertEqual(PROFILE.activity_for(5, 0), "returning")
        self.assertEqual(PROFILE.activity_for(13, 7), "error")

    def test_unknown_values_never_raise(self):
        for status in (14, 99, None, "13"):
            self.assertIsNone(PROFILE.activity_for(status, None), status)

    def test_other_models_follow_their_own_numbers(self):
        # 2026-12-06: on the ov71gl 4 is "Sweeping" and 15 is the error, not the other way round.
        other = profile.PROFILES["xiaomi.vacuum.ov71gl"]
        self.assertEqual(other.activity_for(4, 0), "cleaning")
        self.assertEqual(other.activity_for(2, 0), "docked")
        # A model whose fault range has no "no fault" value never turns a fault number into an error.
        self.assertEqual(other.activity_for(2, 123), "docked")
        # A word the table does not know stays unknown instead of guessed.
        self.assertIsNone(other.activity_for(11, 0))

    def test_every_profile_loads_and_names_only_known_activities(self):
        allowed = {"cleaning", "idle", "paused", "error", "returning", "docked"}
        self.assertGreaterEqual(len(profile.PROFILES), 96)
        for model, item in profile.PROFILES.items():
            self.assertTrue(set(item.raw["activity"].values()) <= allowed, model)
            self.assertEqual(profile.profile_for(model), item)
        self.assertIsNone(profile.profile_for("roborock.vacuum.s5"))
        self.assertIsNone(profile.profile_for(None))

    def test_room_order(self):
        rooms = PROFILE.room_clean_params([7, 3], 1, 2, PROFILE.per_room_settings({}))
        self.assertIn('[[7,1,1,2,1],[3,1,1,2,1]]', rooms[1]["value"])
        other = profile.PROFILES["dreame.vacuum.r2254"]
        self.assertFalse(other.per_room_settings({"custom_clean": None}))
        self.assertTrue(other.per_room_settings({"custom_clean": 0}))
        self.assertIn("[[7,1,1,2,1],[3,1,1,2,2]]", other.room_clean_params([7, 3], 1, 2, False)[1]["value"])


class FakeResponse:
    def __init__(self, status=200, body=b"", location=None, cookies=None):
        self.status, self.body = status, body
        self.headers = {"Location": location} if location else {}
        self.cookies = SimpleCookie(cookies or {})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        return self.body


class FakeHttp:
    def __init__(self, *responses):
        self.responses, self.urls = list(responses), []

    def request(self, method, url, **kwargs):
        assert kwargs["allow_redirects"] is False
        self.urls.append(url)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def login_body(**fields) -> bytes:
    return b"&&&START&&&" + json.dumps(fields).encode()


class CloudTests(unittest.TestCase):
    def test_qr_login_end_to_end(self):
        http = FakeHttp(
            FakeResponse(body=login_body(loginUrl="https://account.xiaomi.com/l", lp="https://x.mi.com/lp", timeout=60)),
            FakeResponse(body=login_body(ssecurity="c2Vj", userId=7, location="https://sts.api.io.mi.com/sts")),
            FakeResponse(status=302, location="/done", cookies={"serviceToken": "tok"}),
            FakeResponse(),
        )

        async def run():
            client = cloud.XiaomiCloud(http, "de")
            return await client.finish_qr_login(await client.start_qr_login())

        session = asyncio.run(run())
        self.assertEqual((session.user_id, session.service_token), ("7", "tok"))
        self.assertNotIn("tok", repr(session))

    def test_qr_poll_waits_for_the_long_poll_but_not_past_expiry(self):
        timeouts = []

        async def fake_fetch(method, url, *, timeout=15, **kwargs):
            timeouts.append(timeout)
            raise errors.CloudError("Timeout from x.mi.com")

        async def run(seconds_left):
            client = cloud.XiaomiCloud(FakeHttp(), "de")
            client._fetch = fake_fetch
            login = cloud.QrLogin("https://account.xiaomi.com/l", "https://x.mi.com/lp", time.monotonic() + seconds_left)
            return await client.finish_qr_login(login)

        self.assertIsNone(asyncio.run(run(300)))
        self.assertIsNone(asyncio.run(run(5)))
        self.assertEqual(timeouts[0], cloud.QR_POLL_SECONDS)
        self.assertGreater(cloud.QR_POLL_SECONDS, 10)
        self.assertLessEqual(timeouts[1], 5)

    def test_redirect_to_another_host_is_blocked_before_any_request(self):
        http = FakeHttp(FakeResponse(status=302, location="https://evil.example/?t=SECRET"))
        with self.assertRaises(errors.CloudError) as caught:
            asyncio.run(cloud.XiaomiCloud(http, "de")._fetch("GET", "https://mi.com/"))
        self.assertEqual(len(http.urls), 1)
        self.assertNotIn("SECRET", str(caught.exception))

    def test_library_errors_do_not_leak_the_url(self):
        http = FakeHttp(OSError("failed https://mi.com/?token=SECRET"))
        with self.assertRaises(errors.CloudError) as caught:
            asyncio.run(cloud.XiaomiCloud(http, "de")._fetch("GET", "https://mi.com/?token=SECRET"))
        self.assertNotIn("SECRET", str(caught.exception))

    def test_rejected_session_is_an_auth_error(self):
        with self.assertRaises(errors.AuthError):
            asyncio.run(cloud.XiaomiCloud(FakeHttp(FakeResponse(status=401)), "de")._fetch("GET", "https://mi.com/"))

    def test_map_objects_are_ordered_newest_first(self):
        client = cloud.XiaomiCloud(None, "de", cloud.Session("1", "x", "t"))
        answers = [
            [{"time": 10, "value": '[{"piid":3,"value":"a/old,k"}]'}],
            [{"time": 30, "value": "a/new,k"}, {"time": 5, "value": 3}],
        ]
        with mock.patch.object(client, "call", mock.AsyncMock(side_effect=answers)):
            self.assertEqual(asyncio.run(client.map_objects("9")), ["a/new,k", "a/old,k"])

    def test_encrypted_call_round_trip(self):
        ssecurity = base64.b64encode(bytes(16)).decode()

        class AnsweringHttp:
            def request(self, method, url, data, headers, **kwargs):
                nonce = dict(cloud.urllib.parse.parse_qsl(data))["_nonce"]
                signed = base64.b64encode(hashlib.sha256(bytes(16) + base64.b64decode(nonce)).digest()).decode()
                answer = json.dumps({"code": 0, "result": {"list": [{"model": const.MODEL}, {"model": "x"}]}})
                return FakeResponse(body=base64.b64encode(cloud.xiaomi_rc4(signed, answer.encode())))

        client = cloud.XiaomiCloud(AnsweringHttp(), "de", cloud.Session("1", ssecurity, "t"))
        self.assertEqual(asyncio.run(client.find_vacuums()), [{"model": const.MODEL}])


try:
    from PIL import Image

    from api import vacuum_map
except ImportError:  # Pillow or cryptography is missing
    vacuum_map = None


@unittest.skipIf(vacuum_map is None, "needs Pillow and cryptography")
class MapTests(unittest.TestCase):
    """Synthetic maps: two rooms side by side inside a wall."""

    def build(self, room_pixels, wall_pixel, details, key=None):
        header = bytearray(vacuum_map.HEADER_SIZE)
        for offset, value in ((17, 50), (19, 6), (21, 4)):
            header[offset : offset + 2] = value.to_bytes(2, "little")
        left, right = room_pixels
        row = bytes([wall_pixel, left, left, right, right, wall_pixel])
        body = bytes([wall_pixel] * 6) + row * 2 + bytes([wall_pixel] * 6)
        data = zlib.compress(bytes(header) + body + json.dumps(details).encode())
        if key:
            data += bytes(-len(data) % 16)
            encryptor = Cipher(
                algorithms.AES(vacuum_map.map_aes_key(key)), modes.CBC(vacuum_map.MAP_IV.encode())
            ).encryptor()
            data = encryptor.update(data) + encryptor.finalize()
        return base64.urlsafe_b64encode(data)

    ROOMS = {"seg_inf": {"2": {}, "7": {"name": base64.b64encode(b"Kitchen").decode()}}}

    def test_every_encoding_is_recognised(self):
        cases = {
            "_plain": ((2, 7), 0x80),
            "_version3": ((2, 7), 0x3F),
            "_frame_map": ((2 << 2, 7 << 2), 63 << 2),
        }
        for name, (rooms, wall) in cases.items():
            frame = vacuum_map.decode_frame(self.build(rooms, wall, self.ROOMS))
            self.assertEqual(vacuum_map.pick_encoding(frame, {2, 7}).__name__, name)

    def test_encrypted_frame_with_saved_map_is_drawn(self):
        saved = self.build((2, 7), 0x80, self.ROOMS).decode()
        result = vacuum_map.map_from_download(self.build((0, 0), 0, {"rism": saved, "mra": 90}, "k"), "k")
        self.assertEqual(result.rooms, {"2": "Room 2", "7": "Kitchen"})
        self.assertEqual(result.png[:4], b"\x89PNG")

    def test_room_shapes_line_up_with_the_picture(self):
        """Each shape must cover the part of the picture painted with that room, turned or not."""
        width, height = 200, 140
        header = bytearray(vacuum_map.HEADER_SIZE)
        for offset, value in ((17, 50), (19, width), (21, height)):
            header[offset : offset + 2] = value.to_bytes(2, "little")
        # Rooms of different sizes in an L shaped layout, so a wrong flip or turn cannot pass.
        pixels = bytearray(width * height)
        for room, (x0, y0, x1, y1) in {1: (8, 8, 96, 72), 2: (96, 8, 192, 40), 3: (8, 72, 56, 132)}.items():
            for y in range(y0, y1):
                pixels[y * width + x0 : y * width + x1] = bytes([room]) * (x1 - x0)
        for turn in (None, 90, 180, 270):
            details = {"seg_inf": {"1": {}, "2": {}, "3": {}}, "mra": turn}
            blob = base64.b64encode(zlib.compress(bytes(header) + bytes(pixels) + json.dumps(details).encode()))
            result = vacuum_map.render(vacuum_map.decode_frame(blob))
            picture = Image.open(io.BytesIO(result.png)).convert("RGB")
            self.assertEqual((picture.width, picture.height), tuple(side * 3 for side in result.shape_size), turn)
            self.assertEqual(sorted(result.shapes), ["1", "2", "3"])
            total = right = 0
            for room, path in result.shapes.items():
                color = vacuum_map.ROOM_COLORS[int(room) % len(vacuum_map.ROOM_COLORS)]
                for px, py in covered(path):
                    total += 1
                    right += picture.getpixel((px * 3 + 1, py * 3 + 1)) == color
            self.assertEqual(total, 11584, turn)  # the three rooms, every cell
            # 2026-11-30: the outlines are exact, only the dock and the numbers cover some pixels.
            self.assertGreater(right / total, 0.97, turn)
            self.assertLess(len(json.dumps(result.shapes)), 1000, turn)

    def test_rooms_are_named_by_text_or_by_the_type_chosen_in_the_app(self):
        details = {"seg_inf": {
            "2": {"type": 4, "index": 1},
            "7": {"type": 1, "name": base64.b64encode("Salão".encode()).decode()},
        }}
        frame = vacuum_map.decode_frame(self.build((2, 7), 0x80, details))
        for language, kitchen in (("en", "Kitchen 2"), ("pt-BR", "Cozinha 2")):
            result = vacuum_map.render(frame, language=language)
            self.assertEqual(result.rooms, {"2": kitchen, "7": "Salão"})
            # Named rooms have a point for the card to write at.
            self.assertEqual(sorted(result.labels), ["2", "7"])
            for x, y in result.labels.values():
                self.assertTrue(0 <= x <= result.shape_size[0] and 0 <= y <= result.shape_size[1])
        # A room with no name keeps its number, drawn on the picture. An unknown type is no name.
        for info in ({}, {"type": 0}, {"type": 999}, {"type": "4"}):
            result = vacuum_map.render(vacuum_map.decode_frame(
                self.build((2, 7), 0x80, {"seg_inf": {"2": info, "7": {}}})))
            self.assertEqual((result.rooms["2"], result.labels), ("Room 2", {}), info)

    def test_zone_drawn_on_a_room_lands_on_that_room(self):
        """A rectangle on the picture must become robot coordinates of the same place, turned or not."""
        width, height, grid, left, top = 200, 140, 50, -3200, -1700
        header = bytearray(vacuum_map.HEADER_SIZE)
        for offset, value in ((17, grid), (19, width), (21, height), (23, left), (25, top)):
            header[offset : offset + 2] = value.to_bytes(2, "little", signed=True)
        pixels = bytearray(width * height)
        for room, (x0, y0, x1, y1) in {1: (13, 8, 96, 72), 2: (96, 8, 192, 40), 3: (13, 72, 56, 129)}.items():
            for y in range(y0, y1):
                pixels[y * width + x0 : y * width + x1] = bytes([room]) * (x1 - x0)
        for turn in (None, 90, 180, 270):
            details = {"seg_inf": {"1": {}, "2": {}, "3": {}}, "mra": turn}
            blob = base64.b64encode(zlib.compress(bytes(header) + bytes(pixels) + json.dumps(details).encode()))
            result = vacuum_map.render(vacuum_map.decode_frame(blob))
            for room, path in result.shapes.items():
                cells = set(covered(path))
                u0, u1 = min(u for u, _ in cells), max(u for u, _ in cells) + 1
                v0, v1 = min(v for _, v in cells), max(v for _, v in cells) + 1
                # The whole room: its robot rectangle must hold exactly the cells of that room.
                x0, y0, x1, y1 = vacuum_map.zone_to_robot(result, [u1, v1, u0, v0])
                columns = range((x0 - left) // grid, (x1 - left) // grid)
                rows = range((y0 - top) // grid, (y1 - top) // grid)
                inside = [pixels[row * width + column] for row in rows for column in columns]
                self.assertEqual(set(inside), {int(room)}, (turn, room))
                self.assertEqual(len(inside), pixels.count(int(room)), (turn, room))

    def test_zones_that_are_small_or_off_the_map_are_refused(self):
        result = vacuum_map.VacuumMap(b"", {}, {}, (40, 20), (50, 0, 0, 0, -50, 1000))
        self.assertEqual(vacuum_map.zone_to_robot(result, [0, 0, 40, 20]), [0, 0, 2000, 1000])
        for zone in ([0, 0, 2, 10], [0, 0, 10, 2], [-1, 0, 10, 10], [0, 0, 41, 10], [0, 0, 10, float("nan")]):
            with self.assertRaises(errors.MapError, msg=zone):
                vacuum_map.zone_to_robot(result, zone)
        # A map saved before zones existed cannot place them.
        with self.assertRaises(errors.MapError):
            vacuum_map.zone_to_robot(vacuum_map.VacuumMap(b"", {}, {}, (40, 20)), [0, 0, 10, 10])

    def test_room_shapes_follow_ragged_outlines_exactly(self):
        """Holes, loose cells and cells that only touch at a corner must all be kept."""
        width, height = 40, 30
        seeded = random.Random(1)
        cells = bytes(seeded.choice((0, 1, 1, 2)) for _ in range(width * height))
        shapes, size = vacuum_map._room_shapes(Image.frombytes("L", (width, height), cells))
        self.assertEqual(size, (width, height))
        for room in (1, 2):
            expected = {(i % width, i // width) for i, cell in enumerate(cells) if cell == room}
            self.assertEqual(set(covered(shapes[str(room)])), expected)

    def test_bad_data_raises_a_safe_error(self):
        with self.assertRaises(errors.MapError):
            vacuum_map.map_from_download(self.build((2, 7), 0x80, self.ROOMS, "right"), "SECRETKEY")

    def test_rooms_that_match_no_encoding_are_refused(self):
        with self.assertRaises(errors.MapError):
            vacuum_map.render(vacuum_map.decode_frame(self.build((0, 0), 0, self.ROOMS)))


class FakeSocket:
    """Answers like a miio robot with a dummy token."""

    TOKEN = bytes(range(16))

    def __init__(self, answer_commands=True, code=0):
        self.answer_commands, self.code, self.requests = answer_commands, code, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, seconds):
        pass

    def sendto(self, packet, target):
        self.packet = packet
        if packet != miio.HELLO:
            self.requests.append(json.loads(miio.decode(self.TOKEN, packet).rstrip(b"\x00")))

    def recvfrom(self, size):
        sender = ("192.168.1.20", miio.PORT)
        if self.packet == miio.HELLO:
            return miio.MAGIC + b"\x00\x20" + bytes(28), sender
        if not self.answer_commands:
            raise TimeoutError
        request = self.requests[-1]
        if request["method"] == "action":
            result = {"code": self.code}
        else:
            result = [dict(p, code=self.code, value=5) for p in request["params"]]
        payload = json.dumps({"id": request["id"], "result": result}).encode()
        return miio.encode(self.TOKEN, bytes(4), 2, payload), sender


@unittest.skipIf(miio is None, "needs the cryptography package")
class MiioTests(unittest.TestCase):
    def call(self, sock, function):
        device = miio.MiioDevice("192.168.1.20", FakeSocket.TOKEN.hex(), PROFILE.properties)
        with mock.patch.object(miio.socket, "socket", return_value=sock):
            return function(device)

    def test_reads_properties(self):
        values = self.call(FakeSocket(), lambda d: d.get_properties())
        self.assertEqual(values, dict.fromkeys(PROFILE.properties, 5))

    def test_properties_are_read_in_small_requests(self):
        sock = FakeSocket()
        self.call(sock, lambda d: d.get_properties())
        sizes = [len(r["params"]) for r in sock.requests]
        self.assertEqual(sum(sizes), len(PROFILE.properties))
        self.assertLessEqual(max(sizes), const.PROPERTIES_PER_REQUEST)

    def test_refused_property_is_none(self):
        values = self.call(FakeSocket(code=-1), lambda d: d.get_properties())
        self.assertEqual(values, dict.fromkeys(PROFILE.properties))

    def test_command_is_never_repeated(self):
        sock = FakeSocket(answer_commands=False)
        with self.assertRaises(errors.LocalError):
            self.call(sock, lambda d: d.action(PROFILE.action("start")))
        self.assertEqual([r["method"] for r in sock.requests], ["action"])

    def test_refused_command_raises(self):
        with self.assertRaisesRegex(errors.LocalError, "refused the command \\(code -1\\)"):
            self.call(FakeSocket(code=-1), lambda d: d.action(PROFILE.action("start")))

    def test_wrong_token_reports_bad_checksum(self):
        device = miio.MiioDevice("192.168.1.20", "ff" * 16, PROFILE.properties)
        with mock.patch.object(miio.socket, "socket", return_value=FakeSocket()):
            # The fake robot cannot read a packet made with another token, so it answers with its own.
            with mock.patch.object(FakeSocket, "sendto", lambda s, p, t: setattr(s, "packet", p)), mock.patch.object(
                FakeSocket,
                "recvfrom",
                lambda s, n: (
                    miio.MAGIC + bytes(30) if s.packet == miio.HELLO else miio.encode(s.TOKEN, bytes(4), 2, b"{}"),
                    ("192.168.1.20", miio.PORT),
                ),
            ):
                with self.assertRaises(errors.LocalError) as sock_error:
                    device.get_properties()
        self.assertEqual(str(sock_error.exception), "bad checksum")

    def test_public_address_is_rejected(self):
        with self.assertRaises(errors.LocalError):
            miio.MiioDevice("8.8.8.8", "00" * 16, PROFILE.properties)


if __name__ == "__main__":
    unittest.main()
