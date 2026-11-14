"""Silnik autonomicznej eksploracji: pętla Local Grid → mapa → frontiery → A* → prędkość.

Refaktor szymon_examples/autonomous_exploration/exploration_loop.py:
- bez matplotlib (mapa NIE jest rysowana w backendzie),
- kooperatywne zatrzymanie przez threading.Event,
- zamiast rysowania pętla publikuje MapSnapshot (dla WebSocket).
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np

import bosdyn.client
import bosdyn.client.util
from bosdyn.api import local_grid_pb2, robot_state_pb2
from bosdyn.client.estop import EndpointMismatchError, MotorsOnError
from bosdyn.client.frame_helpers import (
    BODY_FRAME_NAME,
    ODOM_FRAME_NAME,
    VISION_FRAME_NAME,
    get_a_tform_b,
)
from bosdyn.client.image import ImageClient
from bosdyn.client.lease import LeaseClient, LeaseKeepAlive
from bosdyn.client.math_helpers import Quat, SE3Pose
from bosdyn.client.local_grid import LocalGridClient
from bosdyn.client.ray_cast import RayCastClient
from bosdyn.client.robot_command import RobotCommandClient
from bosdyn.client.robot_state import RobotStateClient

from services.camera_mapping.capture import MissionCapture, capture_cameras
from services.manual_control.session import ManualCommand, ManualParams
from services.camera_mapping.preview import CameraPreview
from services.camera_mapping.projection import GridSpec
from services.camera_mapping.search_belief import DetectorModel
from services.camera_mapping.worker import CameraMappingConfig, CameraMappingWorker

from .degraded_mode import avoid_blind_sectors
from .cell_constants import (
    FREE,
    OCCUPIED,
    ij_in_bounds,
    ij_to_world_xy_center,
    make_empty_map,
    robot_xy_to_ij,
)
from .frontiers import frontier_goal_candidates_explore
from .grid_update import update_map_from_observation
from .odm_loader import load_obstacle_distance_map
from .params import ExplorationParams, rot_for_speed
from .map_render import render_map_png
from .run_log import append_run, experiment_csv_path, experiment_run_file
from .search_goals import GoalChoice, GoalSearchConfig, choose_goal, path_costs
from .search_mode import FOUND, VERIFY, ModeUpdate, SearchModeMachine
from .planner import (
    astar,
    inflate_obstacles,
    occupied_bool,
    stamp_robot_footprint_free,
    walkable_for_planning,
)
from .snapshot import MapSnapshot, encode_grid
from .spot_client import (
    connect_robot,
    power_on_and_stand,
    register_estop,
    send_velocity_body,
    stop_robot,
    velocity_feedback_status,
)

LOGGER = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]

# Dry-run: po nieudanym planowaniu kolejna próba dopiero po tym czasie [s] — robot stoi, więc
# planowanie co iterację tylko zalewa log ostrzeżeniami i zabiera CPU wątkowi kamer.
DRY_RUN_REPLAN_INTERVAL_S = 3.0

# Weryfikacja podejrzanego obiektu: przednie kamery muszą patrzeć na cel z tą dokładnością.
LOOK_YAW_TOLERANCE_RAD = math.radians(10.0)

# Powrót na start (eksperyment): najmniejsza prędkość obrotu w miejscu [rad/s].
HOME_MIN_ROT_SPEED = 0.15

# Start misji przy włączonych silnikach: ile dłużej niż timeout E-Stopu czekać, aż robot usiądzie [s].
MOTORS_OFF_EXTRA_WAIT_S = 25.0
ESTOP_REGISTER_ATTEMPTS = 3
_MOTORS_OFF = robot_state_pb2.PowerState.STATE_OFF

# Statusy sesji.
STATUS_IDLE = "idle"
STATUS_CONNECTING = "connecting"
STATUS_RUNNING = "running"
STATUS_FINISHED = "finished"
STATUS_STOPPED = "stopped"
STATUS_ERROR = "error"


def wrap_pi(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


def velocity_toward_goal(
    robot_xy: np.ndarray,
    yaw: float,
    goal_xy: tuple[float, float],
    v_max: float,
    k_rot: float,
    v_rot_max: float,
) -> tuple[float, float, float]:
    dx = goal_xy[0] - float(robot_xy[0])
    dy = goal_xy[1] - float(robot_xy[1])
    dist = math.hypot(dx, dy)
    if dist < 1e-4:
        return 0.0, 0.0, 0.0
    v_des = min(v_max, max(0.12, min(v_max, dist * 1.2)))
    v_odom_x = dx / dist * v_des
    v_odom_y = dy / dist * v_des
    c, s = math.cos(yaw), math.sin(yaw)
    vx = c * v_odom_x + s * v_odom_y
    vy = -s * v_odom_x + c * v_odom_y
    heading = math.atan2(dy, dx)
    v_rot = k_rot * wrap_pi(heading - yaw)
    if v_rot > v_rot_max:
        v_rot = v_rot_max
    elif v_rot < -v_rot_max:
        v_rot = -v_rot_max
    return vx, vy, v_rot


def _path_to_world(
    path_ij: list[tuple[int, int]],
    origin_xy: np.ndarray,
    half_extent: float,
    resolution: float,
) -> list[tuple[float, float]]:
    return [
        ij_to_world_xy_center(i, j, origin_xy, half_extent, resolution) for i, j in path_ij
    ]


def _pick_subgoal(
    path_world: list[tuple[float, float]],
    robot_xy: np.ndarray,
    min_dist: float,
) -> tuple[float, float]:
    rx, ry = float(robot_xy[0]), float(robot_xy[1])
    best_k = 0
    best_d = float("inf")
    for k, (x, y) in enumerate(path_world):
        d = math.hypot(x - rx, y - ry)
        if d < best_d:
            best_d = d
            best_k = k
    for k in range(best_k, len(path_world)):
        x, y = path_world[k]
        if math.hypot(x - rx, y - ry) >= min_dist:
            return x, y
    return path_world[-1]


def _closest_path_index(path_ij: list[tuple[int, int]], ri: int, rj: int) -> int:
    best = 0
    best_d = float("inf")
    for k, (i, j) in enumerate(path_ij):
        d = (i - ri) ** 2 + (j - rj) ** 2
        if d < best_d:
            best_d = d
            best = k
    return best


def _path_valid_from(path_ij: list[tuple[int, int]], k0: int, walkable: np.ndarray) -> bool:
    for k in range(k0, len(path_ij)):
        i, j = path_ij[k]
        if not walkable[i, j]:
            return False
    return True


def _chebyshev_ij(a: tuple[int, int], b: tuple[int, int]) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def _filter_goals_by_recent(
    goals: list[tuple[int, int]],
    recent: deque,
    block_radius: int,
) -> list[tuple[int, int]]:
    if block_radius <= 0 or not recent:
        return goals
    filtered = [g for g in goals if all(_chebyshev_ij(g, r) > block_radius for r in recent)]
    if filtered:
        return filtered
    recent.clear()
    return goals


def _home_walkable(cell_map: np.ndarray, inflation: int, through_unknown: bool) -> np.ndarray:
    """Przejezdność dla powrotu na start: wolne komórki (jak A* szukania) albo wszystko poza przeszkodami."""
    inflated = inflate_obstacles(occupied_bool(cell_map), inflation)
    if through_unknown:
        return (cell_map != OCCUPIED) & ~inflated
    return walkable_for_planning(cell_map, inflated)


def _inflation_fallback_sequence(r_max: int) -> list[int]:
    """Duża inflacja zatyka wąskie korytarze — próbuj od pełnego r w dół."""
    order = (r_max, r_max - 1, r_max - 2, max(0, r_max // 2), 0)
    seen: set[int] = set()
    out: list[int] = []
    for x in order:
        x = max(0, x)
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


class ExplorationEngine:
    """Pojedyncza sesja eksploracji uruchamiana w osobnym wątku.

    run() jest blokujące — manager wywołuje je w wątku. Stan publikowany jest
    przez get_latest_snapshot() (thread-safe).
    """

    def __init__(
        self,
        params: ExplorationParams,
        hostname: str,
        username: str,
        password: str,
        estop_name: str = "InzynierkaBackendEstop",
        estop_timeout_sec: float = 5.0,
    ) -> None:
        self.params = params
        self._hostname = hostname
        self._username = username
        self._password = password
        self._estop_name = estop_name
        self._estop_timeout_sec = estop_timeout_sec

        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._status = STATUS_IDLE
        self._iteration = 0
        self._error: Optional[str] = None
        self._latest: Optional[MapSnapshot] = None
        self._camera_worker: Optional[CameraMappingWorker] = None
        self._camera_preview: Optional[CameraPreview] = None
        self._search_info: Optional[dict] = None  # tryb przeszukiwania do snapshotu (goal_strategy="belief")
        self._capture: Optional[MissionCapture] = None  # zrzut kamer na koniec misji (ekran wyniku)
        # Dziennik przejazdu (run_log.py): czasy time.monotonic(), None = jeszcze nie nastąpiło.
        self._run_started_wall: Optional[datetime] = None
        self._run_started_at: Optional[float] = None
        self._run_ended_at: Optional[float] = None
        self._first_belief_at: Optional[float] = None
        self._found_at: Optional[float] = None
        self._found_info: Optional[dict] = None
        self._verify_targets = 0
        self._trajectory: list[np.ndarray] = []
        self._timed_out = False  # koniec przez search_time_limit
        self._search_points: Optional[int] = None  # len(trajectory) na końcu szukania (reszta to powrót)
        self._start_vision_pose: Optional[tuple[float, float, float]] = None  # (x, y, yaw) startu w ramce vision
        self._phase = "search"  # search = szukanie, homing = powrót na start (return_home)
        self._home_result: Optional[dict] = None
        self._run_result: Optional[dict] = None  # wiersz dziennika po zakończeniu (experiment.py)
        # Prędkość ze suwaka w aplikacji (set_speed) — pętla czyta ją przy każdej komendzie ruchu.
        self._v_max = params.v_max
        self._v_rot_max = params.v_rot_max
        # control="manual": komendy z aplikacji (zegar = time silnika, więc działa też w symulatorze).
        self._manual: Optional[ManualCommand] = (
            ManualCommand(ManualParams(), clock=lambda: time.monotonic()) if params.control == "manual" else None
        )

    # --- API stanu (thread-safe) ---

    def request_stop(self) -> None:
        self._stop_event.set()

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def speed(self) -> float:
        """Bieżąca max prędkość liniowa [m/s]."""
        with self._lock:
            return self._v_max

    def set_speed(self, v_max: float) -> None:
        """Zmiana max prędkości w trakcie misji; obrót skaluje się proporcjonalnie (rot_for_speed)."""
        with self._lock:
            self._v_max = v_max
            self._v_rot_max = rot_for_speed(v_max)
        LOGGER.info("Prędkość misji: %.2f m/s.", v_max)

    def _speed_limits(self) -> tuple[float, float]:
        with self._lock:
            return self._v_max, self._v_rot_max

    @property
    def iteration(self) -> int:
        with self._lock:
            return self._iteration

    @property
    def phase(self) -> str:
        """search = szukanie obiektu, homing = powrót na punkt startu (eksperyment)."""
        with self._lock:
            return self._phase

    @property
    def run_result(self) -> Optional[dict]:
        """Wiersz dziennika przejazdu (run_log.COLUMNS) — dostępny po zakończeniu run()."""
        with self._lock:
            return self._run_result

    @property
    def error(self) -> Optional[str]:
        with self._lock:
            return self._error

    def get_latest_snapshot(self) -> Optional[MapSnapshot]:
        with self._lock:
            return self._latest

    @property
    def camera_worker(self) -> Optional[CameraMappingWorker]:
        with self._lock:
            return self._camera_worker

    @property
    def camera_preview(self) -> Optional[CameraPreview]:
        with self._lock:
            return self._camera_preview

    @property
    def manual_command(self) -> Optional[ManualCommand]:
        """Komenda ruchu z aplikacji (tylko control="manual")."""
        return self._manual

    def _send_manual(self, command_client, moving: bool) -> bool:
        """Wysyła bieżącą komendę z aplikacji; zwraca, czy robot jedzie (po puszczeniu jedna komenda stop)."""
        velocity = self._manual.velocity()
        if ManualCommand.is_moving(velocity):
            send_velocity_body(command_client, velocity["vx"], velocity["vy"], velocity["rot"])
            return True
        if moving:
            stop_robot(command_client)
        return False

    def _manual_sender(self, command_client, stop: threading.Event) -> None:
        """Osobny wątek komend ruchu (~10 Hz), żeby joystick nie czekał na pętlę mapowania (~4 Hz)."""
        period = 1.0 / self.params.manual_sender_hz
        moving = False
        while not stop.is_set():
            try:
                moving = self._send_manual(command_client, moving)
            except Exception:  # noqa: BLE001 - pojedynczy błąd sieci nie kończy sterowania
                LOGGER.warning("Tryb manualny: nie udało się wysłać komendy ruchu.", exc_info=True)
            stop.wait(period)
        try:
            stop_robot(command_client)
        except Exception:  # noqa: BLE001
            LOGGER.warning("Tryb manualny: nie udało się zatrzymać robota.", exc_info=True)

    @staticmethod
    def _manual_message(search_mode: Optional[SearchModeMachine]) -> Optional[str]:
        if search_mode is None:
            return None
        if search_mode.mode == FOUND:
            return "Obiekt znaleziony — zaznaczony na mapie."
        if search_mode.mode == VERIFY:
            return "Podejrzany obiekt — podjedź i obejrzyj go z kilku stron."
        return None

    @property
    def capture(self) -> Optional[MissionCapture]:
        with self._lock:
            return self._capture

    def _take_capture(self, found: bool) -> None:
        """Zrzut wszystkich kamer (raz na misję): przy FOUND z zaznaczonym obiektem, inaczej na końcu."""
        if self.capture is not None:
            return
        target = None
        if found and self._search_info and self._search_info.get("target"):
            tx, ty = self._search_info["target"]
            target = (float(tx), float(ty))
        try:
            capture = capture_cameras(self.camera_preview, self.camera_worker, found, target)
        except Exception:  # noqa: BLE001 - zrzut nie może zepsuć zakończenia misji
            LOGGER.exception("Nie udało się zrobić zrzutu kamer.")
            return
        with self._lock:
            self._capture = capture

    def _latest_cells(self) -> Optional[np.ndarray]:
        snapshot = self.get_latest_snapshot()
        return snapshot.cells if snapshot is not None else None

    def _start_camera_worker(self, robot, robot_state_client: RobotStateClient, origin_xy: np.ndarray) -> None:
        """Wątek kamer startuje, gdy znany jest origin mapy — dostaje dokładnie tę samą geometrię siatki."""
        params = self.params
        try:
            image_client = robot.ensure_client(ImageClient.default_service_name)
        except Exception:  # noqa: BLE001 - brak kamer nie może zatrzymać eksploracji
            LOGGER.exception("Brak klienta obrazów — mapowanie kamer wyłączone.")
            return
        try:
            ray_cast_client = robot.ensure_client(RayCastClient.default_service_name)
        except Exception:  # noqa: BLE001
            LOGGER.warning("Brak usługi ray-cast — kliknięcia bez głębi nie będą rzutowane.")
            ray_cast_client = None

        object_model_path = None
        if params.object_probability:
            object_model_path = Path(params.object_model_path)
            if not object_model_path.is_absolute():
                object_model_path = BACKEND_DIR / object_model_path

        # Tryb awaryjny: uszkodzonych kamer nie odpytujemy (zepsuta psuje zbiorcze pobranie obrazów).
        sources = tuple(s for s in params.camera_sources if s not in params.blind_cameras)
        grid = GridSpec(float(origin_xy[0]), float(origin_xy[1]), params.half_extent, params.resolution)
        worker = CameraMappingWorker(
            image_client,
            ray_cast_client,
            robot_state_client,
            grid,
            self._latest_cells,
            CameraMappingConfig(
                sources=sources,
                period=params.camera_period,
                min_depth=params.camera_min_depth,
                max_depth=params.camera_max_depth,
                object_model_path=str(object_model_path) if object_model_path else None,
                detector_model=self._detector_model(),
            ),
        )
        preview = None
        if params.camera_preview_hz > 0:
            preview = CameraPreview(image_client, sources, rate_hz=params.camera_preview_hz)
        with self._lock:
            self._camera_worker = worker
            self._camera_preview = preview
        worker.start()
        if preview is not None:
            preview.start()

    def _stop_camera_worker(self) -> None:
        for thread in (self.camera_preview, self.camera_worker):
            if thread is None:
                continue
            thread.stop()
            thread.join(timeout=5.0)
            if thread.is_alive():
                LOGGER.warning("Wątek %s nie zakończył się w 5 s.", thread.name)

    def _detector_model(self) -> DetectorModel:
        params = self.params
        return DetectorModel(
            p_d_max=params.detector_p_d_max,
            r_good=params.detector_r_good,
            r_max=params.detector_r_max,
            p_fa=params.detector_p_fa,
            p0=params.belief_p0,
        )

    def _goal_config(self) -> GoalSearchConfig:
        params = self.params
        return GoalSearchConfig(
            beta=params.search_beta,
            v_max=params.v_max,
            t_look=params.search_t_look,
            p_d_max=params.detector_p_d_max,
            r_good=params.detector_r_good,
            r_max=params.detector_r_max,
            hysteresis=params.search_hysteresis,
        )

    def _search_weights(self, cell_map: np.ndarray) -> Optional[np.ndarray]:
        """w(c) = prior(c) exp(L(c)) z mapy przeszukania wątku kamer; None, dopóki jej nie ma."""
        worker = self.camera_worker
        state = worker.get_state() if worker is not None else None
        if state is None or state.search_log_odds is None:
            return None
        prior = np.where(cell_map == OCCUPIED, self._detector_model().occupied_prior, 1.0)
        return prior * np.exp(state.search_log_odds.astype(np.float64))

    def _choose_belief_goal(
        self,
        cell_map: np.ndarray,
        start_ij: tuple[int, int],
        radius_cells: int,
        current_goal: Optional[tuple[int, int]],
    ) -> tuple[GoalChoice, int, np.ndarray, np.ndarray]:
        """Punkt widokowy (search_goals.choose_goal) z tą samą sekwencją zmniejszania inflacji co A*."""
        weights = self._search_weights(cell_map)
        config = self._goal_config()
        choice = None
        for r_try in _inflation_fallback_sequence(radius_cells):
            inflated = inflate_obstacles(occupied_bool(cell_map), r_try)
            walkable = walkable_for_planning(cell_map, inflated)
            choice = choose_goal(
                cell_map, weights, walkable, start_ij, self.params.resolution, config, current_goal=current_goal
            )
            if choice.goal is not None:
                return choice, r_try, walkable, inflated
        return choice, radius_cells, walkable, inflated

    def _target_xy(self, target_ij: tuple[float, float], origin_xy: np.ndarray) -> tuple[float, float]:
        """Ułamkowy (wiersz, kolumna) środka klastra -> punkt w odom."""
        min_xy = origin_xy - self.params.half_extent
        res = self.params.resolution
        return float(min_xy[0] + target_ij[1] * res), float(min_xy[1] + target_ij[0] * res)

    def _update_search_mode(self, machine: SearchModeMachine, origin_xy: np.ndarray) -> Optional[ModeUpdate]:
        """Krok trybów EXPLORE/VERIFY/FOUND na najnowszej mapie przeszukania wątku kamer."""
        worker = self.camera_worker
        state = worker.get_state() if worker is not None else None
        if state is None or state.search_log_odds is None:
            return None
        if self._first_belief_at is None:
            self._first_belief_at = time.monotonic()
        p0 = self.params.belief_p0
        cell_probability = 1.0 / (1.0 + np.exp(-(math.log(p0 / (1.0 - p0)) + state.search_log_odds)))
        update = machine.update(time.monotonic(), cell_probability, state.search_hits)
        target = self._target_xy(update.target_ij, origin_xy) if update.target_ij is not None else None
        self._search_info = {
            "mode": update.mode,
            "target": [round(target[0], 3), round(target[1], 3)] if target is not None else None,
            "probability": round(update.probability, 3),
        }
        if update.changed and update.mode == VERIFY:
            self._verify_targets += 1
        if update.mode == FOUND and self._found_at is None:
            self._found_at = time.monotonic()
            self._found_info = dict(self._search_info)
        return update

    def _plan_verify(
        self, machine: SearchModeMachine, cell_map: np.ndarray, start_ij: tuple[int, int], radius_cells: int
    ) -> Optional[tuple[list[tuple[int, int]], tuple[int, int], int, np.ndarray, np.ndarray]]:
        """Ścieżka do punktu widokowego weryfikacji (ta sama sekwencja zmniejszania inflacji co A*)."""
        for r_try in _inflation_fallback_sequence(radius_cells):
            inflated = inflate_obstacles(occupied_bool(cell_map), r_try)
            walkable = walkable_for_planning(cell_map, inflated)
            walkable[start_ij] = True
            costs = path_costs(walkable, start_ij)
            goal = machine.verify_viewpoint(cell_map, costs)
            if goal is not None:
                return costs.path_to(goal), goal, r_try, walkable, inflated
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

    # --- Pętla eksploracji ---

    def run(self) -> None:
        try:
            self._run_inner()
        except Exception as exc:  # noqa: BLE001 - chcemy zaraportować każdy błąd sesji
            LOGGER.exception("Sesja eksploracji zakończona błędem.")
            self._set_status(STATUS_ERROR, error=str(exc))
        finally:
            self._log_run()

    def _log_run(self) -> None:
        """Wiersz do logs/exploration_runs.csv — tylko gdy robot faktycznie ruszył (status running)."""
        started = self._run_started_at
        if started is None:
            return
        ended = self._run_ended_at if self._run_ended_at is not None else time.monotonic()
        status = self.status
        if self._found_at is not None:
            outcome = "found"
        elif self._timed_out:
            outcome = "timeout"
        elif status == STATUS_FINISHED:
            outcome = "exhausted"
        else:
            outcome = status
        # Trasa samego szukania: punkty dopisane w trakcie powrotu na start (homing) są pominięte.
        search_points = self._trajectory[: self._search_points] if self._search_points is not None else self._trajectory
        traj = np.asarray(search_points, dtype=np.float64).reshape(-1, 2)
        path_length = float(np.linalg.norm(np.diff(traj, axis=0), axis=1).sum()) if len(traj) > 1 else 0.0
        found = self._found_info or {}
        target = found.get("target") or [None, None]
        params = self.params

        def since_start(t: Optional[float]) -> Optional[float]:
            return round(t - started, 2) if t is not None else None

        home = self._home_result or {}
        start_pose = self._start_vision_pose or (None, None, None)
        row = {
            "started_at": self._run_started_wall.isoformat(timespec="seconds") if self._run_started_wall else None,
            "experiment_id": params.experiment_id,
            "run_index": params.run_index,
            "outcome": outcome,
            "duration_s": since_start(ended),
            "t_found_s": since_start(self._found_at),
            "t_first_belief_s": since_start(self._first_belief_at),
            "search_beta": params.search_beta,
            "goal_strategy": params.goal_strategy,
            "control": params.control,
            "v_max": params.v_max,
            "search_time_limit_s": params.search_time_limit,
            "found_x": target[0],
            "found_y": target[1],
            "found_p": found.get("probability"),
            "path_length_m": round(path_length, 2),
            "verify_targets": self._verify_targets,
            "iterations": self.iteration,
            "returned_home": home.get("returned"),
            "return_s": home.get("return_s"),
            "home_error_m": home.get("error_m"),
            "home_yaw_error_deg": home.get("yaw_error_deg"),
            "start_x": None if start_pose[0] is None else round(start_pose[0], 4),
            "start_y": None if start_pose[1] is None else round(start_pose[1], 4),
            "start_yaw": None if start_pose[2] is None else round(start_pose[2], 5),
            "dry_run": params.dry_run,
            "error": self.error,
        }
        with self._lock:
            self._run_result = row
        append_run(row)
        if params.experiment_id:
            append_run(row, experiment_csv_path(params.experiment_id))

    def _run_inner(self) -> None:
        params = self.params
        self._set_status(STATUS_CONNECTING)

        odm = load_obstacle_distance_map()
        GRID_TYPE = odm.GRID_TYPE
        LG_STATUS_OK = odm.LG_STATUS_OK
        obstacle_grid_points_vision = odm.obstacle_grid_points_vision
        unknown_mask_flat = odm.unknown_mask_flat

        bosdyn.client.util.setup_logging(params.verbose)
        if params.blind_cameras:
            LOGGER.warning(
                "TRYB AWARYJNY — uszkodzone kamery: %s. Robot nie idzie w ich ślepy sektor.",
                ", ".join(params.blind_cameras),
            )

        robot = connect_robot(self._hostname, self._username, self._password)

        local_grid_client = robot.ensure_client(LocalGridClient.default_service_name)
        robot_state_client = robot.ensure_client(RobotStateClient.default_service_name)
        command_client = robot.ensure_client(RobotCommandClient.default_service_name)
        lease_client = robot.ensure_client(LeaseClient.default_service_name)

        cell_map = make_empty_map(params.half_extent, params.resolution)
        size = cell_map.shape[0]
        origin_xy: Optional[np.ndarray] = None
        trajectory: list[np.ndarray] = []
        self._trajectory = trajectory  # ta sama lista — dziennik przejazdu liczy z niej długość trasy

        eff_clearance_m = max(float(params.robot_radius), 0.5 * float(params.resolution))
        radius_cells = max(0, int(math.ceil(eff_clearance_m / params.resolution)))
        path_inflation_cells = radius_cells

        current_path: Optional[list[tuple[int, int]]] = None
        path_goal_ij: Optional[tuple[int, int]] = None
        recent_goal_deque: deque = deque(maxlen=max(1, int(params.recent_goals_max)))
        dry_run_replan_at = 0.0  # time.monotonic(), przed którym dry-run nie planuje ponownie
        belief_mode = params.goal_strategy == "belief"
        last_plan_at = 0.0  # time.monotonic() ostatniego planu (okresowy replan w trybie belief)
        search_mode = SearchModeMachine(cell_map.shape, params.resolution) if belief_mode else None
        look_until: Optional[float] = None  # koniec postoju w punkcie widokowym weryfikacji
        self._search_info = None

        iteration = 0
        map_extent: Optional[list[float]] = None
        manual = self._manual is not None
        manual_stop = threading.Event()
        manual_thread: Optional[threading.Thread] = None
        manual_moving = False  # manual_sender_hz=0: komendy wysyła pętla

        estop_keep_alive = self._register_estop_when_motors_off(robot, robot_state_client)

        try:
            with LeaseKeepAlive(lease_client, must_acquire=True, return_at_exit=True):
                if not params.dry_run:
                    power_on_and_stand(robot, command_client, timeout_stand=params.stand_timeout)
                else:
                    LOGGER.info("Tryb dry-run: bez power/stand, prędkości nie są wysyłane.")

                self._set_status(STATUS_RUNNING)
                self._run_started_wall = datetime.now()
                self._run_started_at = time.monotonic()
                if manual and not params.dry_run and params.manual_sender_hz > 0:
                    manual_thread = threading.Thread(
                        target=self._manual_sender, args=(command_client, manual_stop), name="manual-sender", daemon=True
                    )
                    manual_thread.start()
                    LOGGER.info("Tryb manualny z szukaniem przedmiotu: robot jedzie według komend z aplikacji.")

                while iteration < params.max_iter:
                    if self._stop_event.is_set():
                        LOGGER.info("Otrzymano żądanie zatrzymania — kończę eksplorację.")
                        if not params.dry_run:
                            stop_robot(command_client)
                        self._set_status(STATUS_STOPPED)
                        break
                    if (
                        params.search_time_limit is not None
                        and not manual
                        and time.monotonic() - self._run_started_at >= params.search_time_limit
                    ):
                        LOGGER.info("Limit czasu szukania (%.0f s) — koniec bez znalezienia.", params.search_time_limit)
                        if not params.dry_run:
                            stop_robot(command_client)
                        self._timed_out = True
                        self._set_status(STATUS_FINISHED)
                        break
                    iteration += 1

                    robot_state = robot_state_client.get_robot_state()
                    odom_T_body = get_a_tform_b(
                        robot_state.kinematic_state.transforms_snapshot,
                        ODOM_FRAME_NAME,
                        BODY_FRAME_NAME,
                    )
                    if odom_T_body is None:
                        LOGGER.warning("Brak transformacji odom<-body — czekam.")
                        if not params.dry_run:
                            stop_robot(command_client)
                        time.sleep(params.period)
                        continue

                    body_xy = np.array([odom_T_body.x, odom_T_body.y], dtype=np.float64)
                    yaw = float(odom_T_body.rot.to_yaw())

                    if origin_xy is None:
                        origin_xy = body_xy.copy()
                        LOGGER.info("Origin mapy: odom x=%.3f y=%.3f", origin_xy[0], origin_xy[1])
                        vision_T_body = get_a_tform_b(
                            robot_state.kinematic_state.transforms_snapshot, VISION_FRAME_NAME, BODY_FRAME_NAME
                        )
                        if vision_T_body is not None:
                            self._start_vision_pose = (
                                float(vision_T_body.x),
                                float(vision_T_body.y),
                                float(vision_T_body.rot.to_yaw()),
                            )
                        map_extent = [
                            float(origin_xy[0] - params.half_extent),
                            float(origin_xy[0] + params.half_extent),
                            float(origin_xy[1] - params.half_extent),
                            float(origin_xy[1] + params.half_extent),
                        ]
                        if params.camera_mapping:
                            self._start_camera_worker(robot, robot_state_client, origin_xy)

                    trajectory.append(body_xy.copy())

                    ri, rj = robot_xy_to_ij(
                        body_xy, origin_xy, params.half_extent, params.resolution, size
                    )
                    if not ij_in_bounds(ri, rj, size):
                        LOGGER.error("Pozycja robota poza mapą (half_extent). Zatrzymuję.")
                        if not params.dry_run:
                            stop_robot(command_client)
                        self._set_status(STATUS_ERROR, error="Robot poza zakresem mapy.")
                        break
                    start_ij = (ri, rj)

                    responses = local_grid_client.get_local_grids([GRID_TYPE])
                    resp = next(
                        (r for r in responses if r.local_grid_type_name == GRID_TYPE), None
                    )

                    grid_ok = resp is not None and resp.status == LG_STATUS_OK
                    if not grid_ok:
                        if resp is None:
                            LOGGER.warning("Brak odpowiedzi Local Grid dla %s — stop.", GRID_TYPE)
                        else:
                            LOGGER.warning(
                                "Local Grid status: %s",
                                local_grid_pb2.LocalGridResponse.Status.Name(resp.status),
                            )
                        if not params.dry_run:
                            stop_robot(command_client)
                        time.sleep(params.period)
                        continue

                    try:
                        pts_v, vals = obstacle_grid_points_vision(resp, robot_state)
                    except Exception:
                        LOGGER.exception("Błąd przetwarzania siatki — stop.")
                        if not params.dry_run:
                            stop_robot(command_client)
                        self._set_status(STATUS_ERROR, error="Błąd przetwarzania Local Grid.")
                        break

                    odom_T_vision = get_a_tform_b(
                        robot_state.kinematic_state.transforms_snapshot,
                        ODOM_FRAME_NAME,
                        VISION_FRAME_NAME,
                    )
                    if odom_T_vision is None:
                        LOGGER.warning("Brak transformacji odom<-vision — stop.")
                        if not params.dry_run:
                            stop_robot(command_client)
                        time.sleep(params.period)
                        continue

                    pts_odom = odom_T_vision.transform_cloud(pts_v)
                    raw_occ = vals < params.occupied_max_dist
                    unk = unknown_mask_flat(resp, vals.size)
                    occupied_cmd = raw_occ.copy()
                    if unk is not None:
                        occupied_cmd &= ~unk.astype(bool)

                    unk_mask = unk.astype(bool) if unk is not None else None
                    update_map_from_observation(
                        cell_map,
                        pts_odom[:, :2],
                        occupied_cmd,
                        unk_mask,
                        origin_xy,
                        params.half_extent,
                        params.resolution,
                    )

                    stamp_side = max(1, min(radius_cells + 1, 3))
                    stamp_robot_footprint_free(cell_map, ri, rj, stamp_side)

                    inflated = inflate_obstacles(occupied_bool(cell_map), path_inflation_cells)
                    walkable = walkable_for_planning(cell_map, inflated)

                    mode_update = self._update_search_mode(search_mode, origin_xy) if belief_mode else None

                    if manual:
                        # Sterowanie z aplikacji: bez planowania; obiekt tylko zaznaczamy (misja trwa dalej).
                        if mode_update is not None and mode_update.changed:
                            LOGGER.info("Tryb manualny: %s (P=%.2f).", mode_update.mode, mode_update.probability)
                            if mode_update.mode == FOUND:
                                self._take_capture(found=True)
                        if manual_thread is None and not params.dry_run:
                            manual_moving = self._send_manual(command_client, manual_moving)
                        self._publish(
                            self._build_snapshot(
                                iteration, STATUS_RUNNING, cell_map, origin_xy, map_extent, body_xy, yaw,
                                trajectory, None, None, path_inflation_cells,
                                message=self._manual_message(search_mode),
                            )
                        )
                        time.sleep(params.period)
                        continue

                    if mode_update is not None and mode_update.mode == FOUND:
                        tx, ty = self._search_info["target"]
                        message = f"Obiekt znaleziony: x={tx:.2f} y={ty:.2f} (P={mode_update.probability:.2f})."
                        LOGGER.info(message)
                        if not params.dry_run:
                            stop_robot(command_client)
                        self._take_capture(found=True)  # zanim aplikacja dostanie FOUND i zapyta o zdjęcie
                        self._publish(
                            self._build_snapshot(
                                iteration, STATUS_FINISHED, cell_map, origin_xy, map_extent, body_xy, yaw,
                                trajectory, None, None, path_inflation_cells, message=message,
                            )
                        )
                        self._set_status(STATUS_FINISHED)
                        break

                    need_replan = current_path is None or path_goal_ij is None
                    arrived = False

                    if current_path and path_goal_ij is not None:
                        gx, gy = ij_to_world_xy_center(
                            path_goal_ij[0],
                            path_goal_ij[1],
                            origin_xy,
                            params.half_extent,
                            params.resolution,
                        )
                        dist_goal = math.hypot(gx - body_xy[0], gy - body_xy[1])
                        if dist_goal < params.arrival_threshold:
                            need_replan = True
                            arrived = True
                            if look_until is None:
                                LOGGER.info("Osiągnięto cel (odległość %.2f m).", dist_goal)

                        k0 = _closest_path_index(current_path, ri, rj)
                        walkable_check = walkable.copy()
                        walkable_check[ri, rj] = True
                        if not _path_valid_from(current_path, k0, walkable_check):
                            need_replan = True
                            LOGGER.info("Ścieżka zablokowana — replan.")

                    periodic_replan = (
                        belief_mode
                        and search_mode.mode != VERIFY
                        and not need_replan
                        and time.monotonic() - last_plan_at >= params.search_replan_period
                    )
                    need_replan = need_replan or periodic_replan

                    if mode_update is not None and mode_update.changed:
                        need_replan, periodic_replan, look_until = True, False, None
                        LOGGER.info("Tryb przeszukiwania: %s (P=%.2f).", mode_update.mode, mode_update.probability)
                    elif belief_mode and search_mode.mode == VERIFY and arrived and search_mode.target_ij is not None:
                        # Punkt widokowy weryfikacji: przednie kamery na cel, potem postój dwell_s.
                        tx, ty = self._target_xy(search_mode.target_ij, origin_xy)
                        yaw_error = wrap_pi(math.atan2(ty - body_xy[1], tx - body_xy[0]) - yaw)
                        now = time.monotonic()
                        if abs(yaw_error) > LOOK_YAW_TOLERANCE_RAD and not params.dry_run:  # dry-run się nie obraca
                            look_until = None
                            v_rot_max = self._speed_limits()[1]
                            v_rot = max(-v_rot_max, min(v_rot_max, params.k_rot * yaw_error))
                            send_velocity_body(command_client, 0.0, 0.0, v_rot)
                        elif look_until is None:
                            look_until = now + search_mode.config.dwell_s
                            if not params.dry_run:
                                send_velocity_body(command_client, 0.0, 0.0, 0.0)
                        if look_until is None or now < look_until:
                            self._publish(
                                self._build_snapshot(
                                    iteration, STATUS_RUNNING, cell_map, origin_xy, map_extent, body_xy, yaw,
                                    trajectory, current_path, path_goal_ij, path_inflation_cells,
                                    message="Weryfikacja podejrzanego obiektu.",
                                )
                            )
                            time.sleep(params.period)
                            continue
                        search_mode.viewpoint_done(start_ij, now)
                        look_until = None

                    if need_replan and params.dry_run and time.monotonic() < dry_run_replan_at:
                        self._publish_mapping_only(
                            iteration, cell_map, origin_xy, map_extent, body_xy, yaw, trajectory, path_inflation_cells
                        )
                        time.sleep(params.period)
                        continue

                    if need_replan and belief_mode:
                        keep_goal = path_goal_ij if periodic_replan else None
                        current_path = None
                        path_goal_ij = None
                        last_plan_at = time.monotonic()
                        choice = verify_plan = None
                        if search_mode.mode == VERIFY:
                            verify_plan = self._plan_verify(search_mode, cell_map, start_ij, radius_cells)
                            if verify_plan is None:
                                LOGGER.info("Brak punktu widokowego do weryfikacji — odkładam podejrzany obiekt.")
                                search_mode.give_up(time.monotonic())
                        if verify_plan is not None:
                            current_path, path_goal_ij, path_inflation_cells, walkable, inflated = verify_plan
                            LOGGER.info(
                                "Weryfikacja: punkt widokowy %s (P=%.2f, %d. z kolei).",
                                path_goal_ij,
                                search_mode.probability,
                                len(search_mode.visited) + 1,
                            )
                        else:
                            choice, r_used, walkable_t, inflated_t = self._choose_belief_goal(
                                cell_map, start_ij, radius_cells, keep_goal
                            )
                        if choice is not None and choice.goal is None:
                            message = "Brak punktów widokowych z zyskiem — przeszukiwanie zakończone."
                            LOGGER.info(message)
                            if not params.dry_run:
                                stop_robot(command_client)
                            self._publish(
                                self._build_snapshot(
                                    iteration, STATUS_FINISHED, cell_map, origin_xy, map_extent, body_xy, yaw,
                                    trajectory, None, None, path_inflation_cells, message=message,
                                )
                            )
                            self._set_status(STATUS_FINISHED)
                            break
                        if choice is not None:
                            current_path = choice.path
                            path_goal_ij = choice.goal
                            path_inflation_cells = r_used
                            walkable = walkable_t
                            inflated = inflated_t
                        if choice is not None and not choice.kept_current:
                            LOGGER.info(
                                "Nowy punkt widokowy: %s → %s (%d kroków, %d kandydatów).",
                                start_ij,
                                choice.goal,
                                len(choice.path),
                                len(choice.candidates),
                            )
                    elif need_replan:
                        if path_goal_ij is not None:
                            recent_goal_deque.append(path_goal_ij)
                        current_path = None
                        path_goal_ij = None
                        raw_goals = frontier_goal_candidates_explore(
                            cell_map,
                            start_ij,
                            float(params.explore_w_unknown),
                            float(params.explore_w_size),
                            float(params.explore_w_dist),
                        )
                        block_r = int(params.recent_block_radius_cells)
                        goals = _filter_goals_by_recent(raw_goals, recent_goal_deque, block_r)
                        if not goals:
                            LOGGER.info("Brak frontierów — eksploracja zakończona.")
                            if not params.dry_run:
                                stop_robot(command_client)
                            self._publish(
                                self._build_snapshot(
                                    iteration,
                                    STATUS_FINISHED,
                                    cell_map,
                                    origin_xy,
                                    map_extent,
                                    body_xy,
                                    yaw,
                                    trajectory,
                                    None,
                                    None,
                                    path_inflation_cells,
                                    message="Brak frontierów — eksploracja zakończona.",
                                )
                            )
                            self._set_status(STATUS_FINISHED)
                            break
                        planned = False
                        for r_try in _inflation_fallback_sequence(radius_cells):
                            inflated_t = inflate_obstacles(occupied_bool(cell_map), r_try)
                            walkable_t = walkable_for_planning(cell_map, inflated_t)
                            for g in goals:
                                w_try = walkable_t.copy()
                                w_try[ri, rj] = True
                                gi, gj = g
                                if cell_map[gi, gj] == FREE:
                                    w_try[gi, gj] = True
                                p = astar(start_ij, g, w_try)
                                if p:
                                    current_path = p
                                    path_goal_ij = g
                                    path_inflation_cells = r_try
                                    walkable = walkable_t
                                    inflated = inflated_t
                                    planned = True
                                    LOGGER.info(
                                        "Nowa ścieżka: %s → %s (%d kroków).",
                                        start_ij,
                                        g,
                                        len(p),
                                    )
                                    break
                            if planned:
                                break
                        if not planned:
                            LOGGER.warning(
                                "Brak ścieżki A* do %d frontierów (start=%s).",
                                len(goals),
                                start_ij,
                            )
                            if params.dry_run:
                                # Dry-run nie rusza robota, więc brak ścieżki nie kończy mapowania
                                # (siatka i wątek kamer działają dalej); ponowna próba za chwilę.
                                dry_run_replan_at = time.monotonic() + DRY_RUN_REPLAN_INTERVAL_S
                                self._publish_mapping_only(
                                    iteration, cell_map, origin_xy, map_extent, body_xy, yaw, trajectory, path_inflation_cells
                                )
                                time.sleep(params.period)
                                continue
                            stop_robot(command_client)
                            self._set_status(
                                STATUS_ERROR, error="Brak osiągalnej ścieżki do frontierów."
                            )
                            break

                    assert current_path is not None
                    path_world = _path_to_world(
                        current_path, origin_xy, params.half_extent, params.resolution
                    )
                    sub = _pick_subgoal(path_world, body_xy, params.lookahead)
                    v_max, v_rot_max = self._speed_limits()
                    vx, vy, v_rot = velocity_toward_goal(
                        body_xy,
                        yaw,
                        sub,
                        v_max,
                        params.k_rot,
                        v_rot_max,
                    )
                    vx, vy, v_rot = avoid_blind_sectors(vx, vy, v_rot, params.blind_cameras)

                    cmd_id = None
                    if not params.dry_run:
                        cmd_id = send_velocity_body(command_client, vx, vy, v_rot)

                    # Diagnostyka (~1x/s): co wysyłamy i co robot robi z komendą.
                    if iteration % 4 == 0:
                        fb_status = "-"
                        if cmd_id is not None:
                            try:
                                fb_status = velocity_feedback_status(command_client, cmd_id)
                            except Exception as exc:  # noqa: BLE001
                                fb_status = f"feedback error: {exc!r}"
                        LOGGER.info(
                            "[iter %d] pos=(%.2f, %.2f) yaw=%.2f subgoal=(%.2f, %.2f) "
                            "cmd vx=%.2f vy=%.2f vrot=%.2f feedback=%s",
                            iteration, body_xy[0], body_xy[1], yaw, sub[0], sub[1],
                            vx, vy, v_rot, fb_status,
                        )

                    self._publish(
                        self._build_snapshot(
                            iteration,
                            STATUS_RUNNING,
                            cell_map,
                            origin_xy,
                            map_extent,
                            body_xy,
                            yaw,
                            trajectory,
                            current_path,
                            path_goal_ij,
                            path_inflation_cells,
                        )
                    )

                    time.sleep(params.period)
                else:
                    # Pętla wyczerpała max_iter bez break.
                    if not params.dry_run:
                        stop_robot(command_client)
                    if self.status == STATUS_RUNNING:
                        self._set_status(STATUS_FINISHED)

                # Koniec szukania — czas misji stąd, powrót na start nie jest wliczany.
                self._run_ended_at = time.monotonic()
                self._search_points = len(trajectory)
                if params.experiment_id and params.run_index and origin_xy is not None:
                    self._save_run_maps(origin_xy, size)
                if (
                    params.return_home
                    and not params.dry_run
                    and not manual
                    and origin_xy is not None
                    and self.status == STATUS_FINISHED
                    and not self._stop_event.is_set()
                ):
                    self._take_capture(found=False)  # zrzut z końca szukania, nie z punktu startu
                    self._return_home(
                        robot_state_client,
                        local_grid_client,
                        command_client,
                        odm,
                        cell_map,
                        origin_xy,
                        map_extent,
                        radius_cells,
                        trajectory,
                        iteration,
                    )
        finally:
            if self._run_ended_at is None:
                self._run_ended_at = time.monotonic()  # przed zrzutem kamer i zamykaniem wątków (to nie jest czas misji)
            manual_stop.set()
            if manual_thread is not None:
                manual_thread.join(timeout=2.0)
            self._take_capture(found=False)  # ostatnia chwila misji (gdy obiektu nie znaleziono)
            self._stop_camera_worker()
            try:
                estop_keep_alive.shutdown()
            except Exception:  # noqa: BLE001
                LOGGER.warning("Nie udało się czysto zamknąć E-Stop.", exc_info=True)
            if self.status == STATUS_RUNNING:
                self._set_status(STATUS_STOPPED)

    def _save_run_maps(self, origin_xy: np.ndarray, size: int) -> None:
        """Mapa i mapa prawdopodobieństwa z końca szukania (eksperyment) + surowe dane do npz.
        Znaleziony obiekt jest zaznaczony na obu mapach. Błąd zapisu tylko loguje."""
        params = self.params
        experiment_id, run_index = params.experiment_id, params.run_index
        try:
            snapshot = self.get_latest_snapshot()
            if snapshot is None or snapshot.cells is None or snapshot.origin_xy is None:
                LOGGER.warning("Mapy przejazdu %d: brak snapshotu — nic nie zapisuję.", run_index)
                return
            worker = self.camera_worker
            camera_state = worker.get_state() if worker is not None else None
            target = (self._found_info or {}).get("target")
            mark = None
            if target is not None:
                ti, tj = robot_xy_to_ij(np.asarray(target), origin_xy, params.half_extent, params.resolution, size)
                mark = (ti, tj) if ij_in_bounds(ti, tj, size) else None
            map_path = experiment_run_file(experiment_id, run_index, "map")
            map_path.parent.mkdir(parents=True, exist_ok=True)
            map_path.write_bytes(render_map_png(snapshot, camera_state, "occupancy", mark=mark))
            experiment_run_file(experiment_id, run_index, "belief").write_bytes(
                render_map_png(snapshot, camera_state, "belief", mark=mark)
            )
            arrays: dict[str, np.ndarray] = {
                "cells": snapshot.cells,
                "origin_xy": np.asarray(snapshot.origin_xy, dtype=np.float64),
                "resolution": np.float64(snapshot.resolution),
                "half_extent": np.float64(snapshot.half_extent),
                "search_beta": np.float64(params.search_beta),
                "trajectory": np.asarray(self._trajectory, dtype=np.float64).reshape(-1, 2),
            }
            if target is not None:
                arrays["found_xy"] = np.asarray(target, dtype=np.float64)
            if camera_state is not None:
                arrays["camera_observed"] = camera_state.observed
                for name in ("search_log_odds", "probability", "probability_observed"):
                    value = getattr(camera_state, name, None)
                    if value is not None:
                        arrays[name] = value
            np.savez_compressed(experiment_run_file(experiment_id, run_index, "data"), **arrays)
            LOGGER.info("Mapy przejazdu %d zapisane w %s.", run_index, map_path.parent)
        except Exception:  # noqa: BLE001 - zapis map nie może zatrzymać powrotu na start
            LOGGER.warning("Nie udało się zapisać map przejazdu %s.", run_index, exc_info=True)

    def _motor_state(self, robot_state_client: RobotStateClient) -> int:
        return robot_state_client.get_robot_state().power_state.motor_power_state

    def _wait_motors_off(self, robot_state_client: RobotStateClient) -> None:
        """Czeka, aż silniki są całkiem wyłączone (STATE_OFF) — dopiero wtedy wolno zmienić konfigurację E-Stopu.

        Po końcu misji E-Stop przestaje się meldować; po estop_timeout robot sam siada i wyłącza silniki
        (STATE_ON -> STATE_POWERING_OFF -> STATE_OFF). robot.is_powered_on() sprawdza tylko STATE_ON, więc
        w trakcie siadania zwraca False, choć robot nadal odrzuca zmianę konfiguracji (MotorsOnError).
        """
        if self._motor_state(robot_state_client) == _MOTORS_OFF:
            return
        timeout = self._estop_timeout_sec + MOTORS_OFF_EXTRA_WAIT_S
        LOGGER.info("Silniki jeszcze włączone po poprzedniej sesji — czekam, aż robot usiądzie (max %.0f s).", timeout)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._stop_event.is_set():
                raise RuntimeError("Zatrzymano przed startem misji.")
            time.sleep(0.5)
            if self._motor_state(robot_state_client) == _MOTORS_OFF:
                LOGGER.info("Silniki wyłączone — rejestruję E-Stop.")
                return
        raise RuntimeError(
            f"Silniki robota nadal włączone po {timeout:.0f} s — inny klient trzyma E-Stop lub zasilanie "
            "(tablet / inna aplikacja?). Wyłącz je i spróbuj ponownie."
        )

    def _register_estop_when_motors_off(self, robot, robot_state_client: RobotStateClient):
        """E-Stop rejestrowany tylko przy wyłączonych silnikach (force_simple_setup).

        Przy włączonych silnikach register_estop przechodzi na rejestrację w aktywnej konfiguracji, a ta
        kończy się EndpointMismatchError — a gdyby się udała, EstopEndpoint.register() od razu wysyła CUT
        (stojący robot traci zasilanie). Dlatego najpierw czekamy na STATE_OFF; gdyby silniki mimo to
        były jeszcze włączone (wyścig z siadaniem), czekamy jeszcze raz i próbujemy ponownie.
        """
        for attempt in range(1, ESTOP_REGISTER_ATTEMPTS + 1):
            self._wait_motors_off(robot_state_client)
            try:
                return register_estop(robot, name=self._estop_name, timeout_sec=self._estop_timeout_sec)
            except (MotorsOnError, EndpointMismatchError) as exc:
                if attempt == ESTOP_REGISTER_ATTEMPTS:
                    raise
                LOGGER.warning("Rejestracja E-Stopu: %s — czekam na wyłączenie silników i ponawiam.", type(exc).__name__)
                time.sleep(1.0)
        raise AssertionError("nieosiągalne")

    def _integrate_local_grid(
        self,
        local_grid_client,
        robot_state,
        odom_T_vision,
        odm,
        cell_map: np.ndarray,
        origin_xy: np.ndarray,
    ) -> bool:
        """Jedna obserwacja Local Grid -> cell_map (jak w pętli szukania); False = brak danych w tej iteracji."""
        params = self.params
        responses = local_grid_client.get_local_grids([odm.GRID_TYPE])
        resp = next((r for r in responses if r.local_grid_type_name == odm.GRID_TYPE), None)
        if resp is None or resp.status != odm.LG_STATUS_OK:
            return False
        pts_v, vals = odm.obstacle_grid_points_vision(resp, robot_state)
        pts_odom = odom_T_vision.transform_cloud(pts_v)
        occupied = vals < params.occupied_max_dist
        unk = odm.unknown_mask_flat(resp, vals.size)
        unk_mask = unk.astype(bool) if unk is not None else None
        if unk_mask is not None:
            occupied &= ~unk_mask
        update_map_from_observation(
            cell_map, pts_odom[:, :2], occupied, unk_mask, origin_xy, params.half_extent, params.resolution
        )
        return True

    def _return_home(
        self,
        robot_state_client: RobotStateClient,
        local_grid_client,
        command_client,
        odm,
        cell_map: np.ndarray,
        origin_xy: np.ndarray,
        map_extent: Optional[list[float]],
        radius_cells: int,
        trajectory: list[np.ndarray],
        iteration: int,
    ) -> None:
        """Powrót na punkt startu eksperymentu (params.home_vision_pose albo start tej misji) i obrót do
        orientacji startowej. A* po mapie zbudowanej w trakcie szukania (aktualizowanej dalej z Local Grid).

        Punkt startu jest trzymany w ramce vision i co iterację przeliczany do odom — vision dryfuje
        mniej, więc kolejne przejazdy startują z tego samego miejsca na podłodze. Sukces: status
        finished; brak ścieżki / przekroczony czas: status error (eksperyment się zatrzymuje).
        """
        params = self.params
        home = params.home_vision_pose or self._start_vision_pose
        if home is None:
            self._set_status(STATUS_ERROR, error="Powrót na start: brak pozycji startu w ramce vision.")
            self._home_result = {"returned": False}
            return
        vision_T_home = SE3Pose(home[0], home[1], 0.0, Quat.from_yaw(home[2]))
        size = cell_map.shape[0]
        yaw_tolerance = math.radians(params.home_yaw_tolerance_deg)
        direct_m = 0.6  # tak blisko startu jedziemy prosto na punkt (komórka A* ma 10 cm, start był wolny)
        replan_s = 3.0

        with self._lock:
            self._phase = "homing"
        self._set_status(STATUS_RUNNING)
        LOGGER.info("Powrót na start: vision x=%.2f y=%.2f yaw=%.1f°.", home[0], home[1], math.degrees(home[2]))
        t0 = time.monotonic()
        path: Optional[list[tuple[int, int]]] = None
        planned_at = 0.0
        path_inflation = radius_cells
        through_unknown = False  # bieżąca ścieżka idzie też przez nieznane komórki
        warned_unknown = False
        no_path_since: Optional[float] = None

        def fail(message: str) -> None:
            stop_robot(command_client)
            LOGGER.error("Powrót na start: %s", message)
            self._home_result = {"returned": False, "return_s": round(time.monotonic() - t0, 2)}
            self._set_status(STATUS_ERROR, error=f"Powrót na start: {message}")

        while True:
            if self._stop_event.is_set():
                stop_robot(command_client)
                self._home_result = {"returned": False, "return_s": round(time.monotonic() - t0, 2)}
                self._set_status(STATUS_STOPPED)
                return
            if time.monotonic() - t0 > params.return_home_timeout:
                fail(f"nie udało się wrócić w {params.return_home_timeout:.0f} s.")
                return
            iteration += 1

            robot_state = robot_state_client.get_robot_state()
            snapshot = robot_state.kinematic_state.transforms_snapshot
            odom_T_body = get_a_tform_b(snapshot, ODOM_FRAME_NAME, BODY_FRAME_NAME)
            odom_T_vision = get_a_tform_b(snapshot, ODOM_FRAME_NAME, VISION_FRAME_NAME)
            if odom_T_body is None or odom_T_vision is None:
                stop_robot(command_client)
                time.sleep(params.period)
                continue
            body_xy = np.array([odom_T_body.x, odom_T_body.y], dtype=np.float64)
            yaw = float(odom_T_body.rot.to_yaw())
            odom_T_home = odom_T_vision * vision_T_home
            home_xy = np.array([odom_T_home.x, odom_T_home.y], dtype=np.float64)
            home_yaw = float(odom_T_home.rot.to_yaw())
            trajectory.append(body_xy.copy())

            ri, rj = robot_xy_to_ij(body_xy, origin_xy, params.half_extent, params.resolution, size)
            hi, hj = robot_xy_to_ij(home_xy, origin_xy, params.half_extent, params.resolution, size)
            if not (ij_in_bounds(ri, rj, size) and ij_in_bounds(hi, hj, size)):
                fail("robot albo punkt startu poza mapą.")
                return
            try:
                self._integrate_local_grid(local_grid_client, robot_state, odom_T_vision, odm, cell_map, origin_xy)
            except Exception:  # noqa: BLE001 - jedna zła obserwacja nie przerywa powrotu
                LOGGER.warning("Powrót na start: błąd Local Grid — jadę po dotychczasowej mapie.", exc_info=True)
            stamp_robot_footprint_free(cell_map, ri, rj, max(1, min(radius_cells + 1, 3)))

            v_max, v_rot_max = self._speed_limits()
            dist = math.hypot(home_xy[0] - body_xy[0], home_xy[1] - body_xy[1])
            message = f"Powrót na start · {dist:.2f} m"
            if dist <= params.home_tolerance:
                yaw_error = wrap_pi(home_yaw - yaw)
                if abs(yaw_error) <= yaw_tolerance:
                    stop_robot(command_client)
                    self._home_result = {
                        "returned": True,
                        "return_s": round(time.monotonic() - t0, 2),
                        "error_m": round(dist, 3),
                        "yaw_error_deg": round(math.degrees(yaw_error), 1),
                    }
                    LOGGER.info(
                        "Powrót na start zakończony: %.2f m, %.1f° od startu (%.0f s).",
                        dist, math.degrees(yaw_error), self._home_result["return_s"],
                    )
                    self._publish(
                        self._build_snapshot(
                            iteration, STATUS_FINISHED, cell_map, origin_xy, map_extent, body_xy, yaw,
                            trajectory, None, None, path_inflation, message="Robot na punkcie startu.",
                        )
                    )
                    self._set_status(STATUS_FINISHED)
                    return
                vx, vy = 0.0, 0.0
                # Min. prędkość obrotu: przy kilku stopniach błędu k_rot * błąd jest tak małe, że robot stoi.
                v_rot = math.copysign(min(v_rot_max, max(HOME_MIN_ROT_SPEED, abs(params.k_rot * yaw_error))), yaw_error)
                message = "Powrót na start · obrót do orientacji startowej"
            else:
                if dist <= direct_m:
                    path = None
                    target = (float(home_xy[0]), float(home_xy[1]))
                else:
                    walkable = _home_walkable(cell_map, path_inflation, through_unknown)
                    walkable[ri, rj] = True
                    blocked = path is not None and not _path_valid_from(path, _closest_path_index(path, ri, rj), walkable)
                    if path is None or blocked or time.monotonic() - planned_at >= replan_s:
                        path = None
                        # Najpierw po wolnych komórkach; gdy się nie da — także przez nieznane (nigdy przez
                        # przeszkody). Spot ma własne omijanie przeszkód, więc nieznane nie jest groźne.
                        for unknown_ok in (False, True):
                            for r_try in _inflation_fallback_sequence(radius_cells):
                                w_try = _home_walkable(cell_map, r_try, unknown_ok)
                                w_try[ri, rj] = True
                                w_try[hi, hj] = True
                                path = astar((ri, rj), (hi, hj), w_try)
                                if path:
                                    path_inflation, through_unknown = r_try, unknown_ok
                                    break
                            if path:
                                break
                        planned_at = time.monotonic()
                        if path and through_unknown and not warned_unknown:
                            warned_unknown = True
                            LOGGER.info("Powrót na start: droga po wolnych komórkach zamknięta — jadę także przez nieznane.")
                        if not path:
                            # Zwykle chwilowe (człowiek w przejściu): stoimy i ponawiamy aż do return_home_timeout.
                            if no_path_since is None:
                                no_path_since = time.monotonic()
                                LOGGER.warning(
                                    "Powrót na start: brak ścieżki (%.2f m do startu, komórka startu=%d, robota=%d) — "
                                    "czekam, aż droga się zwolni.",
                                    dist, int(cell_map[hi, hj]), int(cell_map[ri, rj]),
                                )
                            stop_robot(command_client)
                            self._publish(
                                self._build_snapshot(
                                    iteration, STATUS_RUNNING, cell_map, origin_xy, map_extent, body_xy, yaw,
                                    trajectory, None, (hi, hj), path_inflation,
                                    message="Powrót na start · brak drogi, czekam aż się zwolni",
                                )
                            )
                            time.sleep(1.0)
                            continue
                        if no_path_since is not None:
                            LOGGER.info("Powrót na start: droga znowu wolna po %.0f s.", time.monotonic() - no_path_since)
                            no_path_since = None
                    path_world = _path_to_world(path, origin_xy, params.half_extent, params.resolution)
                    target = _pick_subgoal(path_world, body_xy, params.lookahead)
                vx, vy, v_rot = velocity_toward_goal(body_xy, yaw, target, v_max, params.k_rot, v_rot_max)
                vx, vy, v_rot = avoid_blind_sectors(vx, vy, v_rot, params.blind_cameras)
            send_velocity_body(command_client, vx, vy, v_rot)
            self._publish(
                self._build_snapshot(
                    iteration, STATUS_RUNNING, cell_map, origin_xy, map_extent, body_xy, yaw,
                    trajectory, path, (hi, hj), path_inflation, message=message,
                )
            )
            time.sleep(params.period)

    def _publish_mapping_only(
        self,
        iteration: int,
        cell_map: np.ndarray,
        origin_xy: np.ndarray,
        map_extent: Optional[list[float]],
        body_xy: np.ndarray,
        yaw: float,
        trajectory: list[np.ndarray],
        path_inflation_cells: int,
    ) -> None:
        """Snapshot bez ścieżki — dry-run bez osiągalnego frontieru dalej mapuje."""
        self._publish(
            self._build_snapshot(
                iteration,
                STATUS_RUNNING,
                cell_map,
                origin_xy,
                map_extent,
                body_xy,
                yaw,
                trajectory,
                None,
                None,
                path_inflation_cells,
                message="Dry-run: brak ścieżki do frontierów — mapowanie trwa.",
            )
        )

    def _build_snapshot(
        self,
        iteration: int,
        status: str,
        cell_map: np.ndarray,
        origin_xy: Optional[np.ndarray],
        map_extent: Optional[list[float]],
        body_xy: np.ndarray,
        yaw: float,
        trajectory: list[np.ndarray],
        path_ij: Optional[list[tuple[int, int]]],
        goal_ij: Optional[tuple[int, int]],
        path_inflation_cells: int,
        message: Optional[str] = None,
    ) -> MapSnapshot:
        params = self.params
        path_world: list[list[float]] = []
        if path_ij and origin_xy is not None:
            path_world = [
                [float(x), float(y)]
                for x, y in _path_to_world(
                    path_ij, origin_xy, params.half_extent, params.resolution
                )
            ]
        goal_world: Optional[list[float]] = None
        if goal_ij is not None and origin_xy is not None:
            gx, gy = ij_to_world_xy_center(
                goal_ij[0], goal_ij[1], origin_xy, params.half_extent, params.resolution
            )
            goal_world = [float(gx), float(gy)]

        traj = [[float(p[0]), float(p[1])] for p in trajectory]

        return MapSnapshot(
            iteration=iteration,
            status=status,
            resolution=params.resolution,
            half_extent=params.half_extent,
            origin_xy=(float(origin_xy[0]), float(origin_xy[1])) if origin_xy is not None else None,
            extent=map_extent,
            robot={"x": float(body_xy[0]), "y": float(body_xy[1]), "yaw": yaw},
            trajectory=traj,
            path=path_world,
            goal=goal_world,
            path_inflation_cells=int(path_inflation_cells),
            grid=encode_grid(cell_map),
            message=message,
            search=self._search_info,
            cells=cell_map.copy(),
        )
