"""Tryb awaryjny przy uszkodzonej kamerze (BLIND_CAMERAS) — włączany świadomie, domyślnie wyłączony.

Spot sam łączy obraz z działających kamer i staje, gdy nie widzi terenu, w który ma wejść.
Z martwą kamerą ma więc stały ślepy sektor. W trybie awaryjnym robot nie idzie w ten sektor:
gdy podcel w nim leży, tylko obraca się w miejscu, aż cel wyjdzie w pole widzenia działających
kamer, i dopiero wtedy idzie. Zabezpieczenia wizyjne Spota zostają włączone.

Przednie kamery Spota są zamontowane na krzyż: frontleft patrzy w prawo do przodu,
frontright w lewo do przodu.
"""

from __future__ import annotations

import math

# Kąt kierunku ruchu w układzie body (0 = przód, + = w lewo), stopnie: [od, do].
BLIND_SECTORS_DEG: dict[str, tuple[float, float]] = {
    "frontleft": (-75.0, -15.0),
    "frontright": (15.0, 75.0),
    "left": (60.0, 120.0),
    "right": (-120.0, -60.0),
    "back": (150.0, 210.0),
}


def parse_blind_cameras(value: str) -> list[str]:
    """'frontright, back' -> ['frontright', 'back']; nieznana nazwa to błąd konfiguracji."""
    names = [name.strip().lower() for name in value.split(",") if name.strip()]
    unknown = [name for name in names if name not in BLIND_SECTORS_DEG]
    if unknown:
        raise ValueError(
            f"Nieznane kamery w BLIND_CAMERAS: {unknown}. Dostępne: {sorted(BLIND_SECTORS_DEG)}."
        )
    return names


def in_blind_sector(bearing_rad: float, blind_cameras: list[str]) -> bool:
    deg = math.degrees(bearing_rad) % 360.0
    for name in blind_cameras:
        lo, hi = BLIND_SECTORS_DEG[name]
        lo, hi = lo % 360.0, hi % 360.0
        if (lo <= deg <= hi) if lo <= hi else (deg >= lo or deg <= hi):
            return True
    return False


def avoid_blind_sectors(
    vx: float, vy: float, v_rot: float, blind_cameras: list[str]
) -> tuple[float, float, float]:
    """Zeruje ruch postępowy, gdy kierunek ruchu wypada w ślepym sektorze (obrót zostaje)."""
    if not blind_cameras or math.hypot(vx, vy) < 1e-6:
        return vx, vy, v_rot
    if in_blind_sector(math.atan2(vy, vx), blind_cameras):
        return 0.0, 0.0, v_rot
    return vx, vy, v_rot
