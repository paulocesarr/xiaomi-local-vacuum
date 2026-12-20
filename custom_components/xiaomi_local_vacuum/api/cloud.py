"""Xiaomi cloud: QR code sign-in and the device list.

The HTTP session is injected (an aiohttp.ClientSession in Home Assistant). The sign-in and
request signing follow Xiaomi-cloud-tokens-extractor, see THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import time
import urllib.parse
from dataclasses import dataclass

from .profile import PROFILES
from .errors import AuthError, CloudError

# Only these domains (and their subdomains) may ever be contacted.
ALLOWED_DOMAINS = ("xiaomi.com", "mi.com", "xiaomi.net", "mi-fds.com")
MAX_REDIRECTS = 5
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
# Xiaomi holds the long-poll request open until the code is confirmed. A short timeout cuts it
# before the answer arrives, so each poll waits up to this long (never past the code's expiry).
QR_POLL_SECONDS = 60

_LOGGER = logging.getLogger(__name__)


def check_url(url: str) -> str:
    """Return the URL if it is HTTPS on an allowed domain, otherwise raise."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not any(host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS):
        raise CloudError(f"Blocked request to a non-allowed address: {parts.scheme}://{host}")
    return url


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
    try:
        answer = json.loads(body.decode().replace("&&&START&&&", ""))
    except ValueError:
        raise CloudError("unexpected sign-in answer") from None
    if not isinstance(answer, dict):
        raise CloudError("unexpected sign-in answer")
    return answer


def _objects_in(history: list) -> list[tuple[int, str]]:
    """(time, object name) pairs from a device data history answer."""
    pairs = []
    for entry in history:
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
                pairs.append((int(entry.get("time") or 0), item))
    return pairs


@dataclass(repr=False)  # no generated repr, so the secrets cannot reach a log
class QrLogin:
    qr_text: str  # shown as a QR code; whoever scans and confirms it grants a session
    poll_url: str
    expires_at: float


@dataclass(repr=False)
class Session:
    user_id: str
    ssecurity: str
    service_token: str


class XiaomiCloud:
    def __init__(self, http, server: str, session: Session | None = None) -> None:
        self._http = http
        self._base = "https://" + ("" if server == "cn" else f"{server}.") + "api.io.mi.com/app"
        self.session = session

    async def _fetch(self, method: str, url: str, *, timeout: float = 15, **kwargs) -> tuple[bytes, dict]:
        """Request a URL, checking every redirect. Returns the body and the cookies received."""
        cookies: dict[str, str] = {}
        for _ in range(MAX_REDIRECTS + 1):
            check_url(url)
            host = urllib.parse.urlsplit(url).hostname

            async def once():
                async with self._http.request(method, url, allow_redirects=False, **kwargs) as response:
                    received = {name: morsel.value for name, morsel in response.cookies.items()}
                    return response.status, response.headers.get("Location"), received, await response.read()

            try:
                status, location, received, body = await asyncio.wait_for(once(), timeout)
            except (asyncio.TimeoutError, TimeoutError):
                raise CloudError(f"Timeout from {host}") from None
            except Exception as err:  # noqa: BLE001 - HTTP library messages include the full URL
                raise CloudError(f"Network error ({type(err).__name__}) from {host}") from None
            cookies.update(received)
            if status in (301, 302, 303, 307, 308) and location:
                url = urllib.parse.urljoin(url, location)
                method, kwargs = "GET", {}
                continue
            if status == 401:
                raise AuthError("The Xiaomi session was rejected")
            if status != 200:
                raise CloudError(f"HTTP {status} from {host}")
            return body, cookies
        raise CloudError("Too many redirects")

    async def start_qr_login(self) -> QrLogin:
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
        body, _ = await self._fetch("GET", f"https://account.xiaomi.com/longPolling/loginUrl?{query}")
        answer = parse_login_json(body)
        try:
            return QrLogin(
                qr_text=check_url(answer["loginUrl"]),
                poll_url=check_url(answer["lp"]),
                expires_at=time.monotonic() + int(answer.get("timeout", 300)),
            )
        except (KeyError, TypeError, ValueError):
            raise CloudError("unexpected sign-in answer") from None

    async def finish_qr_login(self, login: QrLogin, wait: float = QR_POLL_SECONDS) -> Session | None:
        """Ask once whether the QR code was confirmed. None means not yet."""
        wait = max(1.0, min(wait, login.expires_at - time.monotonic()))
        try:
            body, _ = await self._fetch("GET", login.poll_url, timeout=wait)
            answer = parse_login_json(body)
        except CloudError as err:
            if str(err).startswith("Blocked"):
                raise
            # Client errors never hold URLs or tokens, so they are safe to log.
            _LOGGER.debug("QR code not confirmed yet: %s", err)
            return None
        if "ssecurity" not in answer:
            _LOGGER.debug("QR code not confirmed yet: answer without a session (code %s)", answer.get("code"))
            return None
        try:
            _, cookies = await self._fetch("GET", answer["location"])
            self.session = Session(str(answer["userId"]), answer["ssecurity"], cookies["serviceToken"])
        except KeyError:
            raise CloudError("Sign-in finished but Xiaomi returned no service token") from None
        return self.session

    async def call(self, endpoint: str, payload: dict):
        """Call one API endpoint and return the 'result' member of the answer."""
        session = self.session
        if session is None:
            raise AuthError("Not signed in")
        raw_nonce = os.urandom(8) + int(time.time() // 60).to_bytes(4, "big")
        nonce = base64.b64encode(raw_nonce).decode()
        signed_nonce = base64.b64encode(
            hashlib.sha256(base64.b64decode(session.ssecurity) + raw_nonce).digest()
        ).decode()
        fields = encrypt_fields(f"/{endpoint}", signed_nonce, json.dumps(payload, separators=(",", ":")))
        fields.update({"ssecurity": session.ssecurity, "_nonce": nonce})
        cookies = {
            "userId": session.user_id,
            "serviceToken": session.service_token,
            "yetAnotherServiceToken": session.service_token,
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
        body, _ = await self._fetch(
            "POST", f"{self._base}/{endpoint}", data=urllib.parse.urlencode(fields), headers=headers
        )
        try:
            answer = json.loads(xiaomi_rc4(signed_nonce, base64.b64decode(body)))
            code = answer.get("code")
        except (ValueError, AttributeError):
            raise CloudError(f"{endpoint} sent an unreadable answer") from None
        if code != 0:
            raise CloudError(f"{endpoint} answered with code {code}")
        return answer.get("result")

    async def map_objects(
        self, did: str, limit: int = 3, keys: tuple[tuple[str, str], ...] = (("prop", "6.3"), ("event", "4.1"))
    ) -> list[str]:
        """Names of the latest map files, newest first. A name may end in ",<key>".

        Only reads the history the cloud already has: nothing is sent to the robot.
        """
        found: list[tuple[int, str]] = []
        for kind, key in keys:
            history = await self.call(
                "user/get_user_device_data",
                {
                    "uid": self.session.user_id,
                    "did": did,
                    "time_start": 0,
                    "time_end": 9999999999,
                    "limit": limit,
                    "key": key,
                    "type": kind,
                },
            )
            try:
                found.extend(_objects_in(history or []))
            except (AttributeError, TypeError, ValueError):
                raise CloudError("unexpected map history") from None
        found.sort(key=lambda item: item[0], reverse=True)
        return list(dict.fromkeys(name for _, name in found))

    async def download_object(self, name: str) -> bytes:
        object_name = name.partition(",")[0]
        failure = CloudError("no download address returned")
        for endpoint in ("v2/home/get_interim_file_url", "home/getfileurl"):
            try:
                url = (await self.call(endpoint, {"obj_name": object_name}))["url"]
                # No cookies are passed, so the file server never sees the session.
                body, _ = await self._fetch("GET", url, timeout=30)
            except AuthError:
                raise
            except CloudError as err:
                failure = err
                continue
            except (KeyError, TypeError):
                continue
            if len(body) > MAX_DOWNLOAD_BYTES:
                raise CloudError("the map file is larger than expected")
            return body
        raise failure

    async def find_vacuums(self) -> list[dict]:
        """Return the supported robots of this account (only the flat device list is needed so far).

        2026-12-06: any model that has a profile counts, not only the first one supported.
        """
        result = await self.call("home/device_list", {"getVirtualModel": False, "getHuamiDevices": 0})
        try:
            return [d for d in result.get("list") or [] if d.get("model") in PROFILES]
        except (AttributeError, TypeError):
            raise CloudError("unexpected device list") from None
