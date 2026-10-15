"""Obrazy debugowe (PNG): widok z góry siatki z warstwą z kamer i nakładki na zdjęcia.

Widok z góry ma tę samą orientację (+y w górę, wiersze odwrócone) i paletę co mapa w aplikacji
(mobile/lib/decode-snapshot.ts), więc oba obrazy da się porównać 1:1.
"""

from __future__ import annotations

import io
import math
from typing import Optional, Sequence

import numpy as np
from PIL import Image, ImageDraw

from services.autonomous_exploration.cell_constants import FREE, OCCUPIED, UNKNOWN

from .projection import CameraView, GridSpec, ViewProjection

# Paleta jak w aplikacji mobilnej.
PALETTE = {
    UNKNOWN: (97, 97, 107),
    FREE: (224, 237, 219),
    OCCUPIED: (31, 31, 36),
}
# Zabarwienie pikseli zdjęcia wg stanu komórki, na którą trafiają.
TINT = {
    FREE: (40, 200, 70),
    OCCUPIED: (235, 50, 50),
    UNKNOWN: (70, 130, 255),
}
CAMERA_COLOURS = {
    "frontleft": (230, 60, 60),
    "frontright": (60, 200, 60),
    "left": (60, 120, 240),
    "right": (240, 200, 40),
    "back": (200, 60, 220),
}
MARK_COLOUR = (255, 0, 255)
# Jak w mobile/components/exploration-map.tsx.
TRAJECTORY_COLOUR = (6, 182, 212)
PATH_COLOUR = (239, 68, 68)
GOAL_COLOUR = (253, 224, 71)
ROBOT_COLOUR = (217, 70, 239)

_TARGET_SIZE_PX = 800


def to_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def to_jpeg(image: Image.Image, quality: int = 85) -> bytes:
    """Nakładki na zdjęcia: JPEG koduje się kilka razy szybciej niż PNG i jest ~6x mniejszy."""
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def view_jpeg(view: CameraView) -> bytes:
    if view.jpeg:
        return view.jpeg
    buffer = io.BytesIO()
    Image.fromarray(view.rgb).save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def heat_colours(values: np.ndarray) -> np.ndarray:
    """P w [0, 1] -> kolory jak JET (niebieski = 0, czerwony = 1), uint8 [..., 3]."""
    v = np.clip(values, 0.0, 1.0)[..., None]
    rgb = np.concatenate(
        [np.clip(1.5 - np.abs(4.0 * v - 3.0), 0, 1),
         np.clip(1.5 - np.abs(4.0 * v - 2.0), 0, 1),
         np.clip(1.5 - np.abs(4.0 * v - 1.0), 0, 1)],
        axis=-1,
    )
    return (rgb * 255).astype(np.uint8)


def colour_layer_overlay(colour: np.ndarray, observed: np.ndarray, weight: float = 0.7) -> tuple[np.ndarray, np.ndarray]:
    """(kolory, waga) warstwy kolorów kamer dla topdown_image."""
    return colour, observed * weight


def probability_layer_overlay(
    probability: np.ndarray, observed: np.ndarray, weight: float = 0.8
) -> tuple[np.ndarray, np.ndarray]:
    """(kolory, waga) warstwy P(obiekt): obserwowane komórki z P ~ 0 też są widoczne (niebieskie
    = "przeszukane, nie ma"), nieobserwowane zostają w kolorze siatki zajętości."""
    return heat_colours(probability), observed * weight


def belief_layer_overlay(
    log_odds: np.ndarray, l_min: float = -4.0, l_max: float = 8.0, weight: float = 0.8
) -> tuple[np.ndarray, np.ndarray]:
    """(kolory, waga) mapy przeszukania L(c): niebieski = przeszukane (powtarzane braki wykrycia),
    turkus = bez dowodów, żółty -> czerwony = dowody za obiektem. Komórki z L = 0 bez nakładki."""
    scaled = (np.clip(log_odds, l_min, l_max) - l_min) / (l_max - l_min)
    return heat_colours(scaled), (log_odds != 0) * weight


def occupancy_rgb(cell_map: Optional[np.ndarray], size: int) -> np.ndarray:
    if cell_map is None:
        return np.full((size, size, 3), PALETTE[UNKNOWN], dtype=np.uint8)
    lut = np.array([PALETTE[UNKNOWN], PALETTE[FREE], PALETTE[OCCUPIED]], dtype=np.uint8)
    return lut[np.clip(cell_map, 0, 2)]


def topdown_image(
    grid: GridSpec,
    cell_map: Optional[np.ndarray],
    overlay: Optional[np.ndarray],
    overlay_weight: Optional[np.ndarray],
    cameras: dict[str, np.ndarray],
    robot_xy: Optional[tuple[float, float]] = None,
    mark: Optional[tuple[int, int]] = None,
    crop: bool = True,
    margin_m: float = 1.5,
    robot_yaw: Optional[float] = None,
    trajectory: Sequence[Sequence[float]] = (),
    path: Sequence[Sequence[float]] = (),
    goal: Optional[Sequence[float]] = None,
    crop_to: Optional[np.ndarray] = None,
) -> Image.Image:
    """Siatka zajętości + warstwa z kamer (colour_layer_overlay / probability_layer_overlay)
    + robot, osie kamer i dane eksploracji (trajektoria, ścieżka A*, cel frontier).

    overlay: (size, size, 3) kolory warstwy; overlay_weight: (size, size) waga mieszania 0-1;
    cameras: nazwa -> odom_T_cam (4x4); mark: (row, col) komórki do wyróżnienia;
    trajectory / path: punkty (x, y) w odom; kolory jak w aplikacji mobilnej;
    crop_to: (size, size) bool — przycina do tych komórek zamiast do znanych w tym obrazie
    (dwa obrazy z tym samym crop_to mają identyczny kadr i skalę, np. mapy obok siebie).
    """
    size = grid.size
    base = occupancy_rgb(cell_map, size).astype(np.float32)
    if overlay is not None and overlay_weight is not None:
        weight = overlay_weight.astype(np.float32)[..., None]
        base = (1.0 - weight) * base + weight * overlay.astype(np.float32)
    pixels = base.astype(np.uint8)

    row0, row1, col0, col1 = 0, size, 0, size
    if crop:
        if crop_to is not None:
            known = crop_to
        else:
            known = np.zeros((size, size), dtype=bool)
            if overlay_weight is not None:
                known |= overlay_weight > 0
            if cell_map is not None:
                known |= cell_map != UNKNOWN
        if known.any():
            rows, cols = np.nonzero(known)
            margin = int(round(margin_m / grid.resolution))
            row0, row1 = max(rows.min() - margin, 0), min(rows.max() + margin + 1, size)
            col0, col1 = max(cols.min() - margin, 0), min(cols.max() + margin + 1, size)

    crop_pixels = pixels[row0:row1, col0:col1]
    height, width = crop_pixels.shape[:2]
    scale = max(1, min(8, _TARGET_SIZE_PX // max(height, width)))
    image = Image.fromarray(np.ascontiguousarray(np.flipud(crop_pixels))).resize(
        (width * scale, height * scale), Image.NEAREST
    )
    draw = ImageDraw.Draw(image)
    min_x, min_y = grid.min_xy

    def to_px(x: float, y: float) -> tuple[float, float]:
        col = (x - min_x) / grid.resolution - col0
        row = (y - min_y) / grid.resolution - row0
        return col * scale, (height - row) * scale

    if mark is not None:
        mark_row, mark_col = mark
        x0, y1 = (mark_col - col0) * scale, (height - (mark_row - row0)) * scale
        draw.rectangle([x0 - 2, y1 - scale - 2, x0 + scale + 2, y1 + 2], outline=MARK_COLOUR, width=3)

    for points, colour_line, width in ((trajectory, TRAJECTORY_COLOUR, 2), (path, PATH_COLOUR, 3)):
        if len(points) >= 2:
            draw.line([to_px(p[0], p[1]) for p in points], fill=colour_line, width=width)
    if goal is not None:
        gx, gy = to_px(goal[0], goal[1])
        draw.ellipse([gx - 6, gy - 6, gx + 6, gy + 6], fill=GOAL_COLOUR, outline=(17, 24, 39), width=2)

    for name, odom_T_cam in cameras.items():
        colour_line = CAMERA_COLOURS.get(name, (255, 255, 255))
        start = to_px(odom_T_cam[0, 3], odom_T_cam[1, 3])
        axis = odom_T_cam[:3, 2]
        end = to_px(odom_T_cam[0, 3] + axis[0] * 0.8, odom_T_cam[1, 3] + axis[1] * 0.8)
        draw.line([start, end], fill=colour_line, width=3)
        draw.text((end[0] + 3, end[1] - 6), name, fill=colour_line)

    if robot_xy is not None:
        rx, ry = to_px(*robot_xy)
        draw.ellipse([rx - 7, ry - 7, rx + 7, ry + 7], fill=ROBOT_COLOUR, outline=(255, 255, 255), width=2)
        if robot_yaw is not None:
            hx, hy = to_px(robot_xy[0] + 0.5 * math.cos(robot_yaw), robot_xy[1] + 0.5 * math.sin(robot_yaw))
            draw.line([(rx, ry), (hx, hy)], fill=ROBOT_COLOUR, width=3)

    # Podziałka 1 m.
    bar = scale / grid.resolution
    draw.line([(10, image.height - 12), (10 + bar, image.height - 12)], fill=(255, 255, 255), width=3)
    draw.text((14 + bar, image.height - 20), "1 m", fill=(255, 255, 255))
    return image


def overlay_image(
    projection: ViewProjection,
    grid: GridSpec,
    cell_map: Optional[np.ndarray],
    mode: str = "occupancy",
    alpha: float = 0.45,
    mark_cell: Optional[tuple[int, int]] = None,
    mark_pixel: Optional[tuple[int, int]] = None,
    probability: Optional[np.ndarray] = None,
) -> Image.Image:
    """Zdjęcie z kamery z nakładką.

    mode="occupancy": każdy piksel z głębią zabarwiony wg stanu swojej komórki (FREE / OCCUPIED / UNKNOWN),
    mode="grid": szachownica komórek + mocne linie co 1 m — siatka mapy narysowana w obrazie,
    mode="probability": mapa P(obiekt) (H, W); krycie rośnie z P, jak w prob_map_poc.
    """
    out = projection.view.rgb.astype(np.float32).copy()
    index = projection.cell_index
    valid = index >= 0

    if mode == "probability":
        if probability is None:
            raise ValueError("Brak mapy P(obiekt) dla tego zdjęcia.")
        weight = 0.6 * np.clip(probability, 0.0, 1.0)[..., None]
        out = (1.0 - weight) * out + weight * heat_colours(probability).astype(np.float32)
    elif mode == "grid":
        rows = np.where(valid, index // grid.size, 0)
        cols = np.where(valid, index % grid.size, 0)
        per_metre = max(1, int(round(1.0 / grid.resolution)))
        checker = valid & ((rows + cols) % 2 == 0)
        metre_line = valid & ((rows % per_metre == 0) | (cols % per_metre == 0))
        out[checker] = (1.0 - alpha) * out[checker] + alpha * 255.0
        out[metre_line] = 0.3 * out[metre_line] + 0.7 * np.array((255.0, 200.0, 0.0))
    else:
        states = np.full(index.shape, -1, dtype=np.int16)
        if cell_map is not None:
            states[valid] = cell_map.reshape(-1)[index[valid]]
        else:
            states[valid] = UNKNOWN
        for state, tint in TINT.items():
            mask = states == state
            out[mask] = (1.0 - alpha) * out[mask] + alpha * np.array(tint, dtype=np.float32)

    if mark_cell is not None:
        mask = index == mark_cell[0] * grid.size + mark_cell[1]
        out[mask] = 0.2 * out[mask] + 0.8 * np.array(MARK_COLOUR, dtype=np.float32)

    image = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))
    if mark_pixel is not None:
        draw = ImageDraw.Draw(image)
        u, v = mark_pixel
        draw.line([(u - 10, v), (u + 10, v)], fill=MARK_COLOUR, width=2)
        draw.line([(u, v - 10), (u, v + 10)], fill=MARK_COLOUR, width=2)
    return image
