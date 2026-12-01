"""Offline tests for the read-only probe. No network and no credentials needed."""

import base64
import json
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import probe  # noqa: E402


def build_map(width: int, height: int, details: dict) -> bytes:
    """Build a synthetic map file in the layout the probe understands."""
    header = bytearray(probe.MAP_HEADER_SIZE)
    header[19:21] = width.to_bytes(2, "little")
    header[21:23] = height.to_bytes(2, "little")
    data = bytes(header) + bytes(width * height) + json.dumps(details).encode()
    return base64.urlsafe_b64encode(zlib.compress(data))


class UrlAllowListTests(unittest.TestCase):
    def test_allows_https_xiaomi_domains(self):
        for url in ("https://account.xiaomi.com/a", "https://de.api.io.mi.com/app", "https://mi.com/"):
            self.assertEqual(probe.check_url(url), url)

    def test_blocks_other_hosts_and_plain_http(self):
        for url in (
            "http://account.xiaomi.com/a",
            "https://evil.example/a",
            "https://xiaomi.com.evil.example/a",
            "https://evilmi.com/a",
            "https://account.xiaomi.com@evil.example/a",
            "file:///etc/passwd",
        ):
            with self.assertRaises(probe.ProbeError, msg=url):
                probe.check_url(url)

    def test_error_message_does_not_leak_query(self):
        with self.assertRaises(probe.ProbeError) as caught:
            probe.check_url("https://evil.example/path?token=SECRET")
        self.assertNotIn("SECRET", str(caught.exception))


class CryptoTests(unittest.TestCase):
    def test_rc4_known_vector(self):
        self.assertEqual(probe.rc4(b"Key", b"Plaintext").hex().upper(), "BBF316E8D940AF0AD3")

    def test_xiaomi_rc4_round_trip(self):
        nonce = base64.b64encode(b"0123456789abcdef").decode()
        encrypted = probe.xiaomi_rc4(nonce, b"hello")
        self.assertNotEqual(encrypted, b"hello")
        self.assertEqual(probe.xiaomi_rc4(nonce, encrypted), b"hello")

    def test_encrypted_fields_do_not_contain_plain_data(self):
        nonce = base64.b64encode(bytes(32)).decode()
        fields = probe.encrypt_fields("/home/device_list", nonce, '{"a":1}')
        self.assertEqual(set(fields), {"data", "rc4_hash__", "signature"})
        self.assertNotIn('{"a":1}', fields["data"])


class MapTests(unittest.TestCase):
    def test_lists_rooms_and_decodes_custom_names(self):
        name = base64.b64encode("Cozinha".encode()).decode()
        result = probe.analyse_map(build_map(4, 3, {"seg_inf": {"2": {"type": 0, "name": name}}}))
        self.assertTrue(result["readable"])
        self.assertEqual(result["rooms"], [{"id": "2", "type": 0, "custom_name": "Cozinha"}])

    def test_rooms_are_read_from_the_embedded_saved_map(self):
        # The saved map embeds another one, which must not be followed.
        saved = build_map(2, 2, {"seg_inf": {"5": {"type": 2}}, "rism": "ignored"}).decode()
        result = probe.analyse_map(build_map(4, 3, {"rism": saved}))
        self.assertEqual(result["saved_map"]["rooms"], [{"id": "5", "type": 2, "custom_name": None}])
        self.assertNotIn("saved_map", result["saved_map"])

    def test_unreadable_blob_is_reported_as_encrypted(self):
        result = probe.analyse_map(base64.b64encode(bytes(range(256))))
        self.assertFalse(result["readable"])
        self.assertEqual(result["failed_at"], "zlib_probably_encrypted")

    def test_binary_blob_is_not_reported_as_encrypted(self):
        self.assertEqual(probe.analyse_map(b"\xff\xfe\x00")["failed_at"], "not_text")

    def test_missing_base64_padding_is_accepted(self):
        blob = build_map(2, 2, {}).rstrip(b"=")
        self.assertTrue(probe.analyse_map(blob)["readable"])

    def test_model_iv_has_aes_block_length(self):
        self.assertEqual(len(probe.MAP_IV.encode()), 16)

    def test_object_names_from_history(self):
        history = [{"value": '[{"piid":3,"value":"a/b/c"}]'}, {"value": "d/e,key"}, {"value": 5}]
        self.assertEqual(probe.extract_object_names(history), ["a/b/c", "d/e,key"])


@unittest.skipUnless(probe.has_aes_library(), "needs the cryptography package")
class EncryptedMapTests(unittest.TestCase):
    """Round trips with a dummy key and IV, so no real device data is needed."""

    IV = "0123456789abcdef"

    def encrypt(self, details: dict) -> bytes:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        compressed = base64.urlsafe_b64decode(build_map(4, 3, details))
        padded = compressed + bytes(-len(compressed) % 16)
        encryptor = Cipher(algorithms.AES(probe.map_aes_key("dummy")), modes.CBC(self.IV.encode())).encryptor()
        return base64.urlsafe_b64encode(encryptor.update(padded) + encryptor.finalize())

    def test_decrypts_and_lists_rooms(self):
        result = probe.analyse_map(self.encrypt({"seg_inf": {"3": {"type": 1}}}), "dummy", self.IV)
        self.assertTrue(result["readable"])
        self.assertTrue(result["zlib_header_ok"])
        self.assertEqual(result["rooms"], [{"id": "3", "type": 1, "custom_name": None}])

    def test_key_appended_to_the_file_is_used(self):
        result = probe.analyse_map(self.encrypt({}) + b",dummy", None, self.IV)
        self.assertTrue(result["readable"])

    def test_wrong_key_is_reported_without_leaking_it(self):
        result = probe.analyse_map(self.encrypt({}), "SECRETKEY", self.IV)
        self.assertFalse(result["readable"])
        self.assertEqual(result["failed_at"], "zlib_after_decrypt")
        self.assertNotIn("SECRETKEY", json.dumps(result))

    def test_fetch_map_end_to_end_with_fake_cloud(self):
        """Covers the download path offline, so a bug there does not waste a QR code scan."""

        class FakeCloud:
            def call(self, endpoint, payload):
                return {"url": "https://x.mi.com/f"}

        blob = self.encrypt({"seg_inf": {"3": {"type": 1}}})
        with mock.patch.object(probe.Http, "fetch", return_value=blob), mock.patch.object(
            probe.analyse_map, "__defaults__", (None, self.IV)
        ):
            result = probe.fetch_map(FakeCloud(), "obj/a,dummy")
        self.assertEqual(result["rooms"], [{"id": "3", "type": 1, "custom_name": None}])
        self.assertNotIn("dummy", json.dumps(result))
        self.assertNotIn("obj/a", json.dumps(result))

    def test_wrong_block_size(self):
        self.assertEqual(probe.analyse_map(base64.b64encode(bytes(17)), "dummy", self.IV)["failed_at"], "aes_block_size")


class LocalAddressTests(unittest.TestCase):
    def test_only_private_lan_addresses_are_allowed(self):
        self.assertTrue(probe.is_local_address("192.168.1.20"))
        for address in ("8.8.8.8", "127.0.0.1", "0.0.0.0", "224.0.0.1", "example.com", "::1", ""):
            self.assertFalse(probe.is_local_address(address), address)

    def test_nothing_is_sent_to_a_public_address(self):
        with mock.patch.object(probe.socket, "socket") as factory:
            self.assertEqual(probe.probe_local("8.8.8.8", "00" * 16, "1"), {"local_ip_is_private": False})
        factory.assert_not_called()

    def test_hello_packet_bytes(self):
        self.assertEqual(probe.MIIO_HELLO.hex(), "21310020" + "ff" * 28)


class FakeRobot:
    """Stands in for the UDP socket and answers like a miio device with a dummy token."""

    TOKEN = bytes(range(16))
    DEVICE_ID = (1234).to_bytes(4, "big")

    def __init__(self, reply_token=TOKEN, answer_commands=True):
        self.reply_token, self.answer_commands, self.methods = reply_token, answer_commands, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, seconds):
        pass

    def sendto(self, packet, target):
        self.packet = packet

    def recvfrom(self, size):
        sender = ("192.168.1.20", probe.MIIO_PORT)
        if self.packet == probe.MIIO_HELLO:
            return probe.MIIO_MAGIC + b"\x00\x20" + bytes(4) + self.DEVICE_ID + bytes(20), sender
        if not self.answer_commands:
            raise TimeoutError
        request = json.loads(probe.miio_decode(self.TOKEN, self.packet).rstrip(b"\x00"))
        self.methods.append(request["method"])
        values = [{"siid": p["siid"], "piid": p["piid"], "code": 0, "value": 1} for p in request["params"]]
        payload = json.dumps({"id": request["id"], "result": values}).encode() + b"\x00"
        return probe.miio_encode(self.reply_token, self.DEVICE_ID, 2, payload), sender


@unittest.skipUnless(probe.has_aes_library(), "needs the cryptography package")
class MiioTests(unittest.TestCase):
    def run_probe(self, robot):
        with mock.patch.object(probe.socket, "socket", return_value=robot):
            return probe.probe_local("192.168.1.20", robot.TOKEN.hex(), "1234")

    def test_reads_properties_and_sends_only_get_properties(self):
        robot = FakeRobot()
        result = self.run_probe(robot)
        self.assertEqual(result["reply"], "ok")
        self.assertTrue(result["did_matches"])
        self.assertEqual(result["properties"]["battery_level"], {"code": 0, "value": 1})
        self.assertEqual(robot.methods, ["get_properties"])
        for secret in (robot.TOKEN.hex(), "192.168.1.20", "1234"):
            self.assertNotIn(secret, json.dumps(result))

    def test_wrong_token_is_reported_as_bad_checksum(self):
        self.assertEqual(self.run_probe(FakeRobot(reply_token=bytes(16)))["reply"], "bad_checksum")

    def test_silent_robot_after_hello(self):
        result = self.run_probe(FakeRobot(answer_commands=False))
        self.assertEqual((result["hello"], result["reply"]), ("ok", "no_reply"))


class StepTests(unittest.TestCase):
    def test_unexpected_errors_keep_only_the_type(self):
        def fail():
            raise ValueError("token=SECRET")

        report = {}
        probe.step(report, "x", fail)
        self.assertEqual(report["x"], {"error": "unexpected ValueError"})


if __name__ == "__main__":
    unittest.main()
