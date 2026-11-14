"""Tryb manualny: sterowanie Spotem z aplikacji (joystick / WASD) i podgląd wszystkich kamer.

Sesja w osobnym wątku: logowanie, E-Stop, lease, włączenie silników i wstanie, podgląd kamer
(ten sam CameraPreview co w eksploracji), a potem pętla ~10 Hz wysyłająca ostatnią komendę
prędkości z aplikacji. Komendy przychodzą znormalizowane do [-1, 1] i są skalowane tutaj
do limitów z ManualParams, więc aplikacja nie może przekroczyć prędkości ustawionych w backendzie.

Bezpieczeństwo (deadman): komenda starsza niż `deadman_s` jest traktowana jak zero — robot staje,
gdy aplikacja przestanie wysyłać (zerwane Wi-Fi, zamknięta karta, puszczony joystick).
Do tego każda komenda prędkości ma na robocie własny horyzont (VELOCITY_CMD_HORIZON_S).
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from bosdyn.client.image import ImageClient
from bosdyn.client.lease import LeaseClient, LeaseKeepAlive
from bosdyn.client.robot_command import RobotCommandClient
from pydantic import BaseModel, Field

from services.autonomous_exploration.spot_client import (
    connect_robot,
    power_on_and_stand,
    register_estop,
    send_velocity_body,
    stop_robot,
)
from services.camera_mapping.preview import CameraPreview

LOGGER = logging.getLogger(__name__)

STATUS_IDLE = "idle"
STATUS_CONNECTING = "connecting"
STATUS_RUNNING = "running"
STATUS_STOPPED = "stopped"
STATUS_ERROR = "error"

CAMERA_SOURCES = ("frontleft", "frontright", "left", "right", "back")


class ManualParams(BaseModel):
    max_vx: float = Field(default=0.5, gt=0.0, le=1.5, description="Max prędkość przód/tył [m/s].")
    max_vy: float = Field(default=0.4, gt=0.0, le=1.0, description="Max prędkość w bok [m/s].")
    max_rot: float = Field(default=0.8, gt=0.0, le=1.5, description="Max prędkość obrotu [rad/s].")
    rate_hz: float = Field(default=10.0, ge=2.0, le=30.0, description="Częstotliwość wysyłania komend [Hz].")
    deadman_s: float = Field(
        default=0.5, gt=0.0, le=2.0, description="Po tylu sekundach bez komendy z aplikacji robot staje."
    )
    camera_preview_hz: float = Field(default=10.0, ge=0.0, description="Podgląd kamer [kl./s]; 0 = wyłączony.")
    stand_timeout: float = Field(default=10.0, gt=0.0, description="Limit czasu na wstanie [s].")
    blind_cameras: list[str] = Field(default_factory=list, description="Kamery, których nie odpytujemy.")
    search: bool = Field(
        default=False,
        description="Szukanie przedmiotu podczas sterowania (VISION=on): sesja działa w silniku eksploracji "
        "(mapa, P(obiekt), wykrycie obiektu), a robot jedzie według komend z aplikacji.",
    )


def _clamp(value: float) -> float:
    return max(-1.0, min(1.0, float(value)))


class ManualCommand:
    """Ostatnia komenda ruchu z aplikacji: osie w [-1, 1], deadman i skalowanie do limitów ManualParams.
    Używa jej sesja manualna i silnik eksploracji w trybie control="manual"."""

    def __init__(self, params: ManualParams, clock: Callable[[], float] = time.monotonic) -> None:
        self.params = params
        self._clock = clock
        self._lock = threading.Lock()
        self._command = (0.0, 0.0, 0.0)
        self._at = float("-inf")

    def set(self, vx: float, vy: float, rot: float) -> None:
        with self._lock:
            self._command = (_clamp(vx), _clamp(vy), _clamp(rot))
            self._at = self._clock()

    def velocity(self) -> dict:
        """Prędkość dla robota teraz [m/s, rad/s]; zero, gdy komenda jest starsza niż deadman_s."""
        with self._lock:
            fresh = self._clock() - self._at <= self.params.deadman_s
            vx, vy, rot = self._command if fresh else (0.0, 0.0, 0.0)
        p = self.params
        return {"vx": vx * p.max_vx, "vy": vy * p.max_vy, "rot": rot * p.max_rot}

    @staticmethod
    def is_moving(velocity: dict) -> bool:
        return any(abs(v) > 1e-3 for v in velocity.values())


class ManualSessionBase:
    """Wspólny stan sesji (komenda, status, stop) — dziedziczy też mock z backend/mock."""

    def __init__(self, params: ManualParams) -> None:
        self.params = params
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._status = STATUS_IDLE
        self._error: Optional[str] = None
        self._command = ManualCommand(params)
        self._camera_preview: Optional[CameraPreview] = None

    # --- API dla managera / routera ---
    def request_stop(self) -> None:
        self._stop_event.set()

    def set_velocity(self, vx: float, vy: float, rot: float) -> None:
        self._command.set(vx, vy, rot)

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def error(self) -> Optional[str]:
        with self._lock:
            return self._error

    @property
    def camera_preview(self) -> Optional[CameraPreview]:
        with self._lock:
            return self._camera_preview

    def get_velocity(self) -> dict:
        """Komenda, którą robot faktycznie dostaje teraz (po deadmanie i skalowaniu) [m/s, rad/s]."""
        return self._command.velocity()

    # --- dla podklas ---
    def _set_status(self, status: str, error: Optional[str] = None) -> None:
        with self._lock:
            self._status = status
            self._error = error

    def run(self) -> None:
        try:
            self._run_inner()
        except Exception as exc:  # noqa: BLE001 - każdy błąd sesji trafia do aplikacji
            LOGGER.exception("Sesja trybu manualnego zakończona błędem.")
            self._set_status(STATUS_ERROR, error=str(exc))

    def _run_inner(self) -> None:
        raise NotImplementedError


class ManualSession(ManualSessionBase):
    """Prawdziwy Spot."""

    def __init__(
        self,
        params: ManualParams,
        hostname: str,
        username: str,
        password: str,
        estop_name: str,
        estop_timeout_sec: float,
    ) -> None:
        super().__init__(params)
        self._hostname = hostname
        self._username = username
        self._password = password
        self._estop_name = estop_name
        self._estop_timeout_sec = estop_timeout_sec

    def _run_inner(self) -> None:
        params = self.params
        self._set_status(STATUS_CONNECTING)
        robot = connect_robot(self._hostname, self._username, self._password)
        command_client = robot.ensure_client(RobotCommandClient.default_service_name)
        lease_client = robot.ensure_client(LeaseClient.default_service_name)
        estop_keep_alive = register_estop(robot, name=self._estop_name, timeout_sec=self._estop_timeout_sec)

        preview: Optional[CameraPreview] = None
        try:
            with LeaseKeepAlive(lease_client, must_acquire=True, return_at_exit=True):
                power_on_and_stand(robot, command_client, timeout_stand=params.stand_timeout)

                if params.camera_preview_hz > 0:
                    try:
                        image_client = robot.ensure_client(ImageClient.default_service_name)
                        sources = tuple(s for s in CAMERA_SOURCES if s not in params.blind_cameras)
                        preview = CameraPreview(image_client, sources, rate_hz=params.camera_preview_hz)
                        with self._lock:
                            self._camera_preview = preview
                        preview.start()
                    except Exception:  # noqa: BLE001 - bez kamer da się dalej sterować
                        LOGGER.exception("Tryb manualny: podgląd kamer niedostępny.")

                self._set_status(STATUS_RUNNING)
                LOGGER.info("Tryb manualny: robot gotowy do sterowania.")

                period = 1.0 / params.rate_hz
                moving = False
                while not self._stop_event.is_set():
                    started = time.perf_counter()
                    vel = self.get_velocity()
                    if ManualCommand.is_moving(vel):
                        send_velocity_body(command_client, vel["vx"], vel["vy"], vel["rot"])
                        moving = True
                    elif moving:
                        stop_robot(command_client)  # jedna komenda stop po puszczeniu sterowania
                        moving = False
                    self._stop_event.wait(max(0.0, period - (time.perf_counter() - started)))

                stop_robot(command_client)
                self._set_status(STATUS_STOPPED)
        finally:
            if preview is not None:
                preview.stop()
                preview.join(timeout=5.0)
            try:
                estop_keep_alive.shutdown()
            except Exception:  # noqa: BLE001
                LOGGER.warning("Nie udało się czysto zamknąć E-Stop.", exc_info=True)
            if self.status in (STATUS_CONNECTING, STATUS_RUNNING):
                self._set_status(STATUS_STOPPED)
