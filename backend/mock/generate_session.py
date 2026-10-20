"""Generator nagrania sesji eksploracji dla trybu mock.

Uruchamiany RAZ, offline — wynik (JSON) jest commitowany i odtwarzany przez
MockExplorationEngine. Dzięki temu w runtime nie ma żadnej symulacji: backend
tylko czyta klatki z pliku.

Świat jest syntetyczny (kilka prostokątnych ścian) i służy wyłącznie temu, żeby
mapa na ekranie wyglądała sensownie. Nie ma tu żadnego związku z prawdziwą
logiką eksploracji — ta żyje w engine.py i w trybie mock się nie wykonuje.

Użycie:
    venv\\Scripts\\python.exe mock\\generate_session.py
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from services.autonomous_exploration.cell_constants import (  # noqa: E402
    FREE,
    OCCUPIED,
    grid_size,
)
from services.autonomous_exploration.snapshot import encode_grid  # noqa: E402

OUTPUT = Path(__file__).resolve().parent / "data" / "exploration_session.json"

# --- Parametry nagrania ---
HALF_EXTENT = 8.0
RESOLUTION = 0.1
PERIOD = 0.2  # 5 Hz
DURATION_S = 15.0
SENSOR_RANGE_M = 3.0  # zasięg "czujnika" odsłaniającego mapę
N_RAYS = 240

# Ściany świata jako prostokąty (x_min, y_min, x_max, y_max) w metrach,
# względem pozycji startowej robota w (0, 0).
WALLS: list[tuple[float, float, float, float]] = [
    # Zewnętrzne ściany pomieszczenia ~12 x 9 m.
    (-4.0, -3.5, 8.0, -3.2),   # dolna
    (-4.0, 5.2, 8.0, 5.5),     # górna
    (-4.3, -3.5, -4.0, 5.5),   # lewa
    (7.7, -3.5, 8.0, 5.5),     # prawa
    # Przegroda tworząca korytarz (z przejściem po prawej stronie).
    (1.5, -3.2, 1.8, 2.6),
    # Wysepka / przeszkoda wewnątrz.
    (4.0, 0.5, 5.2, 1.7),
    (-2.5, 1.5, -1.3, 2.3),
]

# Trasa robota (polilinia w metrach) — przechodzi przez przejście w przegrodzie.
WAYPOINTS: list[tuple[float, float]] = [
    (0.0, 0.0),
    (0.8, -1.8),
    (1.0, 3.2),
    (2.6, 3.6),
    (5.0, 3.4),
    (6.6, 1.8),
    (6.4, -1.4),
    (3.2, -2.2),
]


def is_wall(x: float, y: float) -> bool:
    for x0, y0, x1, y1 in WALLS:
        if x0 <= x <= x1 and y0 <= y <= y1:
            return True
    return False


def resample_path(waypoints: list[tuple[float, float]], n_points: int) -> list[tuple[float, float]]:
    """Rozkłada polilinię na n_points punktów o równym odstępie wzdłuż trasy."""
    segments: list[float] = []
    for a, b in zip(waypoints, waypoints[1:]):
        segments.append(math.hypot(b[0] - a[0], b[1] - a[1]))
    total = sum(segments)
    out: list[tuple[float, float]] = []
    for k in range(n_points):
        target = total * k / max(1, n_points - 1)
        acc = 0.0
        for (a, b), seg_len in zip(zip(waypoints, waypoints[1:]), segments):
            if acc + seg_len >= target or (a, b) == (waypoints[-2], waypoints[-1]):
                t = 0.0 if seg_len == 0 else (target - acc) / seg_len
                t = min(1.0, max(0.0, t))
                out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
                break
            acc += seg_len
    return out


def reveal(cell_map: np.ndarray, rx: float, ry: float, size: int) -> None:
    """Raycast wokół robota: odsłania FREE do pierwszej ściany, ścianę jako OCCUPIED."""
    step = RESOLUTION * 0.5
    max_steps = int(SENSOR_RANGE_M / step)
    for k in range(N_RAYS):
        ang = 2 * math.pi * k / N_RAYS
        dx, dy = math.cos(ang) * step, math.sin(ang) * step
        x, y = rx, ry
        for _ in range(max_steps):
            x += dx
            y += dy
            ix = int((x + HALF_EXTENT) / RESOLUTION)
            iy = int((y + HALF_EXTENT) / RESOLUTION)
            if not (0 <= ix < size and 0 <= iy < size):
                break
            if is_wall(x, y):
                cell_map[iy, ix] = OCCUPIED
                break
            cell_map[iy, ix] = FREE


def main() -> None:
    n_frames = int(round(DURATION_S / PERIOD))
    size = grid_size(HALF_EXTENT, RESOLUTION)
    poses = resample_path(WAYPOINTS, n_frames)

    cell_map = np.zeros((size, size), dtype=np.uint8)  # 0 == UNKNOWN
    extent = [-HALF_EXTENT, HALF_EXTENT, -HALF_EXTENT, HALF_EXTENT]
    trajectory: list[list[float]] = []
    frames: list[dict] = []

    for idx, (rx, ry) in enumerate(poses):
        nxt = poses[min(idx + 1, len(poses) - 1)]
        yaw = math.atan2(nxt[1] - ry, nxt[0] - rx) if (nxt != (rx, ry)) else 0.0

        reveal(cell_map, rx, ry, size)
        trajectory.append([round(rx, 4), round(ry, 4)])

        # "Zaplanowana ścieżka" = kilkanaście kolejnych pozycji na trasie.
        ahead = poses[idx : idx + 25]
        path = [[round(x, 4), round(y, 4)] for x, y in ahead]
        goal = path[-1] if path else None

        last = idx == len(poses) - 1
        frames.append(
            {
                "iteration": idx + 1,
                "status": "finished" if last else "running",
                "resolution": RESOLUTION,
                "half_extent": HALF_EXTENT,
                "origin_xy": [0.0, 0.0],
                "extent": extent,
                "robot": {"x": round(rx, 4), "y": round(ry, 4), "yaw": round(yaw, 4)},
                "trajectory": [list(p) for p in trajectory],
                "path": path,
                "goal": goal,
                "path_inflation_cells": 2,
                "grid": encode_grid(cell_map),
                "message": "Mock: koniec nagrania." if last else None,
            }
        )

    payload = {
        "version": 1,
        "description": "Syntetyczne 15 s eksploracji do trybu mock (bez Spota).",
        "period": PERIOD,
        "frames": frames,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(payload), encoding="utf-8")
    kb = OUTPUT.stat().st_size / 1024
    print(f"Zapisano {OUTPUT} — {len(frames)} klatek, {kb:.0f} KB")


if __name__ == "__main__":
    main()
