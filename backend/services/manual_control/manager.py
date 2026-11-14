"""Pojedyncza sesja trybu manualnego (singleton), analogicznie do managera eksploracji.

Tryb manualny i eksploracja wykluczają się — oba biorą lease robota.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from services.autonomous_exploration.manager import manager as exploration_manager
from services.camera_mapping.preview import CameraPreview

from .session import (
    STATUS_CONNECTING,
    STATUS_ERROR,
    STATUS_IDLE,
    STATUS_RUNNING,
    STATUS_STOPPED,
    ManualParams,
    ManualSession,
)

# Status silnika eksploracji -> status trybu manualnego (manual z szukaniem działa w silniku).
_ENGINE_STATUS = {
    "idle": STATUS_IDLE,
    "connecting": STATUS_CONNECTING,
    "running": STATUS_RUNNING,
    "finished": STATUS_STOPPED,
    "stopped": STATUS_STOPPED,
    "error": STATUS_ERROR,
}

LOGGER = logging.getLogger(__name__)


class ManualBusyError(RuntimeError):
    """Sesja manualna już trwa albo robot jest zajęty eksploracją."""


class ManualConfigError(RuntimeError):
    """Brak danych logowania do Spota."""


class ManualControlManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session: Optional[Any] = None
        self._thread: Optional[threading.Thread] = None
        self._session_factory: Optional[Callable[[ManualParams], Any]] = None
        self._search_active = False  # ostatnie sterowanie to manual z szukaniem (silnik eksploracji)

    def use_session_factory(self, factory: Callable[[ManualParams], Any]) -> None:
        """Podmienia sesję na inną o tym samym interfejsie (mock z backend/mock — bez robota)."""
        self._session_factory = factory

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def _search_engine(self) -> Optional[Any]:
        """Silnik eksploracji w trybie control="manual" (manual z szukaniem przedmiotu), jeśli to on
        jest ostatnią sesją sterowania; None, gdy działa / działała zwykła sesja manualna."""
        with self._lock:
            if not self._search_active:
                return None
        engine = exploration_manager.get_engine()
        if engine is None or getattr(engine, "manual_command", None) is None:
            return None
        return engine

    def mark_search_started(self) -> None:
        """Wołane po starcie silnika z control="manual" — od teraz komendy i status idą do niego."""
        with self._lock:
            self._search_active = True

    def stop_any(self) -> bool:
        """Kończy sterowanie: zwykłą sesję albo manual z szukaniem (silnik eksploracji)."""
        if self.stop():
            return True
        engine = self._search_engine()
        if engine is not None and exploration_manager.is_running():
            return exploration_manager.stop()
        return False

    def start(
        self,
        params: ManualParams,
        hostname: str,
        username: str,
        password: str,
        estop_name: str,
        estop_timeout_sec: float,
    ) -> None:
        factory = self._session_factory
        if factory is None and not (hostname and username and password):
            raise ManualConfigError("Brak danych logowania do Spota (SPOT_HOSTNAME/SPOT_USERNAME/SPOT_PASSWORD).")
        if exploration_manager.is_running():
            raise ManualBusyError("Trwa misja poszukiwania — zatrzymaj ją przed trybem manualnym.")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise ManualBusyError("Tryb manualny już działa.")
            if factory is not None:
                session = factory(params)
            else:
                session = ManualSession(params, hostname, username, password, estop_name, estop_timeout_sec)
            thread = threading.Thread(target=session.run, name="manual-control", daemon=True)
            self._search_active = False
            self._session = session
            self._thread = thread
            thread.start()
        LOGGER.info("Tryb manualny wystartowany (%s).", type(session).__name__)

    def stop(self, join_timeout: float = 15.0) -> bool:
        """Zatrzymuje robota i kończy sesję. Zwraca True, jeśli sesja była aktywna."""
        with self._lock:
            session = self._session
            thread = self._thread
        if session is None or thread is None or not thread.is_alive():
            return False
        session.request_stop()
        thread.join(timeout=join_timeout)
        if thread.is_alive():
            LOGGER.warning("Wątek trybu manualnego nie zakończył się w %.1fs.", join_timeout)
        return True

    def set_velocity(self, vx: float, vy: float, rot: float) -> bool:
        """Ustawia komendę (znormalizowaną do [-1, 1]); False, gdy robot nie jest gotowy."""
        with self._lock:
            session = self._session
            own_alive = self._thread is not None and self._thread.is_alive()
        if own_alive and session is not None:
            if session.status != STATUS_RUNNING:
                return False
            session.set_velocity(vx, vy, rot)
            return True
        engine = self._search_engine()
        if engine is None or engine.status != "running":
            return False
        engine.manual_command.set(vx, vy, rot)
        return True

    def get_status(self) -> dict:
        engine = self._search_engine()
        if engine is not None:
            status = _ENGINE_STATUS.get(engine.status, STATUS_IDLE)
            limits = engine.manual_command.params
            return {
                "status": status,
                "running": exploration_manager.is_running() and status in (STATUS_CONNECTING, STATUS_RUNNING),
                "error": engine.error,
                "velocity": engine.manual_command.velocity() if status == STATUS_RUNNING else None,
                "limits": {"vx": limits.max_vx, "vy": limits.max_vy, "rot": limits.max_rot},
                "search": True,
            }
        with self._lock:
            session = self._session
            alive = self._thread is not None and self._thread.is_alive()
        if session is None:
            return {"status": STATUS_IDLE, "running": False, "error": None, "velocity": None, "limits": None, "search": False}
        p = session.params
        return {
            "status": session.status,
            "running": alive and session.status in (STATUS_CONNECTING, STATUS_RUNNING),
            "error": session.error,
            "velocity": session.get_velocity() if session.status == STATUS_RUNNING else None,
            "limits": {"vx": p.max_vx, "vy": p.max_vy, "rot": p.max_rot},
            "search": False,
        }

    def get_camera_preview(self) -> Optional[CameraPreview]:
        with self._lock:
            session = self._session
        return session.camera_preview if session is not None else None


manual_manager = ManualControlManager()
