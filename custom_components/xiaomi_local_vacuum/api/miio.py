"""Local control with the miio binary protocol over UDP. Calls block: run them in an executor.

Needs the "cryptography" package, which Home Assistant already ships.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import socket
import threading
import time

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import PROPERTIES_PER_REQUEST
from .errors import LocalError

PORT = 54321
MAGIC = b"\x21\x31"
HEADER_SIZE = 32
# The first packet carries no secret. The reply gives the device id and its clock.
HELLO = MAGIC + b"\x00\x20" + b"\xff" * 28


def is_local_address(address: str) -> bool:
    """Only a private LAN address may receive miio packets."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.version == 4 and ip.is_private and not (ip.is_loopback or ip.is_unspecified or ip.is_multicast)


def _cipher(token: bytes) -> Cipher:
    key = hashlib.md5(token).digest()
    iv = hashlib.md5(key + token).digest()
    return Cipher(algorithms.AES(key), modes.CBC(iv))


def encode(token: bytes, device_id: bytes, stamp: int, payload: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    encryptor = _cipher(token).encryptor()
    body = encryptor.update(padder.update(payload) + padder.finalize()) + encryptor.finalize()
    length = (HEADER_SIZE + len(body)).to_bytes(2, "big")
    header = MAGIC + length + bytes(4) + device_id + stamp.to_bytes(4, "big")
    # The checksum is computed with the token sitting where the checksum will go.
    return header + hashlib.md5(header + token + body).digest() + body


def decode(token: bytes, packet: bytes) -> bytes:
    header, checksum, body = packet[:16], packet[16:32], packet[32:]
    if len(packet) <= HEADER_SIZE or packet[:2] != MAGIC:
        raise LocalError("bad packet")
    if hashlib.md5(header + token + body).digest() != checksum:
        raise LocalError("bad checksum")
    try:
        decryptor = _cipher(token).decryptor()
        unpadder = padding.PKCS7(128).unpadder()
        plain = decryptor.update(body) + decryptor.finalize()
        return unpadder.update(plain) + unpadder.finalize()
    except ValueError:
        raise LocalError("decryption failed") from None


class MiioDevice:
    def __init__(
        self, address: str, token_hex: str, properties: dict[str, tuple[int, int]],
        *, timeout: float = 3, attempts: int = 3,
    ) -> None:
        if not is_local_address(address):
            raise LocalError("the robot address is not on the local network")
        try:
            self._token = bytes.fromhex(token_hex)
        except (TypeError, ValueError):
            raise LocalError("unexpected token format") from None
        if len(self._token) != 16:
            raise LocalError("unexpected token format")
        # 2026-12-06: which properties to read depends on the robot model.
        self._properties = dict(properties)
        self._address = address
        self._timeout = timeout
        self._attempts = attempts
        # One request at a time: the robot answers poorly to overlapping ones.
        self._lock = threading.Lock()

    def get_properties(self) -> dict:
        """Return {name: value} for the profile properties. A property the robot refuses is None."""
        params = [{"did": name, "siid": s, "piid": p} for name, (s, p) in self._properties.items()]
        result = []
        try:
            for start in range(0, len(params), PROPERTIES_PER_REQUEST):
                result.extend(self._call("get_properties", params[start : start + PROPERTIES_PER_REQUEST]))
            values = {(v["siid"], v["piid"]): v.get("value") for v in result if v.get("code") == 0}
        except (KeyError, TypeError, AttributeError):
            raise LocalError("unexpected content") from None
        return {name: values.get(ids) for name, ids in self._properties.items()}

    def set_property(self, prop: tuple[int, int], value) -> None:
        siid, piid = prop
        result = self._call("set_properties", [{"did": "set", "siid": siid, "piid": piid, "value": value}])
        if not (isinstance(result, list) and result and isinstance(result[0], dict) and result[0].get("code") == 0):
            raise LocalError("the robot refused the new value")

    def action(self, action: tuple[int, int], params: list | None = None) -> None:
        siid, aiid = action
        # A command is sent once only: a repeat after a lost reply could run it twice.
        result = self._call("action", {"did": "action", "siid": siid, "aiid": aiid, "in": params or []}, attempts=1)
        code = result.get("code") if isinstance(result, dict) else None
        if code != 0:
            # The number tells apart "not possible right now" from "unknown action".
            reason = f" (code {code})" if isinstance(code, int) else ""
            raise LocalError(f"the robot refused the command{reason}")

    def _call(self, method: str, params, attempts: int | None = None):
        message_id = int.from_bytes(os.urandom(2), "big") + 1
        payload = json.dumps({"id": message_id, "method": method, "params": params}).encode() + b"\x00"
        failure = "no reply from the robot"
        try:
            with self._lock, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(self._timeout)
                for _ in range(attempts or self._attempts):
                    # A new hello before every try keeps the packet stamp in step with the robot clock.
                    hello = self._receive(sock, HELLO, self._attempts)
                    if hello is None or len(hello) < HEADER_SIZE or hello[:2] != MAGIC:
                        continue
                    hello_at = time.monotonic()
                    stamp = int.from_bytes(hello[12:16], "big") + int(time.monotonic() - hello_at) + 1
                    answer = self._receive(sock, encode(self._token, hello[8:12], stamp, payload), 1)
                    if answer is None:
                        continue
                    try:
                        reply = json.loads(decode(self._token, answer).rstrip(b"\x00"))
                        if reply.get("id") == message_id:
                            return reply["result"]
                    except LocalError as err:
                        # A late or damaged packet: try again. Kept to explain a final failure.
                        failure = str(err)
                    except (ValueError, KeyError, AttributeError):
                        failure = "unexpected content"
        except OSError as err:
            # Socket error messages can contain the address, so only the type is kept.
            raise LocalError(f"socket error ({type(err).__name__})") from None
        raise LocalError(failure)

    def _receive(self, sock, packet: bytes, attempts: int) -> bytes | None:
        """Send a packet and wait for an answer coming from the robot address."""
        for _ in range(attempts):
            sock.sendto(packet, (self._address, PORT))
            try:
                answer, sender = sock.recvfrom(65535)
            except TimeoutError:
                continue
            if sender[0] == self._address:
                return answer
        return None
