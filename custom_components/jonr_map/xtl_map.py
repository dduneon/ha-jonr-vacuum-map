"""Decode and draw a JONR P20 Pro (xtl.vacuum.xm2216) map file.

File layout, coordinate mapping and the LZ4 block format follow
moriceh/jonr-vac and xrogers' Map Extractor fork (both MIT):

* The file is JSON; ``fields[0]`` is base64 JSON with the occupancy grid
  (``map``: base64 LZ4 block of width*height bytes) plus ``xMin``/``yMax``
  and ``chargePos``. Cell values: 0 unknown, 1 wall, 2 floor, 3+ room id.
  Grid row 0 is drawn at the bottom.
* ``fields[1]`` is base64 JSON with the cleaning trace: LZ4 block of 7-byte
  records (x int16, y int16, angle, flags; flag bit 7 = break).
* ``fields[2]`` is the robot pose; (0, 0) means "on the dock".
* ``fields[3]`` lists the rooms (``room_id``, ``name``).
* A position (x, y) sits at column ``x - yMax`` and image row
  ``(height - 1) - ((800 - y) - xMin)``.
"""
from __future__ import annotations

import base64
import io
import json
import math
import struct
from dataclasses import dataclass, field

from PIL import Image, ImageDraw

CANVAS = 800
CELL_CM = 5  # one grid cell is 5 cm

COLOR_UNKNOWN = (0, 0, 0, 0)
COLOR_WALL = (120, 113, 104, 255)
COLOR_FLOOR = (214, 206, 194, 255)
ROOM_COLORS = [
    (196, 214, 226, 255),
    (226, 210, 186, 255),
    (205, 222, 197, 255),
    (229, 200, 199, 255),
    (213, 203, 226, 255),
    (232, 222, 182, 255),
]
COLOR_TRACE = (255, 255, 255, 200)
COLOR_DOCK = (60, 140, 90, 255)
COLOR_ROBOT = (196, 132, 54, 255)


def lz4_block(src: bytes, size: int) -> bytes:
    """Decompress one LZ4 block (no frame header)."""
    out = bytearray()
    i, n = 0, len(src)
    while i < n:
        token = src[i]
        i += 1
        length = token >> 4
        if length == 15:
            while True:
                b = src[i]
                i += 1
                length += b
                if b != 255:
                    break
        out += src[i : i + length]
        i += length
        if i >= n:
            break
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        length = (token & 15) + 4
        if token & 15 == 15:
            while True:
                b = src[i]
                i += 1
                length += b
                if b != 255:
                    break
        start = len(out) - offset
        if offset == 0 or start < 0:
            raise ValueError("bad LZ4 offset")
        for k in range(length):
            out.append(out[start + k])
    if len(out) != size:
        raise ValueError(f"LZ4 size {len(out)} != {size}")
    return bytes(out)


def _loads(value):
    if isinstance(value, (dict, list)):
        return value
    if not value:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _b64json(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return json.loads(base64.b64decode(value))
    except (ValueError, TypeError):
        return None


def _point(value) -> tuple[float, float, float] | None:
    obj = _loads(value)
    if not isinstance(obj, dict):
        return None
    try:
        return float(obj["x"]), float(obj["y"]), float(obj.get("a") or 0)
    except (KeyError, TypeError, ValueError):
        return None


@dataclass
class VacuumMap:
    width: int
    height: int
    x_min: int
    y_max: int
    grid: bytes
    charger: tuple[float, float, float] | None
    robot: tuple[float, float, float] | None  # None = on the dock / unknown
    trace: list[list[tuple[int, int]]] = field(default_factory=list)
    rooms: dict[int, str] = field(default_factory=dict)

    def cell(self, x: float, y: float) -> tuple[int, int]:
        """(column, image row) of a device position."""
        return int(round(x - self.y_max)), int(round((self.height - 1) - ((CANVAS - y) - self.x_min)))

    def value_at(self, x: float, y: float) -> int | None:
        col, row = self.cell(x, y)
        if not (0 <= col < self.width and 0 <= row < self.height):
            return None
        return self.grid[(self.height - 1 - row) * self.width + col]

    @property
    def robot_room(self) -> str | None:
        """Name of the room the robot is in, if it is off the dock."""
        if self.robot is None:
            return None
        value = self.value_at(self.robot[0], self.robot[1])
        if value is None or value < 3:
            return None
        return self.rooms.get(value) or f"방 {value}"

    @property
    def area_m2(self) -> float:
        cells = sum(1 for v in self.grid if v >= 2)
        return round(cells * (CELL_CM / 100) ** 2, 1)


def _trace(value) -> list[list[tuple[int, int]]]:
    head = _b64json(value)
    if not isinstance(head, dict) or not head.get("trace"):
        return []
    try:
        raw = lz4_block(base64.b64decode(head["trace"]), int(head.get("lz4Len") or 0))
    except (ValueError, TypeError, IndexError):
        return []
    lines: list[list[tuple[int, int]]] = [[]]
    for i in range(0, len(raw) - len(raw) % 7, 7):
        x, y, _angle, flags = struct.unpack_from("<hhHB", raw, i)
        if flags & 0x80:
            lines.append([])
            continue
        line = lines[-1]
        if line and max(abs(x - line[-1][0]), abs(y - line[-1][1])) > 5:
            lines.append(line := [])
        line.append((x, y))
    return [line for line in lines if len(line) > 1]


def decode(raw: bytes) -> VacuumMap | None:
    """Parse a downloaded map file. None when it holds no map yet."""
    outer = _loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
    if not isinstance(outer, dict):
        return None
    fields = list(outer.get("fields") or [])
    meta = _b64json(fields[0] if fields else None)
    if not isinstance(meta, dict) or not meta.get("map"):
        return None
    try:
        width, height = int(meta["width"]), int(meta["height"])
        grid = lz4_block(base64.b64decode(meta["map"]), int(meta["lz4Len"]))
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    if len(grid) != width * height:
        return None
    robot = _point(fields[2] if len(fields) > 2 else None)
    if robot and robot[0] == 0 and robot[1] == 0:
        robot = None
    rooms = {}
    for room in _loads(fields[3] if len(fields) > 3 else None) or []:
        if isinstance(room, dict) and room.get("room_id") is not None:
            rooms[int(room["room_id"])] = str(room.get("name") or "").strip()
    return VacuumMap(
        width=width,
        height=height,
        x_min=int(meta.get("xMin") or 0),
        y_max=int(meta.get("yMax") or 0),
        grid=grid,
        charger=_point(meta.get("chargePos")),
        robot=robot,
        trace=_trace(fields[1] if len(fields) > 1 else None),
        rooms=rooms,
    )


def render(vmap: VacuumMap, max_side: int = 720) -> bytes:
    """Draw the map as a PNG: rooms, walls, trace, dock and robot."""
    w, h = vmap.width, vmap.height
    base = Image.new("RGBA", (w, h), COLOR_UNKNOWN)
    px = base.load()
    room_ids = sorted({v for v in vmap.grid if v >= 3})
    colors = {0: COLOR_UNKNOWN, 1: COLOR_WALL, 2: COLOR_FLOOR}
    for n, rid in enumerate(room_ids):
        colors[rid] = ROOM_COLORS[n % len(ROOM_COLORS)]
    for row in range(h):
        src = (h - 1 - row) * w
        for col in range(w):
            px[col, row] = colors.get(vmap.grid[src + col], COLOR_FLOOR)

    # Crop to what was mapped, with a small margin.
    box = base.getbbox() or (0, 0, w, h)
    pad = 6
    left, top = max(box[0] - pad, 0), max(box[1] - pad, 0)
    right, bottom = min(box[2] + pad, w), min(box[3] + pad, h)
    base = base.crop((left, top, right, bottom))
    scale = max(1, min(8, max_side // max(base.width, base.height, 1)))
    img = base.resize((base.width * scale, base.height * scale), Image.NEAREST)

    def to_px(x: float, y: float) -> tuple[float, float]:
        col, row = vmap.cell(x, y)
        return (col - left) * scale + scale / 2, (row - top) * scale + scale / 2

    draw = ImageDraw.Draw(img)
    for line in vmap.trace:
        draw.line([to_px(x, y) for x, y in line], fill=COLOR_TRACE, width=max(1, scale // 2), joint="curve")

    r = max(5, scale * 2)
    if vmap.charger:
        cx, cy = to_px(vmap.charger[0], vmap.charger[1])
        draw.rounded_rectangle((cx - r, cy - r, cx + r, cy + r), radius=r // 3, fill=COLOR_DOCK, outline="white", width=2)

    robot = vmap.robot
    if robot is None and vmap.charger:
        robot = (vmap.charger[0], vmap.charger[1] + 5, vmap.charger[2])
    if robot:
        rx, ry = to_px(robot[0], robot[1])
        rr = r * 1.3
        draw.ellipse((rx - rr, ry - rr, rx + rr, ry + rr), fill=COLOR_ROBOT, outline="white", width=2)
        # Heading is in centi-degrees; draw a short pointer.
        angle = math.radians(robot[2] / 100)
        draw.line((rx, ry, rx + math.cos(angle) * rr, ry - math.sin(angle) * rr), fill="white", width=2)

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()
