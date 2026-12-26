"""Rearrange a wide phone picture into the 16:9 canvas used by the recognizers.

FGO keeps dialogs in the middle and pins HUD controls to the edges, so a wide
screen is not a stretched 16:9 one. Each layout copies HUD areas from where the
phone draws them to where a 16:9 device would. Taps take the same route back.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

CANVAS_WIDTH, CANVAS_HEIGHT = 1920, 1080
DEFAULT_LAYOUTS = Path(__file__).resolve().parents[1] / "assets/iphone_mirroring/layouts.json"
ANCHORS = ("left", "center", "right")
# Left, top, right and bottom of the window around the phone screen, in points.
WINDOW_MARGINS = (8, 38, 8, 8)


@dataclass(frozen=True)
class Patch:
    """An area of the canvas in pixels, plus its shift from the centered picture."""

    x0: int
    y0: int
    x1: int
    y1: int
    anchor: str = "center"
    dx: float = 0.0
    dy: float = 0.0

    def contains(self, x: float, y: float) -> bool:
        return self.x0 <= x < self.x1 and self.y0 <= y < self.y1


@dataclass(frozen=True)
class Layout:
    name: str
    patches: tuple[Patch, ...] = ()
    when: tuple[dict, ...] = ()
    priority: int = 0


CENTERED = Layout("centered")


@dataclass(frozen=True)
class LayoutConfig:
    layouts: tuple[Layout, ...]
    hud_width: float
    insets: tuple[float, float, float, float]


def _number(value, name: str, low: float, high: float) -> float:
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"iPhone 镜像布局的 {name} 无效: {value}")
    return float(value)


def _patch(raw: dict) -> Patch:
    x, y, w, h = (_number(raw.get(key), key, 0, 1) for key in ("x", "y", "w", "h"))
    anchor = raw.get("anchor")
    if anchor not in ANCHORS or w <= 0 or h <= 0:
        raise ValueError(f"iPhone 镜像布局的区域无效: {raw}")
    return Patch(
        round(x * CANVAS_WIDTH), round(y * CANVAS_HEIGHT),
        min(CANVAS_WIDTH, round((x + w) * CANVAS_WIDTH)),
        min(CANVAS_HEIGHT, round((y + h) * CANVAS_HEIGHT)),
        anchor, _number(raw.get("dx", 0), "dx", -1000, 1000), _number(raw.get("dy", 0), "dy", -1000, 1000),
    )


def load_layouts(path: str | Path | None = None) -> LayoutConfig:
    with open(path or DEFAULT_LAYOUTS, encoding="utf-8") as file:
        raw = json.load(file)
    insets = raw.get("insets", {})
    left, top, right, bottom = (
        _number(insets.get(side, 0), side, 0, 0.4) for side in ("left", "top", "right", "bottom")
    )
    layouts = tuple(
        Layout(item["name"], tuple(_patch(patch) for patch in item.get("patches", [])),
               tuple(item.get("when", [])), int(item.get("priority", 0)))
        for item in raw["layouts"]
    )
    return LayoutConfig(
        layouts, _number(raw.get("hudWidth", 2160), "hudWidth", CANVAS_WIDTH, 10_000),
        (left, top, right, bottom),
    )


def content_box(frame: np.ndarray, insets: tuple[float, float, float, float],
                scale: float = 2.0) -> tuple[int, int, int, int]:
    """Pixels of the phone screen inside the window: opaque area, then calibrated trim."""
    height, width = frame.shape[:2]
    x0, y0, x1, y1 = 0, 0, width, height
    if frame.shape[2] == 4:
        # Rounded corners are transparent, so look along the middle of each side.
        columns = np.flatnonzero(frame[height // 2, :, 3] > 250)
        rows = np.flatnonzero(frame[:, width // 2, 3] > 250)
        if columns.size and rows.size:
            x0, x1 = int(columns[0]), int(columns[-1]) + 1
            y0, y1 = int(rows[0]), int(rows[-1]) + 1
        left, top, right, bottom = (round(margin * scale) for margin in WINDOW_MARGINS)
        usual = left, top, width - right, height - bottom
        found = x0, y0, x1, y1
        # The toolbar appears while the cursor is near and makes the margins opaque.
        # Only the rounded window corners stay transparent. A thin outline can also
        # make the opaque area slightly larger than the phone screen.
        def close(expected):
            return max(abs(a - b) for a, b in zip(found, expected)) <= 2 * scale
        if close(usual) or close((0, 0, width, height)) and frame[0, 0, 3] == 0:
            x0, y0, x1, y1 = usual
    left, top, right, bottom = insets
    return (x0 + round(left * width), y0 + round(top * height),
            x1 - round(right * width), y1 - round(bottom * height))


class PhonePicture:
    """One captured window, scaled so the phone screen covers the canvas."""

    def __init__(self, frame: np.ndarray, config: LayoutConfig, scale: float = 2.0):
        self.window_height, self.window_width = frame.shape[:2]
        self.box = content_box(frame, config.insets, scale)
        x0, y0, x1, y1 = self.box
        width, height = x1 - x0, y1 - y0
        if width <= height or height <= 0:
            raise ValueError("iPhone 镜像当前是竖屏，请在手机上打开 FGO 并进入横屏画面")
        self.scale = max(CANVAS_HEIGHT / height, CANVAS_WIDTH / width)
        size = max(CANVAS_WIDTH, round(width * self.scale)), max(CANVAS_HEIGHT, round(height * self.scale))
        self.image = cv2.resize(
            frame[y0:y1, x0:x1, :3], size,
            interpolation=cv2.INTER_AREA if self.scale < 1 else cv2.INTER_CUBIC,
        )
        self.width, self.height = size
        self.offset_x = (self.width - CANVAS_WIDTH) // 2
        self.offset_y = (self.height - CANVAS_HEIGHT) // 2
        self.edge = (min(self.width, config.hud_width) - CANVAS_WIDTH) / 2

    @property
    def is_wide(self) -> bool:
        return self.edge >= 1

    def shift(self, patch: Patch | None) -> tuple[int, int]:
        """How far right and down of its 16:9 position the phone draws a patch."""
        if patch is None:
            return 0, 0
        side = {"left": -self.edge, "center": 0, "right": self.edge}[patch.anchor]
        # Never read past the picture, whatever a calibration file asks for.
        low, high = -self.offset_x - patch.x0, self.width - self.offset_x - patch.x1
        top, bottom = -self.offset_y - patch.y0, self.height - self.offset_y - patch.y1
        return max(low, min(high, round(side + patch.dx))), max(top, min(bottom, round(patch.dy)))

    def compose(self, layout: Layout) -> np.ndarray:
        x, y = self.offset_x, self.offset_y
        canvas = self.image[y:y + CANVAS_HEIGHT, x:x + CANVAS_WIDTH].copy()
        if self.is_wide:
            for patch in layout.patches:
                dx, dy = self.shift(patch)
                canvas[patch.y0:patch.y1, patch.x0:patch.x1] = self.image[
                    y + dy + patch.y0:y + dy + patch.y1, x + dx + patch.x0:x + dx + patch.x1]
        return canvas

    def to_window(self, points: list[tuple[int, int]], layout: Layout) -> list[tuple[float, float]]:
        """Canvas points to window fractions. A gesture keeps the shift of its first
        point, so crossing a patch boundary never makes the finger jump."""
        first = points[0]
        patch = None
        if self.is_wide:
            patch = next((item for item in reversed(layout.patches) if item.contains(*first)), None)
        dx, dy = self.shift(patch)
        x0, y0, x1, y1 = self.box
        result = []
        for x, y in points:
            px = x0 + (x + 0.5 + self.offset_x + dx) / self.width * (x1 - x0)
            py = y0 + (y + 0.5 + self.offset_y + dy) / self.height * (y1 - y0)
            result.append((min(max(px / self.window_width, 0.0), 1.0),
                           min(max(py / self.window_height, 0.0), 1.0)))
        return result


# Scores one condition of a layout against a composed canvas. Zero means no match.
Matcher = Callable[[np.ndarray, dict], float]


def choose_layout(picture: PhonePicture, config: LayoutConfig, matcher: Matcher) -> tuple[Layout, np.ndarray]:
    """A layout proves itself: its own controls must be recognizable once composed."""
    best, best_rank = CENTERED, (-1, 0.0)
    best_canvas = None
    if picture.is_wide:
        for layout in sorted(config.layouts, key=lambda item: -item.priority):
            if layout.priority < best_rank[0]:
                break
            canvas = picture.compose(layout)
            score = max((matcher(canvas, condition) for condition in layout.when), default=0.0)
            if score > 0 and (layout.priority, score) > best_rank:
                best, best_rank, best_canvas = layout, (layout.priority, score), canvas
    return best, picture.compose(best) if best_canvas is None else best_canvas
