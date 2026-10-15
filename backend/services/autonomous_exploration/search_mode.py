"""Tryby przeszukiwania: EXPLORE -> VERIFY -> FOUND (VLFM, ApexNav, OneMap — PROBABILITY_SEARCH_PLAN.md, faza 4).

EXPLORE: cel z search_goals.choose_goal.
VERIFY:  jest klaster komórek z P_cell >= tau_suspect -> podjedź na 0.6-2.0 m (linia widzenia, za każdym
         razem z innego miejsca), obróć przednie kamery na cel, odczekaj dwell_s. Po max_verify_views
         punktach bez potwierdzenia klaster jest ignorowany przez ignore_s (nie na zawsze — w symulacji
         trwałe ignorowanie gubiło prawdziwe cele).
FOUND:   P_cell >= tau_found ORAZ trafienia z >= min_views różnych pozycji robota. Wielokrotne klatki
         z jednej pozycji nie są niezależne (ten sam fałszywy alarm), widoki z różnych miejsc bardziej.
FOUND sprawdzany jest na wszystkich klastrach, także chwilowo ignorowanych.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from scipy import ndimage

from .cell_constants import OCCUPIED
from .search_goals import PathCosts

EXPLORE = "EXPLORE"
VERIFY = "VERIFY"
FOUND = "FOUND"

_EIGHT = np.ones((3, 3), dtype=bool)


@dataclass(frozen=True)
class SearchModeConfig:
    tau_suspect: float = 0.5
    tau_found: float = 0.95
    min_views: int = 2
    dwell_s: float = 3.0
    max_verify_views: int = 3
    ignore_s: float = 60.0
    verify_min_m: float = 0.6
    verify_max_m: float = 2.0
    revisit_separation_m: float = 0.7


@dataclass
class ModeUpdate:
    mode: str
    changed: bool  # zmiana trybu albo nowy cel weryfikacji -> replan od razu
    target_ij: Optional[tuple[float, float]] = None  # środek klastra (wiersz, kolumna), ułamkowo
    probability: float = 0.0  # max P_cell klastra


@dataclass
class SearchModeMachine:
    shape: tuple[int, int]
    resolution: float
    config: SearchModeConfig = field(default_factory=SearchModeConfig)

    def __post_init__(self) -> None:
        self.mode = EXPLORE
        self.target_ij: Optional[tuple[float, float]] = None
        self.probability = 0.0
        self.visited: list[tuple[int, int]] = []
        self._cluster: Optional[np.ndarray] = None
        self._ignore_until = np.zeros(self.shape)

    def update(self, t: float, cell_probability: np.ndarray, hits: dict[int, set]) -> ModeUpdate:
        """t: czas [s] (monotoniczny); hits: komórka (płaski indeks) -> pozycje robota z trafieniem."""
        if self.mode == FOUND:
            return ModeUpdate(FOUND, False, self.target_ij, self.probability)
        cfg = self.config

        confirmed = cell_probability >= cfg.tau_found
        if confirmed.any():
            labels, _ = ndimage.label(cell_probability >= cfg.tau_suspect, structure=_EIGHT)
            for k in np.unique(labels[confirmed]):
                cells = np.flatnonzero(labels == k)
                views: set = set()
                for cell in cells.tolist():
                    views |= hits.get(cell, set())
                if len(views) >= cfg.min_views:
                    self.mode = FOUND
                    self.target_ij = _centroid(cells, self.shape[1])
                    self.probability = float(cell_probability.reshape(-1)[cells].max())
                    return ModeUpdate(FOUND, True, self.target_ij, self.probability)

        suspects = (cell_probability >= cfg.tau_suspect) & (self._ignore_until <= t)
        if not suspects.any():
            changed = self.mode == VERIFY
            self.mode, self.target_ij, self._cluster, self.probability = EXPLORE, None, None, 0.0
            return ModeUpdate(EXPLORE, changed)

        labels, _ = ndimage.label(suspects, structure=_EIGHT)
        best = labels.reshape(-1)[int(np.argmax(np.where(suspects, cell_probability, 0.0)))]
        self._cluster = labels == best
        cells = np.flatnonzero(self._cluster)
        target = _centroid(cells, self.shape[1])
        moved = self.target_ij is None or math.hypot(target[0] - self.target_ij[0], target[1] - self.target_ij[1]) * self.resolution > 1.0
        changed = self.mode != VERIFY or moved
        if changed:
            self.visited = []
        self.mode, self.target_ij = VERIFY, target
        self.probability = float(cell_probability[self._cluster].max())
        return ModeUpdate(VERIFY, changed, target, self.probability)

    def verify_viewpoint(self, cell_map: np.ndarray, costs: PathCosts) -> Optional[tuple[int, int]]:
        """Najtańsza osiągalna komórka w pierścieniu wokół celu, z linią widzenia, z dala od poprzednich."""
        if self.target_ij is None:
            return None
        rr, cc = np.nonzero(np.isfinite(costs.cost))
        d = np.hypot(rr + 0.5 - self.target_ij[0], cc + 0.5 - self.target_ij[1]) * self.resolution
        ok = (d >= self.config.verify_min_m) & (d <= self.config.verify_max_m)
        for vi, vj in self.visited:
            ok &= np.hypot(rr - vi, cc - vj) * self.resolution > self.config.revisit_separation_m
        idx = np.flatnonzero(ok)
        if idx.size == 0:
            return None
        idx = idx[self._line_of_sight(cell_map, rr[idx] + 0.5, cc[idx] + 0.5)]
        if idx.size == 0:
            return None
        k = idx[int(np.argmin(costs.cost[rr[idx], cc[idx]]))]
        return int(rr[k]), int(cc[k])

    def viewpoint_done(self, robot_ij: tuple[int, int], t: float) -> None:
        """Robot obejrzał cel z punktu widokowego; po max_verify_views punktach klaster jest odkładany."""
        self.visited.append(robot_ij)
        if len(self.visited) >= self.config.max_verify_views:
            self.give_up(t)

    def give_up(self, t: float) -> None:
        if self._cluster is not None:
            self._ignore_until[ndimage.binary_dilation(self._cluster, iterations=3)] = t + self.config.ignore_s
        self.mode, self.target_ij, self._cluster, self.visited = EXPLORE, None, None, []

    def _line_of_sight(self, cell_map: np.ndarray, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """(N,) bool: brak OCCUPIED na odcinku punkt -> cel; ostatnie ~0.3 m pomijamy (obiekt może stać na meblu)."""
        target = np.array(self.target_ij)
        start = np.stack([rows, cols], axis=1)
        length = np.hypot(*(target[None] - start).T)
        ts = np.linspace(0.0, 1.0, 64)[None, :]
        # na każdym odcinku tylko punkty dalej niż 0.3 m od celu
        near_target = (1.0 - ts) * length[:, None] * self.resolution < 0.3
        pr = start[:, :1] * (1 - ts) + target[0] * ts
        pc = start[:, 1:] * (1 - ts) + target[1] * ts
        blocked = (cell_map[pr.astype(int), pc.astype(int)] == OCCUPIED) & ~near_target
        return ~blocked.any(axis=1)


def _centroid(cells: np.ndarray, width: int) -> tuple[float, float]:
    return float((cells // width).mean() + 0.5), float((cells % width).mean() + 0.5)
