"""Zarządzanie pojedynczą sesją eksploracji (singleton).

Jedna sesja naraz: pętla bosdyn działa w osobnym wątku, FastAPI tylko steruje i czyta stan.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from .engine import (
    STATUS_CONNECTING,
    STATUS_IDLE,
    STATUS_RUNNING,
    ExplorationEngine,
)
from services.camera_mapping.preview import CameraPreview
from services.camera_mapping.worker import CameraMappingWorker

from .params import ExplorationParams
from .snapshot import MapSnapshot

LOGGER = logging.getLogger(__name__)

_ACTIVE_STATUSES = (STATUS_CONNECTING, STATUS_RUNNING)


class ExplorationAlreadyRunningError(RuntimeError):
    """Próba startu, gdy sesja już trwa."""


class ExplorationConfigError(RuntimeError):
    """Brak wymaganej konfiguracji (np. danych logowania do Spota)."""


class ExplorationManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._engine: Optional[Any] = None
        self._thread: Optional[threading.Thread] = None
        self._engine_factory: Optional[Callable[[ExplorationParams], Any]] = None

    def use_engine_factory(self, factory: Callable[[ExplorationParams], Any]) -> None:
        """Podmienia silnik na inny o tym samym interfejsie (np. mock z folderu backend/mock).
        Taki silnik nie łączy się ze Spotem, więc dane logowania nie są wtedy wymagane."""
        self._engine_factory = factory

    def is_running(self) -> bool:
        with self._lock:
            return self._is_running_locked()

    def _is_running_locked(self) -> bool:
        if self._engine is None or self._thread is None:
            return False
        if not self._thread.is_alive():
            return False
        return self._engine.status in _ACTIVE_STATUSES or self._thread.is_alive()

    def start(
        self,
        params: ExplorationParams,
        hostname: str,
        username: str,
        password: str,
        estop_name: str,
        estop_timeout_sec: float,
    ) -> None:
        factory = self._engine_factory
        if factory is None and not (hostname and username and password):
            raise ExplorationConfigError(
                "Brak danych logowania do Spota (SPOT_HOSTNAME/SPOT_USERNAME/SPOT_PASSWORD)."
            )
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise ExplorationAlreadyRunningError("Sesja eksploracji już trwa.")

            if factory is not None:
                engine = factory(params)
            else:
                engine = ExplorationEngine(
                    params=params,
                    hostname=hostname,
                    username=username,
                    password=password,
                    estop_name=estop_name,
                    estop_timeout_sec=estop_timeout_sec,
                )
            thread = threading.Thread(
                target=engine.run, name="exploration-engine", daemon=True
            )
            self._engine = engine
            self._thread = thread
            thread.start()
            LOGGER.info("Sesja eksploracji wystartowana (%s).", type(engine).__name__)

    def stop(self, join_timeout: float = 15.0) -> bool:
        """Żąda zatrzymania i czeka na zakończenie wątku. Zwraca True, jeśli była aktywna sesja."""
        with self._lock:
            engine = self._engine
            thread = self._thread
        if engine is None or thread is None:
            return False
        engine.request_stop()
        thread.join(timeout=join_timeout)
        stopped_cleanly = not thread.is_alive()
        if not stopped_cleanly:
            LOGGER.warning("Wątek eksploracji nie zakończył się w %.1fs.", join_timeout)
        return True

    def set_speed(self, v_max: float) -> bool:
        """Prędkość bieżącej misji; False, gdy żadna nie działa."""
        with self._lock:
            engine = self._engine
            running = self._is_running_locked()
        if engine is None or not running or not hasattr(engine, "set_speed"):
            return False
        engine.set_speed(v_max)
        return True

    def get_status(self) -> dict:
        with self._lock:
            engine = self._engine
            running = self._is_running_locked()
        if engine is None:
            return {"status": STATUS_IDLE, "running": False, "iteration": 0, "error": None}
        snapshot = engine.get_latest_snapshot()
        return {
            "status": engine.status,
            "running": running,
            "iteration": engine.iteration,
            "error": engine.error,
            "goal_strategy": engine.params.goal_strategy,
            "object_probability": engine.params.object_probability,  # czy misja liczy P(obiekt)
            "search": snapshot.search if snapshot is not None else None,  # tryb EXPLORE/VERIFY/FOUND + cel
            "message": snapshot.message if snapshot is not None else None,
            "speed": getattr(engine, "speed", engine.params.v_max),  # max prędkość liniowa [m/s]
            "phase": getattr(engine, "phase", None),  # search / homing (powrót na start w eksperymencie)
        }

    def get_latest_snapshot(self) -> Optional[MapSnapshot]:
        with self._lock:
            engine = self._engine
        if engine is None:
            return None
        return engine.get_latest_snapshot()

    def get_camera_preview(self) -> Optional[CameraPreview]:
        """Podgląd kamer na żywo bieżącej sesji (None, gdy wyłączony lub brak sesji)."""
        with self._lock:
            engine = self._engine
        return engine.camera_preview if engine is not None else None

    def get_camera_worker(self) -> Optional[CameraMappingWorker]:
        """Wątek kamer bieżącej (lub ostatniej) sesji — po zakończeniu zostają jego ostatnie dane."""
        with self._lock:
            engine = self._engine
        if engine is None:
            return None
        return engine.camera_worker

    def get_engine(self) -> Optional[Any]:
        """Bieżący / ostatni silnik (np. do komend trybu manualnego z szukaniem)."""
        with self._lock:
            return self._engine

    def wait(self, timeout: float) -> bool:
        """Czeka na koniec wątku bieżącej sesji; True = sesja zakończona (albo jej nie ma)."""
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout=timeout)
        return not thread.is_alive()

    def last_run_result(self) -> Optional[dict]:
        """Wiersz dziennika ostatniej zakończonej misji (ExplorationEngine.run_result); mock go nie ma."""
        with self._lock:
            engine = self._engine
        return getattr(engine, "run_result", None) if engine is not None else None

    def get_capture(self) -> Optional[Any]:
        """Zrzut kamer z końca bieżącej / ostatniej misji (MissionCapture) albo None."""
        with self._lock:
            engine = self._engine
        return getattr(engine, "capture", None) if engine is not None else None


# Singleton współdzielony przez routery.
manager = ExplorationManager()
