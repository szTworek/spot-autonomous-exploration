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
from pathlib import Path
from typing import Optional

import numpy as np

import bosdyn.client
import bosdyn.client.util
from bosdyn.api import local_grid_pb2
from bosdyn.client.frame_helpers import (
    BODY_FRAME_NAME,
    ODOM_FRAME_NAME,
    VISION_FRAME_NAME,
    get_a_tform_b,
)
from bosdyn.client.image import ImageClient
from bosdyn.client.lease import LeaseClient, LeaseKeepAlive
from bosdyn.client.local_grid import LocalGridClient
from bosdyn.client.ray_cast import RayCastClient
from bosdyn.client.robot_command import RobotCommandClient
from bosdyn.client.robot_state import RobotStateClient

from services.camera_mapping.preview import CameraPreview
from services.camera_mapping.projection import GridSpec
from services.camera_mapping.worker import CameraMappingConfig, CameraMappingWorker

from .cell_constants import (
    FREE,
    ij_in_bounds,
    ij_to_world_xy_center,
    make_empty_map,
    robot_xy_to_ij,
)
from .frontiers import frontier_goal_candidates_explore
from .grid_update import update_map_from_observation
from .odm_loader import load_obstacle_distance_map
from .params import ExplorationParams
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
)

LOGGER = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]

# Dry-run: po nieudanym planowaniu kolejna próba dopiero po tym czasie [s] — robot stoi, więc
# planowanie co iterację tylko zalewa log ostrzeżeniami i zabiera CPU wątkowi kamer.
DRY_RUN_REPLAN_INTERVAL_S = 3.0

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

    # --- API stanu (thread-safe) ---

    def request_stop(self) -> None:
        self._stop_event.set()

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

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

    @property
    def camera_worker(self) -> Optional[CameraMappingWorker]:
        with self._lock:
            return self._camera_worker

    @property
    def camera_preview(self) -> Optional[CameraPreview]:
        with self._lock:
            return self._camera_preview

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

        grid = GridSpec(float(origin_xy[0]), float(origin_xy[1]), params.half_extent, params.resolution)
        worker = CameraMappingWorker(
            image_client,
            ray_cast_client,
            robot_state_client,
            grid,
            self._latest_cells,
            CameraMappingConfig(
                sources=tuple(params.camera_sources),
                period=params.camera_period,
                min_depth=params.camera_min_depth,
                max_depth=params.camera_max_depth,
                object_model_path=str(object_model_path) if object_model_path else None,
            ),
        )
        preview = None
        if params.camera_preview_hz > 0:
            preview = CameraPreview(image_client, tuple(params.camera_sources), rate_hz=params.camera_preview_hz)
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

    def _run_inner(self) -> None:
        params = self.params
        self._set_status(STATUS_CONNECTING)

        odm = load_obstacle_distance_map()
        GRID_TYPE = odm.GRID_TYPE
        LG_STATUS_OK = odm.LG_STATUS_OK
        obstacle_grid_points_vision = odm.obstacle_grid_points_vision
        unknown_mask_flat = odm.unknown_mask_flat

        bosdyn.client.util.setup_logging(params.verbose)

        robot = connect_robot(self._hostname, self._username, self._password)

        local_grid_client = robot.ensure_client(LocalGridClient.default_service_name)
        robot_state_client = robot.ensure_client(RobotStateClient.default_service_name)
        command_client = robot.ensure_client(RobotCommandClient.default_service_name)
        lease_client = robot.ensure_client(LeaseClient.default_service_name)

        cell_map = make_empty_map(params.half_extent, params.resolution)
        size = cell_map.shape[0]
        origin_xy: Optional[np.ndarray] = None
        trajectory: list[np.ndarray] = []

        eff_clearance_m = max(float(params.robot_radius), 0.5 * float(params.resolution))
        radius_cells = max(0, int(math.ceil(eff_clearance_m / params.resolution)))
        path_inflation_cells = radius_cells

        current_path: Optional[list[tuple[int, int]]] = None
        path_goal_ij: Optional[tuple[int, int]] = None
        recent_goal_deque: deque = deque(maxlen=max(1, int(params.recent_goals_max)))
        dry_run_replan_at = 0.0  # time.monotonic(), przed którym dry-run nie planuje ponownie

        iteration = 0
        map_extent: Optional[list[float]] = None

        estop_keep_alive = register_estop(
            robot, name=self._estop_name, timeout_sec=self._estop_timeout_sec
        )

        try:
            with LeaseKeepAlive(lease_client, must_acquire=True, return_at_exit=True):
                if not params.dry_run:
                    power_on_and_stand(robot, command_client, timeout_stand=params.stand_timeout)
                else:
                    LOGGER.info("Tryb dry-run: bez power/stand, prędkości nie są wysyłane.")

                self._set_status(STATUS_RUNNING)

                while iteration < params.max_iter:
                    if self._stop_event.is_set():
                        LOGGER.info("Otrzymano żądanie zatrzymania — kończę eksplorację.")
                        if not params.dry_run:
                            stop_robot(command_client)
                        self._set_status(STATUS_STOPPED)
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

                    need_replan = current_path is None or path_goal_ij is None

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
                            LOGGER.info("Osiągnięto cel frontier (odległość %.2f m).", dist_goal)

                        k0 = _closest_path_index(current_path, ri, rj)
                        walkable_check = walkable.copy()
                        walkable_check[ri, rj] = True
                        if not _path_valid_from(current_path, k0, walkable_check):
                            need_replan = True
                            LOGGER.info("Ścieżka zablokowana — replan.")

                    if need_replan and params.dry_run and time.monotonic() < dry_run_replan_at:
                        self._publish_mapping_only(
                            iteration, cell_map, origin_xy, map_extent, body_xy, yaw, trajectory, path_inflation_cells
                        )
                        time.sleep(params.period)
                        continue

                    if need_replan:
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
                    vx, vy, v_rot = velocity_toward_goal(
                        body_xy,
                        yaw,
                        sub,
                        params.v_max,
                        params.k_rot,
                        params.v_rot_max,
                    )

                    if not params.dry_run:
                        send_velocity_body(command_client, vx, vy, v_rot)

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
        finally:
            self._stop_camera_worker()
            try:
                estop_keep_alive.shutdown()
            except Exception:  # noqa: BLE001
                LOGGER.warning("Nie udało się czysto zamknąć E-Stop.", exc_info=True)
            if self.status == STATUS_RUNNING:
                self._set_status(STATUS_STOPPED)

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
            cells=cell_map.copy(),
        )
