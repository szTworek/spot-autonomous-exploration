"""Bramka podobieństwa z histerezą (jak w detektorze krawędzi Canny'ego).

Łatka przechodzi niższy próg `low`, jeśli jest połączona (8-sąsiedztwo, przez łatki >= low)
z łatką, która przeszła wyższy próg `high`. Dalekie (małe) obiekty wypełniają łatki tylko
częściowo i mają niższe podobieństwo — histereza je zachowuje, a luźny szum bez silnego
"ziarna" dalej jest tłumiony. Odpowiednik hysteresis_gate z prob_map_poc/probability_map.py,
tylko bez OpenCV (siatka łatek ma ~32x43, więc wystarczy rozrost regionu w numpy).
"""

from __future__ import annotations

import numpy as np


def _grow_once(mask: np.ndarray) -> np.ndarray:
    """Dylatacja o 1 komórkę w 8-sąsiedztwie."""
    padded = np.pad(mask, 1)
    grown = np.zeros_like(mask)
    height, width = mask.shape
    for dr in (0, 1, 2):
        for dc in (0, 1, 2):
            grown |= padded[dr:dr + height, dc:dc + width]
    return grown


def hysteresis_mask(similarity: np.ndarray, high: float, low: float) -> np.ndarray:
    """True dla łatek >= low połączonych z łatką >= high."""
    candidate = similarity >= low
    region = similarity >= high
    while True:
        grown = _grow_once(region) & candidate
        if np.array_equal(grown, region):
            return region
        region = grown


def gate_thresholds(similarity: np.ndarray, high: float, low: float | None) -> np.ndarray:
    """Próg bramki dla każdej łatki: `low` w regionach połączonych z silnym ziarnem, inaczej `high`."""
    thresholds = np.full(similarity.shape, high, dtype=np.float32)
    if low is not None and low < high:
        thresholds[hysteresis_mask(similarity, high, low)] = low
    return thresholds
