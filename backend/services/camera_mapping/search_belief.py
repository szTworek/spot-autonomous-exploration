"""Bayesowska mapa przeszukania: dla każdej komórki suma log-ilorazów wiarygodności L(c).

Zastępuje (do podejmowania decyzji) średnią kroczącą z ProbabilityLayer. Wzory i wykresy:
poc_ml/frontier_probability_tradeoff_poc.ipynb, plan: PROBABILITY_SEARCH_PLAN.md (faza 2).

Model czujnika — szansa, że detektor odpali, jeśli obiekt NAPRAWDĘ jest w komórce:
    P_d(r, theta) = p_d_max * f_range(r) * cos^2(theta / theta_half * pi/2)     (kąt jak w VLFM)
Wynik p detektora traktujemy jako miękki dowód "detektor odpalił" (virtual evidence, Pearl):
    q1 = 1 - (1 - P_d)(1 - P_fa)                      obiekt wykryty LUB fałszywy alarm
    LR = (p q1 + (1-p)(1-q1)) / (p P_fa + (1-p)(1-P_fa))
    L(c) <- clip(L(c) + log LR, l_min, l_max)          filtr log-odds jak w siatkach zajętości
Odczyty:
    P_cell(c) = sigmoid(logit(p0) + L(c))              "czy w tej komórce jest obiekt" — decyzje
    w(c)      = prior(c) * exp(L(c))                    nieznormalizowany posterior jednego celu — planowanie
p = 0.5 albo P_d = 0 dają LR = 1: niepewny wynik lub komórka poza zasięgiem nic nie zmienia.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

import numpy as np

from services.autonomous_exploration.cell_constants import OCCUPIED


@dataclass(frozen=True)
class DetectorModel:
    """Założony model detektora — do skalibrowania na robocie (plan, faza 1)."""

    p_d_max: float = 0.7  # szansa trafienia z bliska, na osi kamery
    r_good: float = 1.8  # [m] do tej odległości pełna skuteczność
    r_max: float = 3.5  # [m] od tej odległości detektor nic nie widzi (P_d = 0)
    p_fa: float = 0.02  # fałszywy alarm na komórkę i spojrzenie
    p0: float = 0.01  # prior "w tej komórce jest obiekt" dla odczytu P_cell
    l_min: float = -4.0
    l_max: float = 8.0
    hit_threshold: float = 0.5  # p powyżej -> "trafienie" (reguła wielu punktów widzenia)
    occupied_prior: float = 0.3  # prior(c) komórek OCCUPIED (obiekt może leżeć na meblu)


def range_factor(r: np.ndarray, model: DetectorModel) -> np.ndarray:
    return np.clip((model.r_max - np.asarray(r, dtype=np.float64)) / (model.r_max - model.r_good), 0.0, 1.0)


def angle_factor(angle_ratio: np.ndarray) -> np.ndarray:
    """angle_ratio = theta / theta_half (0 na osi optycznej, 1 na krawędzi obrazu)."""
    return np.cos(np.clip(np.asarray(angle_ratio, dtype=np.float64), -1.0, 1.0) * (math.pi / 2)) ** 2


def detection_probability(r: np.ndarray, angle_ratio: np.ndarray, model: DetectorModel) -> np.ndarray:
    return model.p_d_max * range_factor(r, model) * angle_factor(angle_ratio)


def log_likelihood_ratio(p: np.ndarray, p_d: np.ndarray, p_fa: float) -> np.ndarray:
    """log LR miękkiego wyniku p (virtual evidence); p, p_d w [0, 1]."""
    p = np.clip(np.asarray(p, dtype=np.float64), 0.0, 1.0)
    q1 = 1.0 - (1.0 - np.asarray(p_d, dtype=np.float64)) * (1.0 - p_fa)
    return np.log((p * q1 + (1 - p) * (1 - q1)) / (p * p_fa + (1 - p) * (1 - p_fa)))


def pixel_angle_ratio(u: np.ndarray, cx: float, fx: float, width: int) -> np.ndarray:
    """Kąt piksela od osi optycznej (w poziomie) jako ułamek połowy poziomego FOV kamery."""
    theta = np.arctan(np.abs(np.asarray(u, dtype=np.float64) - cx) / fx)
    theta_half = math.atan(max(cx, width - cx) / fx)
    return theta / theta_half


def sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-x))


class SearchBelief:
    """L(c) dla siatki size x size + log trafień (z których pozycji robota detektor odpalił na komórce)."""

    def __init__(self, size: int, model: Optional[DetectorModel] = None, hit_position_step: float = 0.5) -> None:
        self.size = size
        self.model = model or DetectorModel()
        self.log_odds = np.zeros((size, size), dtype=np.float32)
        self.observed = np.zeros((size, size), dtype=bool)
        self.hits: dict[int, set[tuple[int, int]]] = {}
        self._hit_position_step = hit_position_step
        self.updates = 0

    @property
    def l0(self) -> float:
        return math.log(self.model.p0 / (1.0 - self.model.p0))

    def update(
        self,
        rows: np.ndarray,
        cols: np.ndarray,
        p: np.ndarray,
        depth: np.ndarray,
        angle_ratio: np.ndarray,
        robot_xy: Optional[tuple[float, float]] = None,
    ) -> int:
        """Piksele jednego cyklu (wszystkie kamery) -> aktualizacja komórek; zwraca liczbę komórek.

        W komórce: p = maksimum po jej pikselach (jak ProbabilityLayer — mały obiekt nie ginie wśród
        pikseli podłogi), P_d = najlepsza jakość widoku wśród jej pikseli.
        """
        if rows.size == 0:
            return 0
        flat = rows.astype(np.int64) * self.size + cols.astype(np.int64)
        p_cell = np.full(self.size * self.size, -1.0)
        np.maximum.at(p_cell, flat, np.asarray(p, dtype=np.float64))
        pd_cell = np.zeros(self.size * self.size)
        np.maximum.at(pd_cell, flat, detection_probability(depth, angle_ratio, self.model))
        cells = np.flatnonzero(p_cell >= 0.0)
        p_c, pd_c = p_cell[cells], pd_cell[cells]

        log_odds = self.log_odds.reshape(-1)
        log_odds[cells] = np.clip(
            log_odds[cells] + log_likelihood_ratio(p_c, pd_c, self.model.p_fa), self.model.l_min, self.model.l_max
        )
        self.observed.reshape(-1)[cells] = True
        if robot_xy is not None:
            position = (round(robot_xy[0] / self._hit_position_step), round(robot_xy[1] / self._hit_position_step))
            for cell in cells[p_c > self.model.hit_threshold].tolist():
                self.hits.setdefault(cell, set()).add(position)
        self.updates += 1
        return int(cells.size)

    def cell_probability(self) -> np.ndarray:
        return sigmoid(self.l0 + self.log_odds)

    def weights(self, cell_map: Optional[np.ndarray] = None) -> np.ndarray:
        """w(c) = prior(c) * exp(L(c)) — komórki niewidziane zachowują prior (stąd bierze się eksploracja)."""
        prior = 1.0 if cell_map is None else np.where(cell_map == OCCUPIED, self.model.occupied_prior, 1.0)
        return prior * np.exp(self.log_odds.astype(np.float64))

    def hit_positions(self, cells: np.ndarray) -> set[tuple[int, int]]:
        """Różne (skwantowane) pozycje robota, z których detektor odpalił na którejś z komórek."""
        out: set[tuple[int, int]] = set()
        for cell in np.asarray(cells).ravel().tolist():
            out |= self.hits.get(cell, set())
        return out

    def searched_mask(self, threshold: float = -1.0) -> np.ndarray:
        """Komórki przeszukane: powtarzane braki wykrycia zepchnęły L poniżej progu."""
        return self.log_odds < threshold

    def copy_state(self) -> tuple[np.ndarray, dict[int, set[tuple[int, int]]]]:
        return self.log_odds.copy(), {cell: set(positions) for cell, positions in self.hits.items()}
