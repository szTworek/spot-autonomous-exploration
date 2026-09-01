"""Dostęp do helperów obstacle_distance_map.

W backendzie moduł leży w tym samym pakiecie, więc po prostu go importujemy
(w odróżnieniu od szymon_examples, gdzie katalog 2d_map zaczynał się od cyfry).
"""

from __future__ import annotations

from types import ModuleType

from . import obstacle_distance_map


def load_obstacle_distance_map() -> ModuleType:
    return obstacle_distance_map
