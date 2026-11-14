"""Obrót zdjęć z kamer Spota do pionu, zanim zobaczy je model P(obiekt).

Kamery Spota są zamontowane obrócone: przednie bokiem, prawa do góry nogami. Surowy obraz pokazuje więc
przedmiot przewrócony o 90° / 180°, a zdjęcia referencyjne przedmiotu (telefon) są w pionie — DINOv2 nie jest
odporny na obrót, więc cechy przedmiotu widzianego bokiem gorzej pasują do referencji.

Kąty jak w przykładach Spot SDK (external/spot-sdk/python/examples):
- get_image.py, spot_tensorflow_detector.py: ROTATION_ANGLE = frontleft -78°, frontright -102°, right 180°,
  left i back 0° (scipy.ndimage.rotate: ujemny = zgodnie z ruchem wskazówek zegara),
- get_depth_plus_visual_image.py, fiducial_follow.py: front -> cv2.ROTATE_90_CLOCKWISE, right -> ROTATE_180.
Obracamy o pełne ćwiartki (np.rot90 — dokładnie odwracalne, bez interpolacji i obcinania rogów); zostaje
przechył ±12° przednich kamer, dla modelu bez znaczenia.

Mapa P(obiekt) liczona na obrazie w pionie wraca do orientacji surowego obrazu (from_upright), więc piksele
dalej trafiają w te same komórki siatki (projekcja, kalibracja i głębia dotyczą surowego obrazu).
"""

from __future__ import annotations

import logging
from typing import Optional

import numpy as np

LOGGER = logging.getLogger(__name__)

# Liczba obrotów np.rot90 (k > 0: przeciwnie do ruchu wskazówek zegara, k < 0: zgodnie).
QUARTER_TURNS: dict[str, int] = {
    "frontleft": -1,  # 90° w prawo (SDK: -78°)
    "frontright": -1,  # 90° w prawo (SDK: -102°)
    "left": 0,
    "right": 2,  # 180°
    "back": 0,
}

_checked: set[str] = set()


def quarter_turns(source: str) -> int:
    return QUARTER_TURNS.get(source, 0)


def to_upright(image: np.ndarray, source: str) -> np.ndarray:
    """Surowy obraz kamery -> obraz w pionie (H, W[, C])."""
    k = quarter_turns(source)
    return np.ascontiguousarray(np.rot90(image, k)) if k else image


def from_upright(image: np.ndarray, source: str) -> np.ndarray:
    """Mapa policzona na obrazie w pionie -> z powrotem w orientacji surowego obrazu."""
    k = quarter_turns(source)
    return np.ascontiguousarray(np.rot90(image, -k)) if k else image


def geometric_quarter_turns(odom_T_cam: np.ndarray) -> Optional[int]:
    """Ile ćwiartek obrotu (jak np.rot90) stawia obraz do pionu wg pozy kamery: kierunek „do góry”
    świata (+z odom) rzutowany na płaszczyznę obrazu (x w prawo, y w dół). None, gdy kamera patrzy
    prawie pionowo i kierunek jest nieokreślony."""
    up = odom_T_cam[:3, :3].T @ np.array([0.0, 0.0, 1.0])
    d = np.array([up[0], up[1]])
    if np.linalg.norm(d) < 0.3:
        return None
    best_k, best_score = 0, -np.inf
    for k in range(4):
        score = -d[1]  # jak bardzo „góra świata” wskazuje w górę obrazu (0, -1)
        if score > best_score:
            best_k, best_score = k, score
        d = np.array([d[1], -d[0]])  # obrót o 90° przeciwnie do wskazówek zegara (jak np.rot90 k=1)
    return best_k if best_k <= 2 else best_k - 4


def check_against_pose(source: str, odom_T_cam: np.ndarray) -> None:
    """Diagnostyka (raz na kamerę): czy obrót z tabeli SDK zgadza się z pozą kamery z robota."""
    if source in _checked:
        return
    _checked.add(source)
    geometric = geometric_quarter_turns(odom_T_cam)
    expected = quarter_turns(source)
    if geometric is None:
        return
    if geometric % 4 == expected % 4:
        LOGGER.info("Kamera %s: obrót do pionu %d×90° — zgodny z pozą kamery.", source, expected)
    else:
        LOGGER.warning(
            "Kamera %s: obrót do pionu z tabeli (%d×90°) różni się od pozy kamery (%d×90°) — sprawdź QUARTER_TURNS.",
            source,
            expected,
            geometric,
        )
