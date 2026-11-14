"""Tryb mock (SPOT_MODE=mock): backend bez robota i bez GPU.

Cały mock jest w tym folderze — można go usunąć, backend w trybie real działa dalej.
Mock nic nie liczy, tylko odtwarza gotowe pliki z data/:
- exploration_session.json: nagrana sesja eksploracji (klatki mapy, robot, ścieżka),
- search.json: przebieg szukania obiektu EXPLORE -> VERIFY -> FOUND (gdy goal_strategy=belief),
- layers/*.png: stałe obrazki warstw mapy pod /exploration/map.png,
- manual.py: tryb manualny bez robota (komendy tylko w logu).
Kamer nie udaje — ich endpointy odpowiadają tak jak w real, gdy nie ma obrazu.
"""

from __future__ import annotations

from fastapi import FastAPI

from config import get_settings

from .engine import MockExplorationEngine
from .manual import MockManualSession
from .router import router


def install(app: FastAPI, manager) -> None:
    """Podpina mock: silnik odtwarzający nagranie i endpointy ze stałymi odpowiedziami.

    Wołać przed dołączeniem pozostałych routerów, żeby endpointy mocka miały pierwszeństwo.
    """
    loop = get_settings().mock_loop
    manager.use_engine_factory(lambda params: MockExplorationEngine(params=params, loop=loop))
    from services.manual_control.manager import manual_manager

    manual_manager.use_session_factory(MockManualSession)  # tryb manualny bez robota
    app.include_router(router)
