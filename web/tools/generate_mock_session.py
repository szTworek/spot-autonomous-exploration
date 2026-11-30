"""Generator nagrania misji dla trybu mock aplikacji web/.

Uruchamia PRAWDZIWY silnik eksploracji (backend/services/autonomous_exploration/engine.py,
goal_strategy="belief") na symulowanym Spocie. Kod silnika, planera, frontierów, mapy przeszukania
i trybów EXPLORE/VERIFY/FOUND (services/autonomous_exploration) wykonuje się bez zmian — podmienione są tylko
rzeczy, które w prod dostarcza robot:

- połączenie, lease, E-Stop, wstawanie, komendy prędkości  -> atrapy (ruch całkowany w symulacji),
- RobotState / Local Grid                                   -> prawdziwe protobufy bosdyn zbudowane
  z symulowanego świata (obstacle_distance 128 x 128 x 3 cm wokół robota, komórki poza linią
  widzenia oznaczone jako unknown), więc obstacle_grid_points_vision i update_map_from_observation
  liczą mapę dokładnie tak jak na robocie,
- wątek kamer + DINOv2                                       -> pięć kamer (FOV 88°, głębia 0,3-3,5 m,
  ~35 % poprawnej głębi) i detektor-atrapa z notebooka
  (poc_ml/frontier_probability_tradeoff_poc.ipynb, commit 6b19d3b); wynik trafia do prawdziwej
  SearchBelief (services/camera_mapping/search_belief.py),
- czas (time.sleep / time.monotonic w silniku)               -> zegar symulacji, dzięki czemu
  kilkuminutowa misja liczy się w kilkadziesiąt sekund.

Świat to mieszkanie 10 x 7 m (korytarz, 4 pokoje, meble) z obiektem i podobnym wabikiem.
Wynik: web/public/mock/session.json, odtwarzany przez web/src/api/mock.ts w tempie nagrania.

Użycie (z katalogu Inzynierka-app):
    backend\\venv\\Scripts\\python.exe web\\tools\\generate_mock_session.py [--seed N]
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import logging
import math
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from scipy import ndimage

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
sys.path.insert(0, str(BACKEND))

from bosdyn.api import geometry_pb2, local_grid_pb2, robot_state_pb2  # noqa: E402

import services.autonomous_exploration.engine as eng  # noqa: E402
from services.autonomous_exploration.cell_constants import grid_size  # noqa: E402
from services.autonomous_exploration.obstacle_distance_map import GRID_TYPE, LG_STATUS_OK  # noqa: E402
from services.autonomous_exploration.params import ExplorationParams  # noqa: E402
from services.camera_mapping.search_belief import SearchBelief  # noqa: E402

OUTPUT = REPO / "web" / "public" / "mock" / "session.json"
LOGGER = logging.getLogger("mock-gen")

# ----------------------------------------------------------------------------- świat
# Mieszkanie 10 x 7 m (połowa powierzchni planu 14 x 10 m z notebooka poc_ml, ten sam układ:
# korytarz przez środek, pokoje po obu stronach, drzwi 0,9 m, ściany 0,15 m, meble).
RES = 0.1
W_M, H_M = 10.0, 7.0
FINE = 0.03  # rozdzielczość Local Grid Spota
WALL = 0.15


def _plan() -> tuple[list, list, list]:
    t = WALL
    walls = [(0, 0, W_M, t), (0, H_M - t, W_M, H_M), (0, 0, t, H_M), (W_M - t, 0, W_M, H_M),
             (0, 2.8, W_M, 2.8 + t), (0, 4.2, W_M, 4.2 + t),  # korytarz
             (5.0, 4.2, 5.0 + t, H_M),  # dwa pokoje na górze
             (6.0, 0, 6.0 + t, 2.8)]  # dwa pokoje na dole
    doors = [(x, 4.2, x + 0.9, 4.2 + t) for x in (1.8, 7.0)] + [(x, 2.8, x + 0.9, 2.8 + t) for x in (2.6, 7.6)]
    furniture = [(0.8, 5.6, 2.0, 6.3), (8.3, 5.5, 9.4, 6.4), (3.9, 0.6, 5.1, 1.4), (8.9, 0.5, 9.6, 1.5)]
    return walls, doors, furniture


def occupancy(res: float) -> np.ndarray:
    """Prawdziwa zajętość świata w siatce res (wiersz = y), jak floor_plan() w notebooku."""
    h, w = int(round(H_M / res)), int(round(W_M / res))
    g = np.zeros((h, w), bool)
    walls, doors, furniture = _plan()

    def fill(r, value):
        x0, y0, x1, y1 = r
        g[int(round(y0 / res)):int(round(y1 / res)), int(round(x0 / res)):int(round(x1 / res))] = value

    for r in walls:
        fill(r, True)
    for r in doors:
        fill(r, False)
    for r in furniture:
        fill(r, True)
    return g


START_XY = (0.8, 3.5)  # korytarz, lewy koniec
START_YAW = 0.0
TARGET_XY = (5.35, 1.95)  # pokój w lewym dolnym rogu, za stołem
DISTRACTOR_XY = (6.75, 5.45)  # pokój w prawym górnym rogu


class World:
    def __init__(self) -> None:
        self.occ = occupancy(RES)
        self.h, self.w = self.occ.shape
        self.fine = occupancy(FINE)
        # odległość do najbliższej przeszkody [m] — wartości komórek obstacle_distance
        self.fine_dist = ndimage.distance_transform_edt(~self.fine) * FINE
        self.grad_y, self.grad_x = np.gradient(ndimage.gaussian_filter(self.fine_dist, 2.0))
        self.coarse_dist = ndimage.distance_transform_edt(~self.occ) * RES
        self.target = self._square(TARGET_XY)
        self.distractor = self._square(DISTRACTOR_XY)

    def _square(self, xy, half=1) -> np.ndarray:
        m = np.zeros((self.h, self.w), bool)
        r, c = int(xy[1] / RES), int(xy[0] / RES)
        m[r - half:r + half + 1, c - half:c + half + 1] = True
        return m.reshape(-1)

    def clearance(self, x: float, y: float) -> float:
        r, c = int(y / FINE), int(x / FINE)
        if not (0 <= r < self.fine.shape[0] and 0 <= c < self.fine.shape[1]):
            return 0.0
        return float(self.fine_dist[r, c])

    def gradient(self, x: float, y: float) -> tuple[float, float]:
        """Kierunek oddalania się od najbliższej przeszkody (znormalizowany)."""
        r = int(np.clip(y / FINE, 0, self.fine.shape[0] - 1))
        c = int(np.clip(x / FINE, 0, self.fine.shape[1] - 1))
        gx, gy = float(self.grad_x[r, c]), float(self.grad_y[r, c])
        n = math.hypot(gx, gy)
        return (gx / n, gy / n) if n > 1e-9 else (0.0, 0.0)


# ----------------------------------------------------------------------------- czujniki
HFOV = math.radians(88.0)
CAMERA_YAWS = {"frontleft": 34, "frontright": -34, "left": 90, "right": -90, "back": 180}
DEPTH_MIN, DEPTH_MAX, BLIND_RADIUS, DEPTH_VALID = 0.3, 3.5, 0.5, 0.35
CAM_OFFSETS = np.linspace(-HFOV / 2, HFOV / 2, 89)
TRUE_PD_MAX, TRUE_FALSE_ALARM, DISTRACTOR_FIRE = 0.85, 0.005, 0.30
LG_CELLS = 128  # obstacle_distance Spota: 128 x 128 komórek po 3 cm


def cast(blocking: np.ndarray, res: float, origin, angles, max_range: float, step: float):
    s = np.arange(1, int(max_range / step) + 1) * step
    x = origin[0] + np.cos(angles)[:, None] * s
    y = origin[1] + np.sin(angles)[:, None] * s
    col = np.floor(x / res).astype(np.int64)
    row = np.floor(y / res).astype(np.int64)
    inside = (row >= 0) & (row < blocking.shape[0]) & (col >= 0) & (col < blocking.shape[1])
    row_c, col_c = np.clip(row, 0, blocking.shape[0] - 1), np.clip(col, 0, blocking.shape[1] - 1)
    blk = blocking[row_c, col_c] & inside
    valid = inside & ((np.cumsum(blk, axis=-1) - blk) == 0) & np.cumprod(inside, axis=-1).astype(bool)
    return row_c, col_c, np.broadcast_to(s, row.shape), valid


def local_grid(world: World, x: float, y: float) -> tuple[local_grid_pb2.LocalGridResponse, tuple[float, float]]:
    """obstacle_distance wokół robota w ramce vision (= odom w symulacji)."""
    n = LG_CELLS
    corner = (math.floor((x - n * FINE / 2) / FINE) * FINE, math.floor((y - n * FINE / 2) / FINE) * FINE)
    angles = np.radians(np.arange(0.0, 360.0, 0.5))
    row, col, _, valid = cast(world.fine, FINE, (x, y), angles, n * FINE * 0.75, FINE / 2)
    seen = np.zeros(world.fine.shape, bool)
    seen[row[valid], col[valid]] = True

    gi = np.arange(n)
    wr = (np.round(corner[1] / FINE).astype(int) + gi)[:, None]
    wc = (np.round(corner[0] / FINE).astype(int) + gi)[None, :]
    inside = (wr >= 0) & (wr < world.fine.shape[0]) & (wc >= 0) & (wc < world.fine.shape[1])
    wr_c, wc_c = np.clip(wr, 0, world.fine.shape[0] - 1), np.clip(wc, 0, world.fine.shape[1] - 1)
    dist = np.where(inside, world.fine_dist[wr_c, wc_c], 0.0)
    known = inside & seen[wr_c, wc_c]
    # robot nie widzi pod sobą — jak na Spocie, ślad robota czyści silnik (stamp_robot_footprint_free)
    yy, xx = np.mgrid[0:n, 0:n]
    under = np.hypot(corner[0] + (xx + 0.5) * FINE - x, corner[1] + (yy + 0.5) * FINE - y) < 0.35
    known &= ~under

    lg = local_grid_pb2.LocalGrid(
        local_grid_type_name=GRID_TYPE,
        frame_name_local_grid_data="local_grid",
        extent=local_grid_pb2.LocalGridExtent(cell_size=FINE, num_cells_x=n, num_cells_y=n),
        cell_format=local_grid_pb2.LocalGrid.CELL_FORMAT_INT16,
        encoding=local_grid_pb2.LocalGrid.ENCODING_RAW,
        data=np.clip(dist / 0.001, -32000, 32000).astype(np.int16).tobytes(),
        cell_value_scale=0.001,
        cell_value_offset=0.0,
        unknown_cells=(~known).astype(np.uint8).tobytes(),
    )
    lg.transforms_snapshot.CopyFrom(frame_tree({
        "vision": ("", 0.0, 0.0, 0.0),
        "local_grid": ("vision", corner[0], corner[1], 0.0),
    }))
    return local_grid_pb2.LocalGridResponse(local_grid_type_name=GRID_TYPE, local_grid=lg, status=LG_STATUS_OK), corner


def frame_tree(frames: dict) -> geometry_pb2.FrameTreeSnapshot:
    snap = geometry_pb2.FrameTreeSnapshot()
    for name, (parent, x, y, yaw) in frames.items():
        edge = snap.child_to_parent_edge_map[name]
        edge.parent_frame_name = parent
        if parent:
            edge.parent_tform_child.position.x = x
            edge.parent_tform_child.position.y = y
            edge.parent_tform_child.rotation.w = math.cos(yaw / 2)
            edge.parent_tform_child.rotation.z = math.sin(yaw / 2)
    return snap


# ----------------------------------------------------------------------------- robot
class SimRobot:
    """Pozycja, prędkość i czas symulowanego Spota (wszystko w ramce odom)."""

    TAU = 0.25  # opóźnienie reakcji na komendę prędkości [s]
    BODY_RADIUS = 0.08

    def __init__(self, world: World, rng: np.random.Generator) -> None:
        self.world = world
        self.rng = rng
        self.x, self.y, self.yaw = START_XY[0], START_XY[1], START_YAW
        self.cmd = (0.0, 0.0, 0.0)
        self.cmd_until = 0.0
        self.v = [0.0, 0.0, 0.0]
        self.t = 0.0
        self.next_camera = 1.0
        self.camera = None  # SimCameraWorker po starcie silnika

    # -- time.* dla silnika
    def monotonic(self) -> float:
        return self.t

    def time(self) -> float:
        return 1_700_000_000.0 + self.t

    def sleep(self, dt: float) -> None:
        steps = max(1, int(round(dt / 0.05)))
        h = dt / steps
        for _ in range(steps):
            self._step(h)
            self.t += h
            if self.camera is not None and self.t >= self.next_camera:
                self.next_camera += 1.0
                self.camera.cycle(self)

    def _step(self, h: float) -> None:
        cmd = self.cmd if self.t < self.cmd_until else (0.0, 0.0, 0.0)
        a = h / self.TAU
        self.v = [v + (c - v) * min(1.0, a) for v, c in zip(self.v, cmd)]
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        dx = (c * self.v[0] - s * self.v[1]) * h
        dy = (s * self.v[0] + c * self.v[1]) * h
        if not self._try_move(dx, dy):
            # Omijanie przeszkód Spota: zamiast wbić się w przeszkodę, robot sunie wzdłuż niej.
            gx, gy = self.world.gradient(self.x, self.y)
            dot = dx * gx + dy * gy
            tx, ty = -gy, gx  # styczna do przeszkody, w stronę zgodną z ruchem
            along = dx * tx + dy * ty
            moved = dot < 0 and self._try_move(dx - dot * gx, dy - dot * gy)
            if not moved:
                step = math.hypot(dx, dy) * (1 if along >= 0 else -1)
                moved = self._try_move(step * tx, step * ty)
            if not moved:
                self.v[0] = self.v[1] = 0.0
        self.yaw = eng.wrap_pi(self.yaw + self.v[2] * h)

    def _try_move(self, dx: float, dy: float) -> bool:
        nx, ny = self.x + dx, self.y + dy
        new_clear = self.world.clearance(nx, ny)
        if new_clear >= self.BODY_RADIUS or new_clear > self.world.clearance(self.x, self.y):
            self.x, self.y = nx, ny
            return True
        return False

    def command(self, vx: float, vy: float, vrot: float) -> None:
        self.cmd = (vx, vy, vrot)
        self.cmd_until = self.t + 0.6  # VELOCITY_CMD_HORIZON_S

    def state(self) -> robot_state_pb2.RobotState:
        rs = robot_state_pb2.RobotState()
        rs.kinematic_state.transforms_snapshot.CopyFrom(frame_tree({
            "odom": ("", 0.0, 0.0, 0.0),
            "vision": ("odom", 0.0, 0.0, 0.0),
            "body": ("odom", self.x, self.y, self.yaw),
            "gpe": ("odom", 0.0, 0.0, 0.0),
        }))
        return rs


class SimCameraWorker:
    """Zastępuje CameraMappingWorker: pięć kamer + detektor-atrapa -> prawdziwa SearchBelief."""

    name = "sim-camera"

    def __init__(self, world: World, origin_xy: np.ndarray, half_extent: float, detector_model, rng) -> None:
        self.world = world
        self.rng = rng
        self.size = grid_size(half_extent, RES)
        self.offset = (
            int(round((0.0 - (origin_xy[0] - half_extent)) / RES)),
            int(round((0.0 - (origin_xy[1] - half_extent)) / RES)),
        )
        self.belief = SearchBelief(self.size, detector_model)

    def cycle(self, robot: SimRobot) -> None:
        w = self.world
        angles = np.concatenate([robot.yaw + math.radians(a) + CAM_OFFSETS for a in CAMERA_YAWS.values()])
        theta = np.tile(np.abs(CAM_OFFSETS), len(CAMERA_YAWS))
        row, col, s, valid = cast(w.occ, RES, (robot.x, robot.y), angles, DEPTH_MAX, RES / 2)
        valid &= s >= max(DEPTH_MIN, BLIND_RADIUS)
        flat = (row * w.w + col)[valid]
        best = np.full(w.h * w.w, np.inf)
        np.minimum.at(best, flat, np.broadcast_to(theta[:, None], row.shape)[valid])
        cells = np.flatnonzero(np.isfinite(best))
        cells = cells[self.rng.random(cells.size) < DEPTH_VALID]
        if cells.size == 0:
            return
        rr, cc = cells // w.w, cells % w.w
        r = np.hypot((cc + 0.5) * RES - robot.x, (rr + 0.5) * RES - robot.y)
        th = best[cells]
        fire = np.full(cells.size, TRUE_FALSE_ALARM)
        is_t, is_d = w.target[cells], w.distractor[cells]
        rf = np.clip((3.3 - r) / (3.3 - 1.6), 0.08, 1.0)
        af = 0.55 + 0.45 * np.cos(th / (HFOV / 2) * np.pi / 2)
        fire[is_t] = TRUE_PD_MAX * rf[is_t] * af[is_t]
        fire[is_d] = DISTRACTOR_FIRE * af[is_d]
        fired = self.rng.random(cells.size) < fire
        p = np.where(fired, self.rng.uniform(0.65, 0.98, cells.size), self.rng.beta(1.2, 9.0, cells.size))
        self.belief.update(rr + self.offset[1], cc + self.offset[0], p, r, th / (HFOV / 2), (robot.x, robot.y))

    def get_state(self):
        log_odds, hits = self.belief.copy_state()
        return SimpleNamespace(search_log_odds=log_odds, search_hits=hits)

    def stop(self) -> None:
        pass

    def join(self, timeout=None) -> None:
        pass

    def is_alive(self) -> bool:
        return False


# ----------------------------------------------------------------------------- silnik na symulacji
class FakeClient:
    def __init__(self, robot: SimRobot) -> None:
        self.robot = robot

    def get_robot_state(self):
        return self.robot.state()

    def get_local_grids(self, types):
        return [local_grid(self.robot.world, self.robot.x, self.robot.y)[0]]


class FakeSdkRobot:
    def __init__(self, robot: SimRobot) -> None:
        self.client = FakeClient(robot)

    def ensure_client(self, _name):
        return self.client


def make_engine(sim: SimRobot, frames: list, rng):
    class SimEngine(eng.ExplorationEngine):
        def _start_camera_worker(self, robot, robot_state_client, origin_xy):
            worker = SimCameraWorker(sim.world, origin_xy, self.params.half_extent, self._detector_model(), rng)
            with self._lock:
                self._camera_worker = worker
            sim.camera = worker

        def _publish(self, snapshot):
            super()._publish(snapshot)
            frames.append((round(sim.t, 3), snapshot))

    params = ExplorationParams(goal_strategy="belief", camera_preview_hz=0.0)
    return SimEngine(params=params, hostname="sim", username="sim", password="sim")


@contextlib.contextmanager
def patched_engine(sim: SimRobot):
    patches = {
        "connect_robot": lambda *a, **k: FakeSdkRobot(sim),
        "register_estop": lambda *a, **k: SimpleNamespace(shutdown=lambda: None),
        "LeaseKeepAlive": lambda *a, **k: contextlib.nullcontext(),
        "power_on_and_stand": lambda *a, **k: None,
        "stop_robot": lambda *_a, **_k: sim.command(0.0, 0.0, 0.0),
        "send_velocity_body": lambda _c, vx, vy, vr: sim.command(vx, vy, vr) or 1,
        "velocity_feedback_status": lambda *a, **k: "SIM",
        "time": SimpleNamespace(sleep=sim.sleep, monotonic=sim.monotonic, time=sim.time),
    }
    saved = {name: getattr(eng, name) for name in patches}
    try:
        for name, value in patches.items():
            setattr(eng, name, value)
        yield
    finally:
        for name, value in saved.items():
            setattr(eng, name, value)


# ----------------------------------------------------------------------------- zapis
def b64_zlib(raw: bytes) -> str:
    return base64.b64encode(zlib.compress(raw, 9)).decode("ascii")


def serialize(frames: list, final_status: str, error) -> dict:
    """Klatki jak w /exploration/stream, ale siatka jako różnice (pełna siatka 400 x 400 w każdej klatce
    dawałaby dziesiątki MB). Odtwarzacz (web/src/api/mock.ts) składa z nich identyczne snapshoty."""
    first = frames[0][1]
    out_frames = []
    prev = None
    traj_len = 0
    for t, snap in frames:
        cells = snap.cells.reshape(-1)
        if prev is None:
            changed = np.flatnonzero(cells != 0)
        else:
            changed = np.flatnonzero(cells != prev)
        prev = cells.copy()
        idx = changed.astype(np.uint32)
        diff = b64_zlib(idx.tobytes() + cells[changed].astype(np.uint8).tobytes()) if changed.size else None
        traj = snap.trajectory
        tail = [[round(p[0], 4), round(p[1], 4)] for p in traj[traj_len:]]
        traj_len = len(traj)
        robot = snap.robot
        out_frames.append({
            "t": t,
            "iteration": snap.iteration,
            "status": snap.status,
            "robot": {"x": round(robot["x"], 4), "y": round(robot["y"], 4), "yaw": round(robot["yaw"], 4)},
            "trajectory_tail": tail,
            "path": [[round(x, 3), round(y, 3)] for x, y in snap.path],
            "goal": [round(v, 3) for v in snap.goal] if snap.goal else None,
            "path_inflation_cells": snap.path_inflation_cells,
            "message": snap.message,
            "search": snap.search,
            "grid_diff": diff,
            "grid_diff_count": int(changed.size),
        })
    rows, cols = first.cells.shape
    return {
        "version": 1,
        "description": "Misja 'znajdz obiekt' z prawdziwego ExplorationEngine na symulowanym Spocie "
                       "(web/tools/generate_mock_session.py).",
        "resolution": first.resolution,
        "half_extent": first.half_extent,
        "origin_xy": list(first.origin_xy),
        "extent": first.extent,
        "rows": rows,
        "cols": cols,
        "final_status": final_status,
        "error": error,
        "frames": out_frames,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--max-sim-s", type=float, default=900.0)
    parser.add_argument("--out", type=Path, default=OUTPUT)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("services").setLevel(logging.INFO)

    rng = np.random.default_rng(args.seed)
    world = World()
    sim = SimRobot(world, rng)
    frames: list = []
    engine = make_engine(sim, frames, rng)
    engine.params = engine.params.model_copy(update={"max_iter": int(args.max_sim_s / engine.params.period)})

    with patched_engine(sim):
        engine.run()

    status, error = engine.status, engine.error
    last = frames[-1][1]
    LOGGER.info("status=%s error=%s klatek=%d czas=%.0fs search=%s", status, error, len(frames), frames[-1][0], last.search)
    if last.search and last.search.get("target"):
        tx, ty = last.search["target"]
        LOGGER.info("cel: (%.2f, %.2f), prawdziwy obiekt: %s, odległość od startu %.2f m",
                    tx, ty, TARGET_XY, math.hypot(tx - START_XY[0], ty - START_XY[1]))
    data = serialize(frames, status, error)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    LOGGER.info("zapisano %s (%.1f MB)", args.out, args.out.stat().st_size / 1e6)


if __name__ == "__main__":
    main()
