"""Stałe stanów komórki mapy i konwersje świat ↔ indeksy siatki."""

from __future__ import annotations

import numpy as np

UNKNOWN = 0
FREE = 1
OCCUPIED = 2


def grid_size(half_extent: float, resolution: float) -> int:
    return int(round(2 * half_extent / resolution))


def make_empty_map(half_extent: float, resolution: float) -> np.ndarray:
    size = grid_size(half_extent, resolution)
    return np.full((size, size), UNKNOWN, dtype=np.uint8)


def world_xy_to_ij(
    x: float,
    y: float,
    origin_xy: np.ndarray,
    half_extent: float,
    resolution: float,
    size: int,
) -> tuple[int, int]:
    min_xy = origin_xy - half_extent
    ix = int(np.floor((x - min_xy[0]) / resolution))
    iy = int(np.floor((y - min_xy[1]) / resolution))
    return ix, iy


def ij_in_bounds(row: int, col: int, size: int) -> bool:
    return 0 <= row < size and 0 <= col < size


def ij_to_world_xy_center(
    row: int,
    col: int,
    origin_xy: np.ndarray,
    half_extent: float,
    resolution: float,
) -> tuple[float, float]:
    """Środek komórki: row = indeks wiersza (oś y), col = kolumna (oś x)."""
    min_xy = origin_xy - half_extent
    x = float(min_xy[0] + (col + 0.5) * resolution)
    y = float(min_xy[1] + (row + 0.5) * resolution)
    return x, y


def robot_xy_to_ij(
    xy: np.ndarray,
    origin_xy: np.ndarray,
    half_extent: float,
    resolution: float,
    size: int,
) -> tuple[int, int]:
    ix, iy = world_xy_to_ij(float(xy[0]), float(xy[1]), origin_xy, half_extent, resolution, size)
    return iy, ix
