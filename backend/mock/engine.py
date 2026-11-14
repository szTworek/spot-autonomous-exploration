"""Silnik eksploracji w trybie mock — odtwarza nagraną sesję z pliku JSON.

Nie ma tu żadnej symulacji ani logiki eksploracji: klatki są wczytywane z
data/exploration_session.json i publikowane w tempie nagrania. Przy goal_strategy=belief
do klatek doklejany jest przebieg szukania obiektu z data/search.json. Interfejs
publiczny jest identyczny jak w ExplorationEngine, więc manager i routery
traktują oba silniki tak samo, a frontend nie widzi różnicy.

Nagranie regenerujesz przez mock/generate_session.py.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Optional

from services.autonomous_exploration.engine import (
    STATUS_CONNECTING,
    STATUS_ERROR,
    STATUS_FINISHED,
    STATUS_IDLE,
    STATUS_RUNNING,
    STATUS_STOPPED,
)
from services.autonomous_exploration.params import ExplorationParams
from services.autonomous_exploration.snapshot import MapSnapshot
from services.manual_control.session import ManualCommand, ManualParams

LOGGER = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_FIXTURE = DATA_DIR / "exploration_session.json"
SEARCH_FIXTURE = DATA_DIR / "search.json"

# Udawane opóźnienie "łączenia się ze Spotem", żeby stan `connecting` był widoczny w UI.
_CONNECT_DELAY_S = 0.8


class MockExplorationEngine:
    """Odtwarzacz nagranej sesji. Duck-type zgodny z ExplorationEngine."""

    def __init__(
        self,
        params: ExplorationParams,
        fixture_path: Optional[Path] = None,
        loop: bool = False,
    ) -> None:
        self.params = params
        self._fixture_path = Path(fixture_path) if fixture_path else DEFAULT_FIXTURE
        self._loop = loop

        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._status = STATUS_IDLE
        self._iteration = 0
        self._error: Optional[str] = None
        self._latest: Optional[MapSnapshot] = None
        # Tryb manualny z szukaniem: komendy są przyjmowane, ale nagranie i tak jedzie samo.
        self.manual_command = ManualCommand(ManualParams()) if params.control == "manual" else None
        self._v_max = params.v_max

    # --- API stanu (thread-safe), identyczne jak w ExplorationEngine ---

    def request_stop(self) -> None:
        self._stop_event.set()

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def speed(self) -> float:
        with self._lock:
            return self._v_max

    def set_speed(self, v_max: float) -> None:
        """Nagranie jedzie swoim tempem — prędkość tylko zapamiętujemy (widać ją w /status)."""
        with self._lock:
            self._v_max = v_max

    @property
    def iteration(self) -> int:
        with self._lock:
            return self._iteration

    @property
    def error(self) -> Optional[str]:
        with self._lock:
            return self._error

    def get_latest_snapshot(self) -> Optional[MapSnapshot]:
        with self._lock:
            return self._latest

    # Mock nie ma wątku kamer — routery kamer odpowiadają wtedy jak real bez obrazu.
    @property
    def camera_worker(self) -> None:
        return None

    @property
    def camera_preview(self) -> None:
        return None

    def is_terminal(self) -> bool:
        return self.status in (STATUS_FINISHED, STATUS_STOPPED, STATUS_ERROR)

    def _set_status(self, status: str, error: Optional[str] = None) -> None:
        with self._lock:
            self._status = status
            if error is not None:
                self._error = error

    def _publish(self, snapshot: MapSnapshot) -> None:
        with self._lock:
            self._latest = snapshot
            self._iteration = snapshot.iteration

    # --- Odtwarzanie ---

    def _load_frames(self) -> tuple[list[dict], float]:
        if not self._fixture_path.exists():
            raise FileNotFoundError(
                f"Brak nagrania dla trybu mock: {self._fixture_path}. "
                "Wygeneruj je: python mock/generate_session.py"
            )
        payload = json.loads(self._fixture_path.read_text(encoding="utf-8"))
        frames = payload.get("frames") or []
        if not frames:
            raise ValueError(f"Nagranie {self._fixture_path} nie zawiera klatek.")
        period = float(payload.get("period") or self.params.period)
        return frames, period

    def _load_search_phases(self) -> list[dict]:
        """Fazy szukania obiektu — tylko w misji szukania, jak w ExplorationEngine."""
        if self.params.goal_strategy != "belief":
            return []
        return json.loads(SEARCH_FIXTURE.read_text(encoding="utf-8"))["phases"]

    @staticmethod
    def _phase_for(phases: list[dict], frame_no: int) -> Optional[dict]:
        current = None
        for phase in phases:
            if phase["from_frame"] <= frame_no:
                current = phase
        return current

    def run(self) -> None:
        try:
            self._run_inner()
        except Exception as exc:  # noqa: BLE001 - raportujemy każdy błąd sesji
            LOGGER.exception("Mock: sesja zakończona błędem.")
            self._set_status(STATUS_ERROR, error=str(exc))

    def _run_inner(self) -> None:
        self._set_status(STATUS_CONNECTING)
        frames, period = self._load_frames()
        phases = self._load_search_phases()
        LOGGER.info(
            "Mock: odtwarzam %d klatek z %s (period=%.2fs, loop=%s).",
            len(frames),
            self._fixture_path.name,
            period,
            self._loop,
        )

        if self._stop_event.wait(_CONNECT_DELAY_S):
            self._set_status(STATUS_STOPPED)
            return

        self._set_status(STATUS_RUNNING)
        iteration = 0

        while True:
            for frame_no, frame in enumerate(frames, start=1):
                if self._stop_event.is_set():
                    LOGGER.info("Mock: żądanie zatrzymania.")
                    self._set_status(STATUS_STOPPED)
                    return

                iteration += 1
                last = frame is frames[-1] and not self._loop
                phase = self._phase_for(phases, frame_no)
                self._publish(self._to_snapshot(frame, iteration, last, phase))

                if self._stop_event.wait(period):
                    self._set_status(STATUS_STOPPED)
                    return

            if not self._loop:
                break
            LOGGER.info("Mock: koniec nagrania — zaczynam od nowa (loop).")

        self._set_status(STATUS_FINISHED)

    def _to_snapshot(
        self, frame: dict, iteration: int, last: bool, phase: Optional[dict] = None
    ) -> MapSnapshot:
        """Klatka z JSON-a → MapSnapshot. Numer iteracji nadajemy sami (liczy się przy loop)."""
        origin = frame.get("origin_xy")
        status = STATUS_FINISHED if last else STATUS_RUNNING
        message = frame.get("message")
        if phase is not None and phase.get("message"):
            message = phase["message"]
        return MapSnapshot(
            iteration=iteration,
            status=status,
            resolution=float(frame["resolution"]),
            half_extent=float(frame["half_extent"]),
            origin_xy=(float(origin[0]), float(origin[1])) if origin else None,
            extent=frame.get("extent"),
            robot=frame.get("robot"),
            trajectory=frame.get("trajectory") or [],
            path=frame.get("path") or [],
            goal=frame.get("goal"),
            path_inflation_cells=int(frame.get("path_inflation_cells") or 0),
            grid=frame.get("grid"),
            message=message,
            search=phase["search"] if phase is not None else None,
        )
