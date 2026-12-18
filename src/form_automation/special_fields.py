"""Explicit synthetic test trajectories and non-spoofing location fallback."""
from dataclasses import dataclass
from math import hypot, isfinite
import random
import struct
from typing import Protocol
import zlib


def synthetic_test_image() -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    size = 64
    rgb = b"".join(b"\0" + bytes((19, 104, 110) if i < size // 2 else (246, 244, 233)) * size for i in range(size))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rgb)) + chunk(b"IEND", b""))


@dataclass
class LocationResult:
    coordinates: tuple[float, float] | None
    confidence: float
    status: str
    failure_reason: str | None


class LocationProvider(Protocol):
    def locate(self) -> LocationResult: ...


class ManualLocation:
    def locate(self) -> LocationResult:
        return LocationResult(None, 0.0, "manual_required", "No authorized real location provider configured")


@dataclass
class StrokePoint:
    x: float
    y: float
    seconds: float


@dataclass
class SignatureResult:
    status: str
    points: list[StrokePoint]
    reason: str


@dataclass
class HandwritingResult:
    status: str
    strokes: list[list[StrokePoint]]
    reason: str


FORM_TEST_GLYPHS = "\u5c71\u6c34"


def play_handwriting(actions, canvas, result: HandwritingResult, check=lambda: None):
    for first, *rest in result.strokes:
        check()
        actions.move_to(canvas, offset_x=first.x, offset_y=first.y, duration=.04)
        try:
            actions.hold()
            previous = first
            for point in rest:
                actions.move(point.x - previous.x, point.y - previous.y, duration=point.seconds)
                previous = point
        finally:
            actions.release()


# Original test glyph centerlines in a 100x100 box, y increasing downward.
_TEST_GLYPHS = {
    "丶": (((47, 46), (51, 52), (54, 56)),),
    "\u5c71": (
        ((50, 12), (49, 35), (48, 62), (48, 83)),
        ((20, 40), (19, 63), (18, 87), (46, 84), (77, 82)),
        ((82, 35), (81, 59), (78, 89)),
    ),
    "\u6c34": (
        ((51, 10), (50, 36), (50, 78), (48, 90), (40, 87), (33, 82)),
        ((15, 37), (28, 35), (41, 32), (35, 52), (24, 67), (12, 76)),
        ((80, 26), (70, 37), (57, 47)),
        ((53, 38), (62, 55), (74, 68), (90, 78)),
    ),
    "\u6c38": (
        ((47, 10), (55, 14), (61, 22)),
        ((31, 33), (43, 31), (54, 29), (53, 56), (52, 81), (49, 91), (40, 86)),
        ((13, 49), (25, 46), (41, 43), (33, 60), (23, 72), (12, 81)),
        ((82, 35), (73, 45), (60, 54)),
        ((55, 50), (63, 62), (74, 73), (90, 82)),
    ),
    "\u50bb": (
        ((27, 13), (19, 34), (8, 48)),
        ((20, 36), (19, 90)),
        ((63, 10), (54, 20)),
        ((41, 22), (42, 49)),
        ((42, 23), (83, 21), (80, 49)),
        ((70, 28), (61, 38), (52, 43)),
        ((55, 29), (70, 40)),
        ((42, 48), (80, 47)),
        ((54, 54), (46, 61), (37, 65)),
        ((73, 53), (88, 63)),
        ((62, 59), (54, 71), (47, 76)),
        ((55, 70), (77, 68), (68, 80), (55, 89), (40, 94)),
        ((55, 77), (73, 86), (91, 93)),
    ),
    "\u74dc": (
        ((74, 11), (57, 17), (31, 22)),
        ((31, 23), (30, 57), (26, 73), (15, 89)),
        ((51, 23), (48, 83), (65, 76)),
        ((57, 63), (68, 79)),
        ((69, 22), (72, 52), (80, 74), (91, 89)),
    ),
    "\u4e00": (
        ((10, 51), (32, 49), (57, 50), (90, 49)),
    ),
    "1": (
        ((38, 22), (52, 11), (51, 45), (50, 88)),
        ((31, 89), (72, 87)),
    ),
}


_CURSIVE_GLYPHS = {
    "丶": (((48, 45), (53, 50), (55, 55)),),
    "\u5c71": (
        ((56, 13), (53, 33), (48, 60), (45, 83)),
        ((27, 38), (23, 56), (18, 78), (20, 85), (44, 82), (70, 77), (77, 72), (82, 51), (86, 36)),
    ),
    "\u6c34": (
        ((55, 11), (53, 37), (49, 66), (45, 87), (40, 90), (31, 82)),
        ((16, 43), (30, 38), (41, 36), (38, 48), (28, 64), (12, 79)),
        ((83, 27), (72, 38), (57, 46), (60, 50), (68, 60), (79, 70), (94, 77)),
    ),
    "\u6c38": (
        ((53, 9), (61, 15), (64, 22)),
        ((34, 35), (46, 30), (56, 29), (54, 52), (49, 77), (45, 90), (37, 85)),
        ((16, 49), (29, 45), (41, 43), (35, 58), (23, 72), (11, 81)),
        ((84, 33), (74, 44), (60, 51), (65, 59), (75, 70), (91, 81)),
    ),
    "\u50bb": (
        ((32, 14), (24, 31), (10, 45)),
        ((23, 33), (19, 58), (15, 92)),
        ((66, 8), (55, 21), (43, 25), (41, 45), (76, 42), (84, 20), (55, 23)),
        ((57, 27), (68, 36), (70, 40), (51, 36), (63, 31), (73, 26)),
        ((52, 49), (42, 59), (35, 61), (49, 56), (69, 48), (79, 55), (86, 59)),
        ((60, 58), (49, 69), (41, 74), (55, 68), (75, 64), (68, 74), (55, 84), (35, 93)),
        ((51, 74), (66, 83), (86, 90), (95, 89)),
    ),
    "\u74dc": (
        ((81, 15), (62, 21), (36, 26), (32, 56), (23, 78), (13, 85)),
        ((53, 26), (46, 69), (44, 79), (62, 71)),
        ((55, 58), (65, 67), (69, 76)),
        ((74, 23), (72, 46), (75, 62), (83, 77), (95, 86)),
    ),
    "\u4e00": (
        ((9, 52), (31, 48), (58, 51), (91, 48)),
    ),
    "1": (
        ((38, 24), (54, 9), (52, 42), (50, 86), (72, 84)),
    ),
}


def synthetic_handwriting(text: str, width: float, height: float, *, test_authorized: bool,
                          cursive: bool = True) -> HandwritingResult:
    """Return separate pen-down paths in canvas CSS pixels; seconds are segment durations."""
    if not test_authorized:
        return HandwritingResult("manual_required", [], "Synthetic handwriting test not authorized")
    if not all(isfinite(size) and size >= 16 for size in (width, height)):
        return HandwritingResult("unsupported", [], "Invalid canvas dimensions")
    glyphs = _CURSIVE_GLYPHS if cursive else _TEST_GLYPHS
    if not 1 <= len(text) <= 8 or any(char not in glyphs for char in text):
        return HandwritingResult("unsupported", [], "Expected 1 to 8 built-in test glyphs")

    size = min(0.8 * height, 0.9 * (width / len(text)))
    if size < 12:
        return HandwritingResult("unsupported", [], "Canvas too narrow for the requested glyphs")
    advance = 0.88 if cursive else 1.0
    left = (width - size * (1 + advance * (len(text) - 1))) / 2
    top = (height - size) / 2
    strokes = []
    for index, char in enumerate(text):
        for path in glyphs[char]:
            stroke = []
            previous = path[0]
            for x, y in path:
                duration = 0.004 * hypot(x - previous[0], y - previous[1])
                stroke.append(StrokePoint(left + (index * advance + x / 100) * size, top + y / 100 * size, duration))
                previous = x, y
            strokes.append(stroke)
    return HandwritingResult("synthetic_test_only", strokes, "Fixed synthetic test glyphs, not a personal signature")


def synthetic_line(width: float, height: float, *, test_authorized: bool, seed: int | None = None) -> SignatureResult:
    if not test_authorized:
        return SignatureResult("manual_required", [], "Synthetic signature test not authorized")
    if width <= 0 or height <= 0:
        return SignatureResult("unsupported", [], "Invalid canvas dimensions")
    rng = random.Random(seed)
    points = [StrokePoint(width*(.15+.7*i/19), height*(.5+rng.uniform(-.025,.025)), rng.uniform(.025,.08)) for i in range(20)]
    return SignatureResult("synthetic_test_only", points, "Simple test line; caller must bind an authorized canvas")


def draw_test_line(actions, canvas, width: float, height: float, *, test_authorized: bool) -> SignatureResult:
    result = synthetic_line(width, height, test_authorized=test_authorized)
    if not result.points:
        return result
    first = result.points[0]
    # DrissionPage explicit offsets are relative to the element top-left.
    actions.move_to(canvas, offset_x=first.x, offset_y=first.y).hold()
    try:
        previous = first
        for point in result.points[1:]:
            actions.move(point.x-previous.x, point.y-previous.y, duration=point.seconds)
            previous = point
    finally:
        actions.release()
    return result
