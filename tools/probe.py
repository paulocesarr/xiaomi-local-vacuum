#!/usr/bin/env python3
"""Read-only feasibility probe for the Xiaomi Robot Vacuum X20+ (xiaomi.vacuum.c102gl).

It answers four questions before any integration code is written:

1. Can we sign in and find the robot?
2. Which basic properties can be read?
3. Can we download the map, is it encrypted, and does it list the rooms?
4. Does the robot answer property reads over the local network (miio protocol)?

Security rules this script follows:

* Sign-in is by QR code only. The script never asks for a password.
* Session tokens stay in memory. They are never printed or written to disk.
* Internet traffic is limited to HTTPS on Xiaomi domains, redirects included.
  The only other traffic is miio over UDP to the robot's private address.
* No device action is ever sent, so the robot cannot move.
* The report only contains an explicit allow-list of non-secret fields.
* The only third-party package is "cryptography" (pinned in requirements.txt),
  used to decrypt the map and the local packets. The per-map key and object names are never reported.

The QR sign-in and request signing follow Xiaomi-cloud-tokens-extractor, and the
map layout follows Tasshack/dreame-vacuum. See THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.cookiejar
import ipaddress
import json
import os
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zlib
from pathlib import Path

MODEL = "xiaomi.vacuum.c102gl"
SERVERS = ("cn", "de", "us", "ru", "tw", "sg", "in", "i2")

# Only these domains (and their subdomains) may ever be contacted.
ALLOWED_DOMAINS = ("xiaomi.com", "mi.com", "xiaomi.net", "mi-fds.com")

# (siid, piid) pairs that hold no secrets, taken from the public MIoT spec.
SAFE_PROPERTIES = {
    "status": (2, 1),
    "fault": (2, 2),
    "mode": (2, 3),
    "room_ids": (2, 4),
    "battery_level": (3, 1),
}

# Per-model map IV of the c102gl. It is not a user secret: it comes from the device
# table of Tasshack/dreame-vacuum (MIT, see THIRD_PARTY_NOTICES.md).
MAP_IV = "OFULk9To37qRdXY3"

MAP_HEADER_SIZE = 27
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
MAX_MAP_BYTES = 50 * 1024 * 1024
REPORT_PATH = Path(__file__).resolve().parent.parent / "probe-output" / "report.json"


class ProbeError(Exception):
    """An error whose message is safe to show: it never contains URLs or tokens."""


# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------


def check_url(url: str) -> str:
    """Return the URL if it is HTTPS on an allowed domain, otherwise raise."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    allowed = any(host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS)
    if parts.scheme != "https" or not allowed:
        # Only the host name is reported, because the full URL may carry tokens.
        raise ProbeError(f"Blocked request to a non-allowed address: {parts.scheme}://{host}")
    return url


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Apply the same allow-list to every redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Http:
    def __init__(self) -> None:
        self.cookies = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            _CheckedRedirects(), urllib.request.HTTPCookieProcessor(self.cookies)
        )

    def fetch(self, url: str, *, data: bytes | None = None, headers: dict | None = None, timeout: int = 15) -> bytes:
        check_url(url)
        request = urllib.request.Request(url, data=data, headers=headers or {})
        host = urllib.parse.urlsplit(url).hostname
        try:
            with self._opener.open(request, timeout=timeout) as response:
                body = response.read(MAX_DOWNLOAD_BYTES + 1)
        except urllib.error.HTTPError as err:
            raise ProbeError(f"HTTP {err.code} from {host}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            reason = type(getattr(err, "reason", err)).__name__
            raise ProbeError(f"Network error ({reason}) from {host}") from None
        if len(body) > MAX_DOWNLOAD_BYTES:
            raise ProbeError(f"Response from {host} is larger than expected")
        return body


# ---------------------------------------------------------------------------
# Xiaomi request signing
# ---------------------------------------------------------------------------


def rc4(key: bytes, data: bytes) -> bytes:
    """Plain RC4. Required by the Xiaomi API protocol, not used to protect anything of ours."""
    state = list(range(256))
    j = 0
    for i in range(256):
        j = (j + state[i] + key[i % len(key)]) % 256
        state[i], state[j] = state[j], state[i]
    i = j = 0
    output = bytearray()
    for byte in data:
        i = (i + 1) % 256
        j = (j + state[i]) % 256
        state[i], state[j] = state[j], state[i]
        output.append(byte ^ state[(state[i] + state[j]) % 256])
    return bytes(output)


def xiaomi_rc4(signed_nonce: str, data: bytes) -> bytes:
    # Xiaomi discards the first 1024 bytes of the key stream.
    return rc4(base64.b64decode(signed_nonce), bytes(1024) + data)[1024:]


def make_signed_nonce(ssecurity: str, nonce: str) -> str:
    digest = hashlib.sha256(base64.b64decode(ssecurity) + base64.b64decode(nonce)).digest()
    return base64.b64encode(digest).decode()


def _signature(path: str, signed_nonce: str, fields: dict) -> str:
    parts = ["POST", path, *(f"{k}={v}" for k, v in fields.items()), signed_nonce]
    return base64.b64encode(hashlib.sha1("&".join(parts).encode()).digest()).decode()


def encrypt_fields(path: str, signed_nonce: str, data: str) -> dict:
    fields = {"data": data}
    fields["rc4_hash__"] = _signature(path, signed_nonce, fields)
    fields = {k: base64.b64encode(xiaomi_rc4(signed_nonce, v.encode())).decode() for k, v in fields.items()}
    fields["signature"] = _signature(path, signed_nonce, fields)
    return fields


def parse_login_json(body: bytes) -> dict:
    return json.loads(body.decode().replace("&&&START&&&", ""))


# ---------------------------------------------------------------------------
# Cloud session
# ---------------------------------------------------------------------------


class Cloud:
    def __init__(self, server: str) -> None:
        self.http = Http()
        self.base = "https://" + ("" if server == "cn" else f"{server}.") + "api.io.mi.com/app"
        self.user_id = None
        self._ssecurity = None
        self._service_token = None

    def login_with_qr(self) -> None:
        query = urllib.parse.urlencode(
            {
                "_qrsize": "480",
                "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
                "callback": "https://sts.api.io.mi.com/sts",
                "_hasLogo": "false",
                "sid": "xiaomiio",
                "serviceParam": "",
                "_locale": "en_GB",
                "_dc": str(int(time.time() * 1000)),
            }
        )
        start = parse_login_json(self.http.fetch(f"https://account.xiaomi.com/longPolling/loginUrl?{query}"))
        image = self.http.fetch(start["qr"])

        # The QR image grants a session, so it lives in a private temp file that is removed right after.
        handle, image_path = tempfile.mkstemp(prefix="xiaomi-qr-", suffix=".png")
        try:
            with os.fdopen(handle, "wb") as image_file:
                image_file.write(image)
            webbrowser.open(Path(image_path).as_uri())
            print("Scan the QR code that just opened with the Xiaomi Home app, then confirm.")
            print(f"If no image opened, open this file yourself: {image_path}")
            result = self._wait_for_scan(start["lp"], int(start.get("timeout", 300)))
        finally:
            Path(image_path).unlink(missing_ok=True)

        self.user_id = result["userId"]
        self._ssecurity = result["ssecurity"]
        self.http.fetch(result["location"])
        self._service_token = next((c.value for c in self.http.cookies if c.name == "serviceToken"), None)
        if not self._service_token:
            raise ProbeError("Sign-in finished but Xiaomi returned no service token")

    def _wait_for_scan(self, poll_url: str, timeout: int) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            # Until the user confirms, polling may time out, answer non-200 or
            # answer without a session, so all three mean "not yet".
            try:
                answer = parse_login_json(self.http.fetch(poll_url, timeout=10))
            except ProbeError as err:
                if str(err).startswith("Blocked"):
                    raise
                answer = {}
            except ValueError:
                answer = {}
            if "ssecurity" in answer:
                return answer
            time.sleep(1)
        raise ProbeError("The QR code expired before it was confirmed")

    def call(self, endpoint: str, payload: dict):
        """Call one API endpoint and return the 'result' member of the answer."""
        url = f"{self.base}/{endpoint}"
        raw_nonce = os.urandom(8) + int(time.time() // 60).to_bytes(4, "big")
        nonce = base64.b64encode(raw_nonce).decode()
        signed_nonce = make_signed_nonce(self._ssecurity, nonce)
        data = json.dumps(payload, separators=(",", ":"))
        fields = encrypt_fields(f"/{endpoint}", signed_nonce, data)
        fields.update({"ssecurity": self._ssecurity, "_nonce": nonce})
        cookies = {
            "userId": str(self.user_id),
            "serviceToken": self._service_token,
            "yetAnotherServiceToken": self._service_token,
            "locale": "en_GB",
            "timezone": "GMT+00:00",
            "is_daylight": "0",
            "dst_offset": "0",
            "channel": "MI_APP_STORE",
        }
        headers = {
            "Accept-Encoding": "identity",
            # The API expects a user agent in the format of the official app.
            "User-Agent": "abcdefghijklmnopqr-ABCDEABCDEABC APP/com.xiaomi.mihome APPV/10.5.201",
            "Content-Type": "application/x-www-form-urlencoded",
            "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
            "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
            "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
        }
        body = self.http.fetch(url, data=urllib.parse.urlencode(fields).encode(), headers=headers)
        decoded = xiaomi_rc4(signed_nonce, base64.b64decode(body))
        answer = json.loads(decoded)
        if answer.get("code") != 0:
            raise ProbeError(f"{endpoint} answered with code {answer.get('code')}")
        return answer.get("result")


# ---------------------------------------------------------------------------
# Local control (miio binary protocol over UDP), property reads only
# ---------------------------------------------------------------------------

MIIO_PORT = 54321
MIIO_MAGIC = b"\x21\x31"
MIIO_HEADER_SIZE = 32
# The first packet carries no secret. The reply gives the device id and its clock.
MIIO_HELLO = MIIO_MAGIC + b"\x00\x20" + b"\xff" * 28


def is_local_address(address: str) -> bool:
    """Only a private LAN address may receive miio packets."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.version == 4 and ip.is_private and not (ip.is_loopback or ip.is_unspecified or ip.is_multicast)


def _miio_cipher(token: bytes):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    key = hashlib.md5(token).digest()
    iv = hashlib.md5(key + token).digest()
    return Cipher(algorithms.AES(key), modes.CBC(iv))


def miio_encode(token: bytes, device_id: bytes, stamp: int, payload: bytes) -> bytes:
    from cryptography.hazmat.primitives import padding

    padder = padding.PKCS7(128).padder()
    encryptor = _miio_cipher(token).encryptor()
    body = encryptor.update(padder.update(payload) + padder.finalize()) + encryptor.finalize()
    length = (MIIO_HEADER_SIZE + len(body)).to_bytes(2, "big")
    header = MIIO_MAGIC + length + bytes(4) + device_id + stamp.to_bytes(4, "big")
    # The checksum is computed with the token sitting where the checksum will go.
    return header + hashlib.md5(header + token + body).digest() + body


def miio_decode(token: bytes, packet: bytes) -> bytes:
    """Return the plain payload. Raises ProbeError with a fixed word on any failure."""
    from cryptography.hazmat.primitives import padding

    header, checksum, body = packet[:16], packet[16:32], packet[32:]
    if len(packet) <= MIIO_HEADER_SIZE or packet[:2] != MIIO_MAGIC:
        raise ProbeError("bad_packet")
    if hashlib.md5(header + token + body).digest() != checksum:
        raise ProbeError("bad_checksum")
    try:
        decryptor = _miio_cipher(token).decryptor()
        unpadder = padding.PKCS7(128).unpadder()
        plain = decryptor.update(body) + decryptor.finalize()
        return unpadder.update(plain) + unpadder.finalize()
    except ValueError:
        raise ProbeError("decrypt_failed") from None


def _exchange(sock, address: str, packet: bytes, attempts: int = 3) -> bytes | None:
    """Send a packet and wait for an answer coming from that same address."""
    for _ in range(attempts):
        sock.sendto(packet, (address, MIIO_PORT))
        try:
            answer, sender = sock.recvfrom(65535)
        except TimeoutError:
            continue
        if sender[0] == address:
            return answer
    return None


def probe_local(address: str, token_hex: str, cloud_did: str) -> dict:
    """Read the safe properties straight from the robot. The address and token are never reported."""
    result = {"local_ip_is_private": is_local_address(address)}
    if not result["local_ip_is_private"]:
        return result
    try:
        token = bytes.fromhex(token_hex)
    except (TypeError, ValueError):
        token = b""
    if len(token) != 16:
        result["token_format"] = "unexpected"
        return result

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(3)
            hello = _exchange(sock, address, MIIO_HELLO)
            if hello is None or len(hello) < MIIO_HEADER_SIZE or hello[:2] != MIIO_MAGIC:
                result["hello"] = "no_reply"
                return result
            hello_at = time.monotonic()
            result["hello"] = "ok"
            device_id = hello[8:12]
            result["did_matches"] = str(int.from_bytes(device_id, "big")) == str(cloud_did)

            # get_properties is the only method ever sent. "did" is just a label echoed back.
            message_id = int.from_bytes(os.urandom(2), "big") + 1
            request = {
                "id": message_id,
                "method": "get_properties",
                "params": [{"did": n, "siid": s, "piid": p} for n, (s, p) in SAFE_PROPERTIES.items()],
            }
            stamp = int.from_bytes(hello[12:16], "big") + int(time.monotonic() - hello_at) + 1
            packet = miio_encode(token, device_id, stamp, json.dumps(request).encode() + b"\x00")
            answer = _exchange(sock, address, packet)
    except OSError as err:
        # Socket error messages can contain the address, so only the type is kept.
        result["error"] = f"socket {type(err).__name__}"
        return result

    if answer is None:
        result["reply"] = "no_reply"
        return result
    try:
        payload = json.loads(miio_decode(token, answer).rstrip(b"\x00"))
        values = {(v.get("siid"), v.get("piid")): v for v in payload["result"]}
    except ProbeError as err:
        result["reply"] = str(err)
        return result
    except (ValueError, KeyError, TypeError, AttributeError):
        result["reply"] = "unexpected_content"
        return result
    result["reply"] = "ok"
    result["properties"] = {
        name: {"code": values.get(ids, {}).get("code"), "value": values.get(ids, {}).get("value")}
        for name, ids in SAFE_PROPERTIES.items()
    }
    return result


# ---------------------------------------------------------------------------
# Map analysis
# ---------------------------------------------------------------------------


def extract_object_names(history) -> list[str]:
    """Pull map object names out of a device data history answer."""
    names = []
    for entry in history or []:
        value = entry.get("value")
        if isinstance(value, str) and value.startswith("["):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict):
                item = item.get("value")
            if isinstance(item, str) and "/" in item:
                names.append(item)
    return names


def decode_room_name(value) -> str | None:
    if not value:
        return None
    try:
        return base64.b64decode(value, validate=True).decode()
    except (ValueError, UnicodeDecodeError):
        return None


def has_aes_library() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


def map_aes_key(object_key: str) -> bytes:
    # AES-256 key: the first 32 characters of the SHA-256 hex digest, used as ASCII bytes.
    return hashlib.sha256(object_key.encode()).hexdigest()[:32].encode()


def decrypt_map(raw: bytes, object_key: str, iv: str) -> bytes:
    """AES-CBC decrypt a map. Padding is left in place because zlib ignores trailing bytes."""
    # Imported here so the rest of the probe and its tests run without the package.
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    decryptor = Cipher(algorithms.AES(map_aes_key(object_key)), modes.CBC(iv.encode())).decryptor()
    return decryptor.update(raw) + decryptor.finalize()


def has_zlib_header(data: bytes) -> bool:
    return len(data) >= 2 and data[0] & 0x0F == 8 and int.from_bytes(data[:2], "big") % 31 == 0


def analyse_map(blob: bytes, object_key: str | None = None, iv: str = MAP_IV, *, nested: bool = True) -> dict:
    """Describe a downloaded map file without keeping any of its contents except the rooms."""
    result = {"downloaded_bytes": len(blob), "has_separate_key": bool(object_key), "readable": False}

    # Each failing stage is reported separately, so one run is enough to know where it stops.
    try:
        text, _, inline_key = blob.decode("ascii").strip().partition(",")
    except UnicodeDecodeError:
        result["failed_at"] = "not_text"
        return result
    try:
        text = text.replace("_", "/").replace("-", "+")
        raw = base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
    except ValueError:
        result["failed_at"] = "base64"
        return result

    # A key can arrive with the object name or appended to the file itself.
    object_key = object_key or inline_key or None
    if object_key:
        if len(raw) % 16:
            result["failed_at"] = "aes_block_size"
            return result
        try:
            raw = decrypt_map(raw, object_key, iv)
        except ImportError:
            result["failed_at"] = "no_aes_library"
            return result
        except Exception as err:  # noqa: BLE001 - the message could mention key material
            result["failed_at"] = f"decrypt_{type(err).__name__}"
            return result
        result["decrypted"] = True
        # A valid zlib header after decryption means the key and IV are right.
        result["zlib_header_ok"] = has_zlib_header(raw)

    try:
        inflater = zlib.decompressobj()
        data = inflater.decompress(raw, MAX_MAP_BYTES)
    except zlib.error:
        result["failed_at"] = "zlib_after_decrypt" if object_key else "zlib_probably_encrypted"
        return result
    if inflater.unconsumed_tail or len(data) < MAP_HEADER_SIZE:
        result["failed_at"] = "unexpected_size"
        return result

    # Header fields that tell a full frame from a partial one. None of them identify the user.
    result.update(
        {
            "map_id": int.from_bytes(data[0:2], "little", signed=True),
            "frame_id": int.from_bytes(data[2:4], "little", signed=True),
            "frame_type": data[4],
        }
    )
    width = int.from_bytes(data[19:21], "little", signed=True)
    height = int.from_bytes(data[21:23], "little", signed=True)
    result.update({"readable": True, "width": width, "height": height})
    trailer = data[MAP_HEADER_SIZE + width * height :] if width >= 0 and height >= 0 else b""
    try:
        details = json.loads(trailer.decode())
    except (ValueError, UnicodeDecodeError):
        return result
    if not isinstance(details, dict):
        return result

    result["json_keys"] = sorted(details)

    # "rism" is the saved map embedded in a frame: same layout, not encrypted, and
    # it is where the rooms live when the outer frame has none. Followed one level only.
    saved = details.get("rism")
    if nested and isinstance(saved, str) and saved:
        result["saved_map"] = analyse_map(saved.encode(), nested=False)
    segments = details.get("seg_inf")
    if isinstance(segments, dict):
        result["rooms"] = [
            {
                "id": room_id,
                "type": info.get("type"),
                "custom_name": decode_room_name(info.get("name")),
            }
            for room_id, info in segments.items()
            if isinstance(info, dict)
        ]
    return result


# ---------------------------------------------------------------------------
# Probe
# ---------------------------------------------------------------------------


def step(report: dict, name: str, action):
    """Run one probe step, recording a safe error message instead of stopping."""
    print(f"- {name} ...", flush=True)
    try:
        report[name] = action()
    except ProbeError as err:
        report[name] = {"error": str(err)}
    except Exception as err:  # noqa: BLE001 - the message may contain secrets, keep the type only
        report[name] = {"error": f"unexpected {type(err).__name__}"}
    return report[name]


def list_devices_flat(cloud) -> list[dict]:
    result = cloud.call("home/device_list", {"getVirtualModel": False, "getHuamiDevices": 0})
    return result.get("list") or []


def list_devices_by_home(cloud) -> list[dict]:
    homes = cloud.call(
        "v2/homeroom/gethome",
        {"fg": True, "fetch_share": True, "fetch_share_dev": True, "limit": 300, "app_ver": 7},
    )
    devices = []
    for home in homes.get("homelist") or []:
        result = cloud.call(
            "v2/home/home_device_list",
            {
                "home_owner": cloud.user_id,
                "home_id": int(home["id"]),
                "limit": 200,
                "get_split_device": True,
                "support_smart_home": True,
            },
        )
        devices.extend(result.get("device_info") or [])
    return devices


def find_device(cloud, report: dict) -> dict | None:
    """Try both device list APIs, because accounts differ in which one answers."""
    models = set()
    attempts = report["device_list_attempts"] = {}
    for name, lister in (("home/device_list", list_devices_flat), ("home_device_list", list_devices_by_home)):
        try:
            devices = lister(cloud)
        except ProbeError as err:
            attempts[name] = str(err)
            continue
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            attempts[name] = f"unexpected {type(err).__name__}"
            continue
        attempts[name] = f"{len(devices)} devices"
        for device in devices:
            if device.get("model") == MODEL:
                return device
            if ".vacuum." in device.get("model", ""):
                models.add(device["model"])
    report["vacuum_models_seen"] = sorted(models)
    return None


def fetch_map(cloud, name: str) -> dict:
    """Download one map object and describe it, trying each known download endpoint."""
    object_name, _, key = name.partition(",")
    attempts = []
    for endpoint in (
        "v2/home/get_interim_file_url_pro",
        "v2/home/get_interim_file_url",
        "home/getfileurl_v3",
        "home/getfileurl",
    ):
        try:
            url = cloud.call(endpoint, {"obj_name": object_name})["url"]
            # A fresh client keeps session cookies away from the file server.
            analysis = analyse_map(Http().fetch(url), key or None)
            return {"endpoint": endpoint, **analysis}
        except ProbeError as err:
            attempts.append(f"{endpoint}: {err}")
        except (KeyError, TypeError):
            attempts.append(f"{endpoint}: no download address returned")
    return {"downloaded": False, "attempts": attempts}


def run_probe(server: str, report: dict) -> None:
    """Fill the given report in place, so partial results survive a failure."""
    report["stage"] = "sign_in"
    cloud = Cloud(server)
    cloud.login_with_qr()
    print("Signed in. Reading data (nothing is sent to the robot).")

    report["stage"] = "find_device"
    device = find_device(cloud, report)
    report["device_found"] = device is not None
    if device is None:
        return
    did = device["did"]
    report["online"] = device.get("isOnline")
    report["has_local_ip"] = bool(device.get("localip"))
    # Only presence is recorded: it tells whether local control is worth testing.
    report["has_token"] = bool(device.get("token"))
    report["firmware"] = (device.get("extra") or {}).get("fw_version")
    report["stage"] = "read_data"

    # Runs first, so a later map error cannot hide the local result.
    step(report, "local", lambda: probe_local(device.get("localip") or "", device.get("token") or "", str(did)))

    def read_properties():
        params = [{"did": did, "siid": s, "piid": p} for s, p in SAFE_PROPERTIES.values()]
        values = cloud.call("miotspec/prop/get", {"datasource": 1, "params": params})
        by_id = {(v.get("siid"), v.get("piid")): v for v in values}
        return {
            name: {"code": by_id.get(ids, {}).get("code"), "value": by_id.get(ids, {}).get("value")}
            for name, ids in SAFE_PROPERTIES.items()
        }

    step(report, "properties", read_properties)

    def read_map():
        names = []
        sources = {}
        for kind, key in (("prop", "6.3"), ("event", "4.1")):
            try:
                history = cloud.call(
                    "user/get_user_device_data",
                    {
                        "uid": str(cloud.user_id),
                        "did": str(did),
                        "time_start": 0,
                        "time_end": 9999999999,
                        "limit": 3,
                        "key": key,
                        "type": kind,
                    },
                )
                found = extract_object_names(history)
                sources[f"{kind} {key}"] = {"entries": len(history or []), "object_names": len(found)}
                names.extend(found)
            except ProbeError as err:
                sources[f"{kind} {key}"] = {"error": str(err)}

        # Object names embed account and device ids, so they are never added to the report.
        # Every distinct object is analysed: recent frames may be partial and hold no rooms.
        maps = []
        for name in list(dict.fromkeys(names)):
            maps.append(fetch_map(cloud, name))
        return {"sources": sources, "maps": maps}

    step(report, "map", read_map)
    report["stage"] = "complete"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--server", choices=SERVERS, default="de", help="Xiaomi cloud region (default: de)")
    args = parser.parse_args()

    # Checked before sign-in, so a missing package does not waste a QR code scan.
    if not has_aes_library():
        print("The 'cryptography' package is missing. See README.md for the setup commands.", file=sys.stderr)
        return 1

    report = {"model_expected": MODEL, "server": args.server}
    exit_code = 0
    try:
        run_probe(args.server, report)
    except ProbeError as err:
        report["failure"] = str(err)
        exit_code = 1
    except KeyboardInterrupt:
        report["failure"] = "cancelled"
        exit_code = 130
    except Exception as err:  # noqa: BLE001 - never print a traceback that could hold tokens
        report["failure"] = f"unexpected {type(err).__name__}"
        exit_code = 1
    if exit_code:
        print(f"Probe failed at stage '{report.get('stage')}': {report['failure']}", file=sys.stderr)

    # The report is written even after a failure, so a run is never wasted.
    REPORT_PATH.parent.mkdir(exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Report saved to {REPORT_PATH}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
