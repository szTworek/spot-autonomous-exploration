"""Snapshot stanu eksploracji do strumieniowania (backend NIE rysuje mapy).

Siatka mapy jest kompresowana (zlib) i kodowana base64 — frontend dekompresuje i rysuje.
"""

from __future__ import annotations

import base64
import zlib
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

# Maks. liczba punktów trajektorii w jednym snapshot (decymacja, by nie rosło bez końca).
_MAX_TRAJECTORY_POINTS = 600


def encode_grid(cell_map: np.ndarray) -> dict:
    """Koduje siatkę uint8 (UNKNOWN/FREE/OCCUPIED) jako zlib+base64.

    Zwraca: {rows, cols, dtype, encoding, data}. Surowe dane są w porządku wierszowym (C-order).
    """
    arr = np.ascontiguousarray(cell_map, dtype=np.uint8)
    compressed = zlib.compress(arr.tobytes(), level=6)
    return {
        "rows": int(arr.shape[0]),
        "cols": int(arr.shape[1]),
        "dtype": "uint8",
        "encoding": "zlib+base64",
        "data": base64.b64encode(compressed).decode("ascii"),
    }


def _decimate(points: list, max_points: int) -> list:
    n = len(points)
    if n <= max_points:
        return points
    step = (n + max_points - 1) // max_points
    decimated = points[::step]
    if decimated and decimated[-1] != points[-1]:
        decimated.append(points[-1])
    return decimated


@dataclass
class MapSnapshot:
    """Jednorazowy stan eksploracji wysyłany na WebSocket."""

    iteration: int
    status: str
    resolution: float
    half_extent: float
    origin_xy: Optional[tuple[float, float]] = None
    extent: Optional[list[float]] = None
    robot: Optional[dict] = None  # {"x":..., "y":..., "yaw":...}
    trajectory: list[list[float]] = field(default_factory=list)
    path: list[list[float]] = field(default_factory=list)
    goal: Optional[list[float]] = None
    path_inflation_cells: int = 0
    grid: Optional[dict] = None
    message: Optional[str] = None
    # Tryb przeszukiwania (goal_strategy="belief"): {"mode", "target": [x, y] | None, "probability"}.
    search: Optional[dict] = None
    # Surowa kopia siatki dla wątku kamer (nie jest wysyłana na WebSocket).
    cells: Optional[np.ndarray] = field(default=None, repr=False, compare=False)

    def to_message(self) -> dict:
        return {
            "type": "snapshot",
            "iteration": self.iteration,
            "status": self.status,
            "resolution": self.resolution,
            "half_extent": self.half_extent,
            "origin_xy": list(self.origin_xy) if self.origin_xy is not None else None,
            "extent": self.extent,
            "robot": self.robot,
            "trajectory": _decimate(self.trajectory, _MAX_TRAJECTORY_POINTS),
            "path": self.path,
            "goal": self.goal,
            "path_inflation_cells": self.path_inflation_cells,
            "grid": self.grid,
            "message": self.message,
            "search": self.search,
        }
