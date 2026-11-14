"""Pojedyncza sesja trybu manualnego (singleton), analogicznie do managera eksploracji.

Tryb manualny i eksploracja wykluczają się — oba biorą lease robota.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from services.autonomous_exploration.manager import manager as exploration_manager
from services.camera_mapping.preview import CameraPreview

from .session import STATUS_CONNECTING, STATUS_IDLE, STATUS_RUNNING, ManualParams, ManualSession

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

    def use_session_factory(self, factory: Callable[[ManualParams], Any]) -> None:
        """Podmienia sesję na inną o tym samym interfejsie (mock z backend/mock — bez robota)."""
        self._session_factory = factory

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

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
        if session is None or session.status != STATUS_RUNNING:
            return False
        session.set_velocity(vx, vy, rot)
        return True

    def get_status(self) -> dict:
        with self._lock:
            session = self._session
            alive = self._thread is not None and self._thread.is_alive()
        if session is None:
            return {"status": STATUS_IDLE, "running": False, "error": None, "velocity": None, "limits": None}
        p = session.params
        return {
            "status": session.status,
            "running": alive and session.status in (STATUS_CONNECTING, STATUS_RUNNING),
            "error": session.error,
            "velocity": session.get_velocity() if session.status == STATUS_RUNNING else None,
            "limits": {"vx": p.max_vx, "vy": p.max_vy, "rot": p.max_rot},
        }

    def get_camera_preview(self) -> Optional[CameraPreview]:
        with self._lock:
            session = self._session
        return session.camera_preview if session is not None else None


manual_manager = ManualControlManager()
