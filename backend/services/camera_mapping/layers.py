"""Warstwy w rozmiarze siatki eksploracji budowane z punktów kamer + miara zgodności z siatką."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np

from services.autonomous_exploration.cell_constants import FREE, OCCUPIED

# Pasma wysokości nad podłogą [m] dla miary zgodności.
OBSTACLE_MIN_HEIGHT_M = 0.15
OBSTACLE_MAX_HEIGHT_M = 1.8
FLOOR_MAX_ABS_HEIGHT_M = 0.08


class ColourLayer:
    """Kolor każdej komórki w widoku z góry (jak ortofotomapa), w rozmiarze siatki zajętości.

    W każdym cyklu komórka dostaje kolor swojego najwyższego punktu (to, co widać z góry),
    a potem jest mieszana z poprzednią wartością (EMA), żeby szum głębi nie migotał.
    """

    def __init__(self, size: int, alpha: float = 0.5) -> None:
        self.size = size
        self.alpha = alpha
        self.rgb = np.zeros((size, size, 3), dtype=np.float32)
        self.observed = np.zeros((size, size), dtype=bool)
        self.last_seen = np.zeros((size, size), dtype=np.float64)

    def update(
        self,
        rows: np.ndarray,
        cols: np.ndarray,
        heights: np.ndarray,
        colours: np.ndarray,
        stamp: float,
    ) -> int:
        """Aktualizuje komórki; zwraca liczbę zaktualizowanych komórek."""
        if rows.size == 0:
            return 0
        flat = rows.astype(np.int64) * self.size + cols.astype(np.int64)
        # Sortowanie po komórce, a w komórce rosnąco po wysokości -> ostatni = najwyższy punkt.
        order = np.lexsort((heights, flat))
        flat_sorted = flat[order]
        is_last = np.append(flat_sorted[1:] != flat_sorted[:-1], True)
        chosen = order[is_last]
        cells = flat[chosen]
        new = colours[chosen].astype(np.float32)

        rgb = self.rgb.reshape(-1, 3)
        observed = self.observed.reshape(-1)
        was_observed = observed[cells][:, None]
        rgb[cells] = np.where(was_observed, (1.0 - self.alpha) * rgb[cells] + self.alpha * new, new)
        observed[cells] = True
        self.last_seen.reshape(-1)[cells] = stamp
        return int(cells.size)

    def image(self) -> tuple[np.ndarray, np.ndarray]:
        """(kolory uint8 [size, size, 3], maska obserwowanych komórek) — kopie."""
        return np.clip(self.rgb, 0, 255).astype(np.uint8), self.observed.copy()


class ProbabilityLayer:
    """P(obiekt) dla każdej komórki siatki (z mapy prawdopodobieństwa obrazu, object_probability).

    W cyklu komórka dostaje maksimum P swoich pikseli — mały obiekt nie ginie wśród pikseli
    podłogi w tej samej komórce. Potem EMA z poprzednią wartością: kolejne obserwacje bez obiektu
    stopniowo obniżają P (komórka "przeszukana"), a pojedynczy fałszywy alarm wygasa.
    """

    def __init__(self, size: int, alpha: float = 0.5) -> None:
        self.size = size
        self.alpha = alpha
        self.probability = np.zeros((size, size), dtype=np.float32)
        self.observed = np.zeros((size, size), dtype=bool)

    def update(self, rows: np.ndarray, cols: np.ndarray, values: np.ndarray) -> int:
        """values: P pikseli trafiających w komórki (rows, cols); zwraca liczbę komórek."""
        if rows.size == 0:
            return 0
        flat = rows.astype(np.int64) * self.size + cols.astype(np.int64)
        cycle_max = np.full(self.size * self.size, -1.0, dtype=np.float32)
        np.maximum.at(cycle_max, flat, values.astype(np.float32))
        cells = np.nonzero(cycle_max >= 0.0)[0]
        new = cycle_max[cells]

        probability = self.probability.reshape(-1)
        observed = self.observed.reshape(-1)
        probability[cells] = np.where(
            observed[cells], (1.0 - self.alpha) * probability[cells] + self.alpha * new, new
        )
        observed[cells] = True
        return int(cells.size)

    def image(self) -> tuple[np.ndarray, np.ndarray]:
        """(P [size, size] float32, maska obserwowanych komórek) — kopie."""
        return self.probability.copy(), self.observed.copy()


def dilate(mask: np.ndarray, radius: int) -> np.ndarray:
    """Dylatacja 8-sąsiedztwem (wektorowo; planner.inflate_obstacles jest pętlą Pythona)."""
    out = mask.astype(bool).copy()
    for _ in range(max(0, radius)):
        grown = out.copy()
        grown[1:, :] |= out[:-1, :]
        grown[:-1, :] |= out[1:, :]
        grown[:, 1:] |= out[:, :-1]
        grown[:, :-1] |= out[:, 1:]
        grown[1:, 1:] |= out[:-1, :-1]
        grown[1:, :-1] |= out[:-1, 1:]
        grown[:-1, 1:] |= out[1:, :-1]
        grown[:-1, :-1] |= out[1:, 1:]
        out = grown
    return out


@dataclass(frozen=True)
class MatchStats:
    """Czy punkty z kamer zgadzają się z siatką zajętości z Local Grid."""

    obstacle_points: int
    obstacle_on_occupied: Optional[float]  # odsetek punktów-przeszkód na komórkach OCCUPIED (±tolerancja)
    floor_points: int
    floor_on_free: Optional[float]  # odsetek punktów podłogi na komórkach FREE

    def to_dict(self) -> dict:
        return {
            "obstacle_points": self.obstacle_points,
            "obstacle_on_occupied": self.obstacle_on_occupied,
            "floor_points": self.floor_points,
            "floor_on_free": self.floor_on_free,
        }


def match_metric(
    rows: np.ndarray,
    cols: np.ndarray,
    heights: np.ndarray,
    cell_map: np.ndarray,
    tolerance_cells: int = 1,
) -> MatchStats:
    """rows/cols: komórki punktów (tylko na mapie); heights: wysokość nad podłogą [m]."""
    occupied = dilate(cell_map == OCCUPIED, tolerance_cells)
    free = cell_map == FREE

    obstacle = (heights > OBSTACLE_MIN_HEIGHT_M) & (heights < OBSTACLE_MAX_HEIGHT_M)
    floor = np.abs(heights) < FLOOR_MAX_ABS_HEIGHT_M
    n_obstacle = int(obstacle.sum())
    n_floor = int(floor.sum())
    on_occupied = float(occupied[rows[obstacle], cols[obstacle]].mean()) if n_obstacle else None
    on_free = float(free[rows[floor], cols[floor]].mean()) if n_floor else None
    return MatchStats(n_obstacle, on_occupied, n_floor, on_free)
