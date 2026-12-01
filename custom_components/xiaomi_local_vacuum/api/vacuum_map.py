"""Decrypts, decodes and draws the robot map. The calls are slow: run them in an executor.

The decryption, file layout and pixel encodings follow Tasshack/dreame-vacuum, see
THIRD_PARTY_NOTICES.md. The map is the floor plan of a home: it is never logged or saved.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import zlib
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .errors import MapError

# Map IV of the c102gl, the default. Other models have theirs in their profile.
# Not a user secret: it comes from the upstream device table.
MAP_IV = "OFULk9To37qRdXY3"

HEADER_SIZE = 27
MAX_MAP_BYTES = 20 * 1024 * 1024
MAX_SIDE = 2048
# 2026-12-01: room numbers, in map cells. Keep equal to NAME_SIZE in the dashboard card.
NUMBER_SIZE = 10
# 2026-11-30: a zone must be longer than this on both sides, in map cells (upstream refuses smaller ones).
ZONE_TOO_SMALL = 2

# Palette indexes of the drawing. Rooms use ROOM_BASE onwards.
OUTSIDE, WALL, FLOOR, ROOM_BASE = 0, 1, 2, 3
ROOM_COLORS = (
    (171, 199, 248), (249, 224, 125), (184, 227, 255), (184, 217, 141),
    (255, 190, 170), (214, 190, 235), (170, 225, 205), (245, 200, 215),
)
BASE_COLORS = ((245, 245, 245), (90, 100, 110), (200, 200, 200))


# 2026-12-01: names the app offers in its list. The map stores only their code, not the text.
# Codes and English names follow upstream. (English, Portuguese)
ROOM_TYPES = {
    1: ("Living Room", "Sala de estar"), 2: ("Primary Bedroom", "Quarto principal"),
    3: ("Study", "Escritório"), 4: ("Kitchen", "Cozinha"), 5: ("Dining Hall", "Sala de jantar"),
    6: ("Bathroom", "Casa de banho"), 7: ("Balcony", "Varanda"), 8: ("Corridor", "Corredor"),
    9: ("Utility Room", "Lavandaria"), 10: ("Closet", "Roupeiro"), 11: ("Meeting Room", "Sala de reuniões"),
    12: ("Office", "Gabinete"), 13: ("Fitness Area", "Ginásio"), 14: ("Recreation Area", "Sala de lazer"),
    15: ("Secondary Bedroom", "Quarto secundário"),
}


@dataclass(repr=False)
class Frame:
    width: int
    height: int
    grid: int
    left: int
    top: int
    dock: tuple[int, int]
    pixels: bytes
    details: dict


@dataclass(repr=False)
class VacuumMap:
    png: bytes
    rooms: dict[str, str]  # room id to name
    # For tapping on the picture: room id to an SVG path, in a space of shape_size units.
    shapes: dict[str, str] = field(default_factory=dict)
    shape_size: tuple[int, int] = (0, 0)
    # 2026-11-30: (a, b, c, d, e, f) turns a point (u, v) of that space into robot coordinates:
    # x = a*u + b*v + c and y = d*u + e*v + f. Empty in copies saved before zones existed.
    calibration: tuple[int, ...] = ()
    # 2026-12-01: room id to the [u, v] point where its name goes, in the units of shape_size.
    labels: dict[str, list[float]] = field(default_factory=dict)


def map_aes_key(object_key: str) -> bytes:
    # AES-256 key: the first 32 characters of the SHA-256 hex digest, used as ASCII bytes.
    return hashlib.sha256(object_key.encode()).hexdigest()[:32].encode()


def decode_frame(blob: bytes | str, object_key: str | None = None, iv: str | None = MAP_IV) -> Frame:
    try:
        text, _, inline_key = (blob.decode("ascii") if isinstance(blob, bytes) else blob).strip().partition(",")
        text = text.replace("_", "/").replace("-", "+")
        raw = base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
        if key := object_key or inline_key:
            if iv is None:
                # 2026-12-06: encrypted, but the key table has no entry for this model.
                raise MapError("this model's map key is not known")
            decryptor = Cipher(algorithms.AES(map_aes_key(key)), modes.CBC(iv.encode())).decryptor()
            # Padding is left in place because zlib ignores trailing bytes.
            raw = decryptor.update(raw) + decryptor.finalize()
        inflater = zlib.decompressobj()
        data = inflater.decompress(raw, MAX_MAP_BYTES)
        if inflater.unconsumed_tail or len(data) < HEADER_SIZE:
            raise MapError("unexpected map size")

        def number(offset: int) -> int:
            return int.from_bytes(data[offset : offset + 2], "little", signed=True)

        grid, width, height = number(17), number(19), number(21)
        end = HEADER_SIZE + width * height
        if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE and grid > 0 and len(data) >= end):
            raise MapError("unexpected map size")
        details = json.loads(data[end:].decode()) if len(data) > end else {}
        if not isinstance(details, dict):
            raise MapError("unexpected map details")
        left, top = number(23), number(25)
        if isinstance(origin := details.get("origin"), list) and len(origin) > 1:
            left, top = int(origin[0]), int(origin[1])
    except (ValueError, zlib.error, TypeError, UnicodeDecodeError):
        # The original message could quote map or key material, so it is dropped.
        raise MapError("the map could not be decoded") from None
    return Frame(width, height, grid, left, top, (number(11), number(13)), data[HEADER_SIZE:end], details)


# The three ways a pixel byte encodes rooms. Each returns a palette class or a room id.
def _plain(pixel: int) -> tuple[int, int]:
    room = pixel & 0x3F
    if pixel & 0x80:
        return WALL, 0
    return (OUTSIDE, 0) if room == 0 else (ROOM_BASE, room)


def _version3(pixel: int) -> tuple[int, int]:
    room, wall = pixel & 0x1F, (pixel >> 5) & 0x03
    if room == 0:
        return OUTSIDE, 0
    if wall:
        return WALL, 0
    return (FLOOR, 0) if room == 31 else (ROOM_BASE, room)


def _frame_map(pixel: int) -> tuple[int, int]:
    room = pixel >> 2
    if room == 63:
        return WALL, 0
    if room in (61, 62):
        return FLOOR, 0
    if room:
        return ROOM_BASE, room
    low = pixel & 0x3F
    return (WALL, 0) if low == 2 else (FLOOR, 0) if low in (1, 3) else (OUTSIDE, 0)


def pick_encoding(frame: Frame, room_ids: set[int]):
    """Choose the encoding whose rooms match the room list that comes with the map.

    Which one applies depends on firmware details, so the map itself decides.
    """
    used = set(frame.pixels)

    def mismatch(encoding) -> int:
        found = {room for kind, room in map(encoding, used) if kind == ROOM_BASE}
        return len(found ^ room_ids)

    best = min((_plain, _version3, _frame_map), key=mismatch)
    if mismatch(best) >= len(room_ids):
        raise MapError("no known pixel encoding matches the room list")
    return best


def _room_names(details: dict, language: str) -> dict[int, str]:
    rooms = {}
    segments = details.get("seg_inf")
    for key, info in (segments if isinstance(segments, dict) else {}).items():
        try:
            room = int(key)
            name = base64.b64decode(info["name"], validate=True).decode() if info.get("name") else ""
        except (ValueError, TypeError, KeyError, AttributeError, UnicodeDecodeError):
            continue
        rooms[room] = name or _type_name(info, language) or f"Room {room}"
    return rooms


def _type_name(info: dict, language: str) -> str:
    """The name of a room chosen from the list of the app, such as "Kitchen 2"."""
    kind, index = info.get("type"), info.get("index")
    names = ROOM_TYPES.get(kind) if isinstance(kind, int) else None
    if names is None:
        return ""
    name = names[1 if language.lower().startswith("pt") else 0]
    # Several rooms of one type are numbered from the second on.
    return f"{name} {index + 1}" if isinstance(index, int) and index > 0 else name


def render(frame: Frame, scale: int = 3, language: str = "en") -> VacuumMap:
    """Draw the map. Rooms without a name show their number, so ids can be matched to places.

    2026-12-01: names are not drawn on the picture, because the font of Pillow has no accented letters.
    Their points go in "labels", and the dashboard card writes them.
    """
    from PIL import Image, ImageDraw

    rooms = _room_names(frame.details, language)
    if not rooms:
        raise MapError("the map lists no rooms")
    encoding = pick_encoding(frame, set(rooms))

    table = bytearray(256)
    room_table = bytearray(256)  # the same pixels, as plain room ids
    for pixel in range(256):
        kind, room = encoding(pixel)
        table[pixel] = ROOM_BASE + room % len(ROOM_COLORS) if kind == ROOM_BASE else kind
        room_table[pixel] = room if kind == ROOM_BASE and room in rooms else 0
    image = Image.frombytes("P", (frame.width, frame.height), frame.pixels.translate(bytes(table)))
    image.putpalette([channel for color in BASE_COLORS + ROOM_COLORS for channel in color])

    # Label positions: the average position of each room, before any flipping.
    sums: dict[int, list[int]] = {}
    for index, pixel in enumerate(frame.pixels):
        kind, room = encoding(pixel)
        if kind == ROOM_BASE and room in rooms:
            total = sums.setdefault(room, [0, 0, 0])
            total[0] += index % frame.width
            total[1] += index // frame.width
            total[2] += 1

    box = image.point(lambda value: 255 if value else 0).getbbox() or (0, 0, frame.width, frame.height)
    # The robot's y axis points up, the image's points down.
    flipped = image.crop(box).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    flipped = flipped.resize((flipped.width * scale, flipped.height * scale), Image.Resampling.NEAREST).convert("RGB")

    def place(x: float, y: float) -> tuple[float, float]:
        return (x - box[0]) * scale, (box[3] - y) * scale

    draw = ImageDraw.Draw(flipped)
    dock_x, dock_y = place((frame.dock[0] - frame.left) / frame.grid, (frame.dock[1] - frame.top) / frame.grid)
    draw.ellipse((dock_x - 3 * scale, dock_y - 3 * scale, dock_x + 3 * scale, dock_y + 3 * scale), fill=(40, 160, 70))

    # Turn the picture the way the app shows it, then write the numbers upright.
    turn = frame.details.get("mra")
    turn = turn if turn in (90, 180, 270) else 0
    width, height = flipped.size
    if turn:
        flipped = flipped.rotate(-turn, expand=True)
    draw = ImageDraw.Draw(flipped)
    labels: dict[str, list[float]] = {}
    for room, (x_sum, y_sum, count) in sums.items():
        x, y = place(x_sum / count, y_sum / count)
        x, y = {0: (x, y), 90: (height - y, x), 180: (width - x, height - y), 270: (y, width - x)}[turn]
        if rooms[room] == f"Room {room}":
            # 2026-12-01: same size and white edge as the names the card writes (7 was too small).
            draw.text(
                (x, y), str(room), fill=(0, 0, 0), anchor="mm", font_size=NUMBER_SIZE * scale,
                stroke_width=2, stroke_fill=(255, 255, 255),
            )
        else:
            labels[str(room)] = [round(x / scale, 1), round(y / scale, 1)]

    # The room shapes get the same crop, flip and turn as the picture, only without the scale.
    ids = Image.frombytes("L", (frame.width, frame.height), frame.pixels.translate(bytes(room_table)))
    ids = ids.crop(box).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    if turn:
        ids = ids.rotate(-turn, expand=True)
    shapes, shape_size = _room_shapes(ids)

    # 2026-11-30: undo the turn, the flip and the crop above, to go from the picture to the robot.
    def to_robot(u: int, v: int) -> tuple[int, int]:
        wide, high = box[2] - box[0], box[3] - box[1]
        x, y = {0: (u, v), 90: (v, high - u), 180: (wide - u, high - v), 270: (wide - v, u)}[turn]
        return frame.left + (box[0] + x) * frame.grid, frame.top + (box[3] - y) * frame.grid

    origin, along_u, along_v = to_robot(0, 0), to_robot(1, 0), to_robot(0, 1)
    calibration = tuple(
        value
        for axis in (0, 1)
        for value in (along_u[axis] - origin[axis], along_v[axis] - origin[axis], origin[axis])
    )

    output = io.BytesIO()
    flipped.save(output, "PNG", optimize=True)
    return VacuumMap(
        output.getvalue(), {str(room): rooms[room] for room in sorted(rooms)}, shapes, shape_size, calibration, labels,
    )


def _room_shapes(ids) -> tuple[dict[str, str], tuple[int, int]]:
    """One SVG path per room that follows its exact outline, in map pixels.

    2026-11-30: replaces a coarse grid of rectangles, which did not line up well with the picture.
    Only the outline is sent, so the paths stay small: they travel to every open browser.
    """
    width, height = ids.size
    cells = ids.tobytes()

    def at(x: int, y: int) -> int:
        return cells[y * width + x] if 0 <= x < width and 0 <= y < height else 0

    # Each side where a room meets something else, directed so that the room is on its right.
    edges: dict[int, dict[tuple[int, int], list[tuple[int, int]]]] = {}
    for index, room in enumerate(cells):
        if not room:
            continue
        y, x = divmod(index, width)
        for neighbour, start, end in (
            ((x, y - 1), (x, y), (x + 1, y)),
            ((x + 1, y), (x + 1, y), (x + 1, y + 1)),
            ((x, y + 1), (x + 1, y + 1), (x, y + 1)),
            ((x - 1, y), (x, y + 1), (x, y)),
        ):
            if at(*neighbour) != room:
                edges.setdefault(room, {}).setdefault(start, []).append(end)

    shapes = {}
    for room, ends in sorted(edges.items()):
        parts = []
        while ends:
            first = point = next(iter(ends))
            loop = [first]
            # Every point has as many sides leaving as arriving, so each walk comes back.
            while True:
                following = ends[point].pop()
                if not ends[point]:
                    del ends[point]
                point = following
                if point == first:
                    break
                loop.append(point)
            # Only the corners are kept: each one starts a horizontal or a vertical line.
            corners = [
                here
                for before, here, after in zip(loop[-1:] + loop[:-1], loop, loop[1:] + loop[:1])
                if (before[0] == here[0]) != (here[0] == after[0])
            ]
            (x, y), lines = corners[0], []
            for next_x, next_y in corners[1:]:
                lines.append(f"h{next_x - x}" if next_y == y else f"v{next_y - y}")
                x, y = next_x, next_y
            parts.append(f"M{corners[0][0]} {corners[0][1]}{''.join(lines)}z")
        shapes[str(room)] = "".join(parts)
    return shapes, (width, height)


def zone_to_robot(vacuum_map: VacuumMap, zone: list[float]) -> list[int]:
    """Turn a rectangle drawn on the picture into robot coordinates [x0, y0, x1, y1].

    2026-11-30: added for zone cleaning. A zone that is not fully on the picture, or too small,
    is refused: the robot must never be sent somewhere that was not drawn.
    """
    if not vacuum_map.calibration:
        raise MapError("this map cannot place zones yet")
    width, height = vacuum_map.shape_size
    u0, v0, u1, v1 = zone
    if not (all(0 <= u <= width for u in (u0, u1)) and all(0 <= v <= height for v in (v0, v1))):
        raise MapError("the zone is outside the map")
    if abs(u1 - u0) <= ZONE_TOO_SMALL or abs(v1 - v0) <= ZONE_TOO_SMALL:
        raise MapError("the zone is too small")
    a, b, c, d, e, f = vacuum_map.calibration
    xs, ys = zip(*((a * u + b * v + c, d * u + e * v + f) for u, v in ((u0, v0), (u1, v1))))
    return [round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))]


def map_from_download(
    blob: bytes, object_key: str | None, language: str = "en", iv: str | None = MAP_IV
) -> VacuumMap:
    """Draw the saved map that a downloaded frame carries (or the frame itself if it has rooms)."""
    frame = decode_frame(blob, object_key, iv)
    saved = frame.details.get("rism")
    if isinstance(saved, str) and saved:
        inner = decode_frame(saved, iv=iv)
        # The saved map is not turned by itself, the outer frame knows the angle.
        inner.details.setdefault("mra", frame.details.get("mra"))
        frame = inner
    return render(frame, language=language)
