"""Wątek mapowania kamer: co `period` pobiera kolor + głębię z kamer Spota i rzutuje na siatkę.

Działa obok pętli eksploracji (osobny wątek, bez lease): dostaje od silnika dokładnie tę samą
geometrię siatki (GridSpec) i funkcję zwracającą aktualną siatkę zajętości. Wyniki publikuje
jako niezmienny CameraMappingState podmieniany pod lockiem.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import numpy as np

from bosdyn.api import ray_cast_pb2
from bosdyn.client.frame_helpers import GROUND_PLANE_FRAME_NAME, ODOM_FRAME_NAME, get_a_tform_b

from services.autonomous_exploration.cell_constants import FREE, OCCUPIED, UNKNOWN

from .calibration_log import calibration_recorder
from .layers import OBSTACLE_MAX_HEIGHT_M, ColourLayer, MatchStats, ProbabilityLayer, match_metric
from .projection import GridSpec, ViewProjection, pixel_ray_odom, project_pixel, project_view
from .search_belief import DetectorModel, SearchBelief, pixel_angle_ratio
from .spot_capture import capture_responses, responses_to_views, start_capture
from .upright import check_against_pose, from_upright, to_upright

LOGGER = logging.getLogger(__name__)

CELL_NAMES = {UNKNOWN: "UNKNOWN", FREE: "FREE", OCCUPIED: "OCCUPIED"}

# Powyżej tej głębi [m] dokładność stereo wyraźnie spada (VLFM na Spocie obcinał do 2.5 m).
_ACCURATE_DEPTH_M = 2.5
_RAY_CAST_TYPES = [
    ray_cast_pb2.RayIntersection.TYPE_VOXEL_MAP,
    ray_cast_pb2.RayIntersection.TYPE_TERRAIN_MAP,
    ray_cast_pb2.RayIntersection.TYPE_GROUND_PLANE,
]


@dataclass(frozen=True)
class CameraMappingConfig:
    sources: tuple[str, ...]
    period: float = 1.0
    min_depth: float = 0.3
    max_depth: float = 3.5
    timeout: float = 10.0
    object_model_path: Optional[str] = None  # object_model.pkl z prob_map_poc; None = bez P(obiekt)
    detector_model: DetectorModel = DetectorModel()  # model czujnika dla mapy przeszukania (SearchBelief)


@dataclass(frozen=True)
class CameraMappingState:
    """Wynik jednego cyklu — niezmienny, bezpieczny do czytania z innych wątków."""

    cycle: int
    wall_time: float
    grid: GridSpec
    projections: dict[str, ViewProjection]
    colour: np.ndarray  # (size, size, 3) uint8
    observed: np.ndarray  # (size, size) bool
    cell_map: Optional[np.ndarray]  # siatka zajętości użyta w tym cyklu
    floor_z: Optional[float]  # wysokość podłogi w odom (z gpe)
    robot_xy: Optional[tuple[float, float]]
    match: Optional[MatchStats]
    probabilities: dict[str, np.ndarray] = field(default_factory=dict)  # kamera -> (H, W) P(obiekt)
    probability: Optional[np.ndarray] = None  # (size, size) P(obiekt) komórek
    probability_observed: Optional[np.ndarray] = None
    search_log_odds: Optional[np.ndarray] = None  # (size, size) L(c) mapy przeszukania (search_belief.py)
    search_hits: dict[int, set[tuple[int, int]]] = field(default_factory=dict)  # komórka -> pozycje trafień


class CameraMappingWorker(threading.Thread):
    def __init__(
        self,
        image_client: Any,
        ray_cast_client: Optional[Any],
        robot_state_client: Any,
        grid: GridSpec,
        get_cell_map: Callable[[], Optional[np.ndarray]],
        config: CameraMappingConfig,
        probability_model: Optional[Any] = None,
    ) -> None:
        """probability_model: obiekt z predict_pixels(rgb) -> (H, W) P(obiekt); jeśli None, a w
        config jest object_model_path, model ładuje się leniwie w wątku (torch jest opcjonalny)."""
        super().__init__(name="camera-mapping", daemon=True)
        self.grid = grid
        self.config = config
        self._image_client = image_client
        self._ray_cast_client = ray_cast_client
        self._robot_state_client = robot_state_client
        self._get_cell_map = get_cell_map

        self._stop_event = threading.Event()
        self._reload_requested = threading.Event()
        self._lock = threading.Lock()
        self._colour = ColourLayer(grid.size)
        self._probability_model = probability_model
        self._probability = ProbabilityLayer(grid.size)
        self._belief = SearchBelief(grid.size, config.detector_model)
        self._probability_status: dict[str, Any] = {
            "enabled": probability_model is not None,
            "model": config.object_model_path,
            "device": getattr(probability_model, "device", None),
            "error": None,
        }
        self._state: Optional[CameraMappingState] = None
        self._cycle = 0
        self._errors = 0
        self._last_error: Optional[str] = None
        self._stats: dict[str, Any] = {}
        self._rate_hz: Optional[float] = None
        self._last_cycle_start: Optional[float] = None
        # Średnie kroczące miary zgodności (ważone liczbą punktów).
        self._match_totals = {"obstacle_points": 0, "obstacle_hits": 0.0, "floor_points": 0, "floor_hits": 0.0}

    # --- Sterowanie / odczyt (thread-safe) ---

    def stop(self) -> None:
        self._stop_event.set()

    def reload_probability_model(self) -> None:
        """Prośba o podmianę modelu P(obiekt) (np. po przebudowie) — wykona ją wątek przed kolejnym
        cyklem; warstwa P siatki jest wtedy czyszczona, bo stare wartości pochodzą z innego modelu."""
        self._reload_requested.set()

    def get_state(self) -> Optional[CameraMappingState]:
        with self._lock:
            return self._state

    def latest_cell_map(self) -> Optional[np.ndarray]:
        """Najświeższa siatka zajętości z silnika (mapa rośnie między cyklami kamer)."""
        cell_map = self._get_cell_map()
        if cell_map is not None:
            return cell_map
        state = self.get_state()
        return state.cell_map if state is not None else None

    def get_status(self) -> dict:
        with self._lock:
            totals = dict(self._match_totals)
            status = {
                "running": self.is_alive() and not self._stop_event.is_set(),
                "sources": list(self.config.sources),
                "period_s": self.config.period,
                "cycle": self._cycle,
                "rate_hz": round(self._rate_hz, 2) if self._rate_hz is not None else None,
                "errors_total": self._errors,
                "last_error": self._last_error,
                "grid": {
                    "origin_xy": [self.grid.origin_x, self.grid.origin_y],
                    "half_extent": self.grid.half_extent,
                    "resolution": self.grid.resolution,
                    "size": self.grid.size,
                },
                "object_probability": dict(self._probability_status),
                **self._stats,
            }
        status["match_running"] = {
            "obstacle_points": totals["obstacle_points"],
            "obstacle_on_occupied": _ratio(totals["obstacle_hits"], totals["obstacle_points"]),
            "floor_points": totals["floor_points"],
            "floor_on_free": _ratio(totals["floor_hits"], totals["floor_points"]),
        }
        return status

    # --- Pętla ---

    def run(self) -> None:
        LOGGER.info(
            "Mapowanie kamer: start (%s, co %.1f s, głębia %.1f-%.1f m).",
            ", ".join(self.config.sources),
            self.config.period,
            self.config.min_depth,
            self.config.max_depth,
        )
        if self._probability_model is None and self.config.object_model_path:
            self._load_probability_model()
        pending = None  # pobieranie następnej paczki obrazów, rozpoczęte w trakcie bieżącego cyklu
        while not self._stop_event.is_set():
            if self._reload_requested.is_set():
                self._reload_requested.clear()
                self._load_probability_model()
                self._probability = ProbabilityLayer(self.grid.size)
                self._belief = SearchBelief(self.grid.size, self.config.detector_model)
            started = time.perf_counter()
            try:
                pending = self._run_cycle(started, pending)
            except Exception as exc:  # noqa: BLE001 - błąd cyklu nie zatrzymuje wątku
                LOGGER.exception("Błąd cyklu mapowania kamer.")
                pending = None
                with self._lock:
                    self._errors += 1
                    self._last_error = f"{type(exc).__name__}: {exc}"[:300]
            self._stop_event.wait(max(0.0, self.config.period - (time.perf_counter() - started)))
        LOGGER.info("Mapowanie kamer: stop po %d cyklach.", self._cycle)

    def _run_cycle(self, started: float, pending: Optional[Any] = None) -> Optional[Any]:
        """Jeden cykl; zwraca rozpoczęte pobieranie następnej paczki (albo None)."""
        responses, capture_errors = capture_responses(
            self._image_client, list(self.config.sources), self.config.timeout, pending
        )
        capture_s = time.perf_counter() - started
        next_capture = start_capture(self._image_client, list(self.config.sources), self.config.timeout)
        received_bytes = sum(len(r.shot.image.data) for r in responses)
        views, decode_errors = responses_to_views(responses)
        floor_z = self._floor_z()
        cell_map = self._get_cell_map()

        projections: dict[str, ViewProjection] = {}
        probabilities: dict[str, np.ndarray] = {}
        per_camera: dict[str, dict] = {}
        rows_parts, cols_parts, z_parts, rgb_parts, p_parts = [], [], [], [], []
        depth_parts, angle_parts = [], []  # jakość widoku pikseli dla modelu czujnika mapy przeszukania
        recording = calibration_recorder.is_active() and self._probability_model is not None
        calibration_views: list[dict] = []  # piksele per kamera dla nagrania kalibracji (calibration_log.py)
        inference_s = 0.0
        for view in views:
            projection = project_view(view, self.grid, self.config.min_depth, self.config.max_depth)
            projections[view.source] = projection
            keep = projection.inside.copy()
            if floor_z is not None:
                keep &= projection.points[:, 2] - floor_z < OBSTACLE_MAX_HEIGHT_M  # bez sufitu
            rows_parts.append(projection.rows[keep])
            cols_parts.append(projection.cols[keep])
            z_parts.append(projection.points[keep, 2])
            rgb_parts.append(view.rgb[projection.v[keep], projection.u[keep]])
            per_camera[view.source] = {
                "valid_depth_fraction": round(float((view.depth_m > 0).mean()), 3),
                "points_on_map": int(keep.sum()),
                "acquisition_time": view.acquisition_time,
            }
            if self._probability_model is not None:
                inference_started = time.perf_counter()
                # Model widzi obraz w pionie (jak zdjęcia referencyjne), mapa wraca do orientacji surowego
                # obrazu, bo w niej są projekcja i głębia (upright.py).
                check_against_pose(view.source, view.odom_T_cam)
                pixel_probability = from_upright(
                    self._probability_model.predict_pixels(to_upright(view.rgb, view.source)), view.source
                )
                inference_s += time.perf_counter() - inference_started
                probabilities[view.source] = pixel_probability
                p_parts.append(pixel_probability[projection.v[keep], projection.u[keep]])
                depth_parts.append(view.depth_m[projection.v[keep], projection.u[keep]])
                angle_parts.append(pixel_angle_ratio(projection.u[keep], view.cx, view.fx, view.shape[1]))
                if recording:
                    calibration_views.append(
                        {
                            "source": view.source,
                            "rows": rows_parts[-1],
                            "cols": cols_parts[-1],
                            "p": p_parts[-1],
                            "depth": depth_parts[-1],
                            "angle": angle_parts[-1],
                            "height": z_parts[-1] - floor_z if floor_z is not None else None,
                            "view": view,
                            "probability": pixel_probability,
                        }
                    )
                per_camera[view.source]["max_probability"] = round(float(pixel_probability.max()), 3)

        rows = np.concatenate(rows_parts) if rows_parts else np.zeros(0, dtype=np.int64)
        cols = np.concatenate(cols_parts) if cols_parts else np.zeros(0, dtype=np.int64)
        z = np.concatenate(z_parts) if z_parts else np.zeros(0)
        rgb = np.concatenate(rgb_parts) if rgb_parts else np.zeros((0, 3), dtype=np.uint8)

        robot_xy = None
        if views and views[0].odom_T_body is not None:
            robot_xy = (float(views[0].odom_T_body[0, 3]), float(views[0].odom_T_body[1, 3]))

        updated_cells = self._colour.update(rows, cols, z, rgb, stamp=time.time())
        probability = probability_observed = search_log_odds = None
        search_hits: dict[int, set[tuple[int, int]]] = {}
        if self._probability_model is not None:
            p = np.concatenate(p_parts) if p_parts else np.zeros(0)
            self._probability.update(rows, cols, p)
            probability, probability_observed = self._probability.image()
            self._belief.update(
                rows,
                cols,
                p,
                np.concatenate(depth_parts) if depth_parts else np.zeros(0),
                np.concatenate(angle_parts) if angle_parts else np.zeros(0),
                robot_xy,
            )
            search_log_odds, search_hits = self._belief.copy_state()
        if recording:
            calibration_recorder.record_cycle(
                calibration_views,
                self.grid,
                cell_map,
                views[0].odom_T_body if views else None,
                self.config.detector_model,
                floor_z,
            )
        match = None
        if cell_map is not None and floor_z is not None and rows.size:
            match = match_metric(rows, cols, z - floor_z, cell_map)
        colour, observed = self._colour.image()

        cycle_s = time.perf_counter() - started

        with self._lock:
            self._cycle += 1
            if self._last_cycle_start is not None:
                instant = 1.0 / max(1e-3, started - self._last_cycle_start)
                self._rate_hz = instant if self._rate_hz is None else 0.8 * self._rate_hz + 0.2 * instant
            self._last_cycle_start = started
            if match is not None:
                self._accumulate_match(match)
            self._state = CameraMappingState(
                cycle=self._cycle,
                wall_time=time.time(),
                grid=self.grid,
                projections=projections,
                colour=colour,
                observed=observed,
                cell_map=cell_map,
                floor_z=floor_z,
                robot_xy=robot_xy,
                match=match,
                probabilities=probabilities,
                probability=probability,
                probability_observed=probability_observed,
                search_log_odds=search_log_odds,
                search_hits=search_hits,
            )
            self._stats = {
                "last_cycle": {
                    "capture_ms": round(capture_s * 1000, 1),
                    "total_ms": round(cycle_s * 1000, 1),
                    "received_kb": received_bytes // 1024,
                    "cameras_ok": sorted(projections),
                    "errors": capture_errors + decode_errors,
                    "updated_cells": updated_cells,
                    "inference_ms": round(inference_s * 1000, 1) if self._probability_model is not None else None,
                    "floor_z": round(floor_z, 3) if floor_z is not None else None,
                },
                "cameras": per_camera,
                "observed_cells": int(observed.sum()),
                "search": self._search_stats(search_log_odds),
                "match_last": match.to_dict() if match is not None else None,
            }
        return next_capture

    def _load_probability_model(self) -> None:
        """Ładuje model P(obiekt) w tym wątku (DINOv2 ładuje się kilka sekund — nie blokuje silnika)."""
        path = self.config.object_model_path
        if not Path(path).is_file():
            self._set_probability_error(f"Brak pliku modelu: {path}")
            return
        try:
            from services.object_probability.estimator import ObjectProbabilityModel  # torch jest opcjonalny
        except ImportError as exc:
            self._set_probability_error(f"Brak zależności wizyjnych (requirements-vision.txt): {exc}")
            return
        started = time.perf_counter()
        current = self._probability_model
        try:
            # Przy podmianie modelu DINOv2 zostaje ten sam — ładuje się tylko plik z prototypami.
            model = ObjectProbabilityModel(path, extractor=getattr(current, "extractor", None))
        except Exception as exc:  # noqa: BLE001 - bez modelu działa reszta mapowania
            LOGGER.exception("Nie udało się załadować modelu P(obiekt).")
            self._set_probability_error(f"{type(exc).__name__}: {exc}")
            return
        LOGGER.info("Model P(obiekt) załadowany (%s, %.1f s).", model.device, time.perf_counter() - started)
        with self._lock:
            self._probability_model = model
            self._probability_status.update(
                enabled=True,
                device=model.device,
                error=None,
                loaded_at=time.strftime("%H:%M:%S"),
                references=len(getattr(model, "references", [])),
            )

    def _search_stats(self, log_odds: Optional[np.ndarray]) -> Optional[dict]:
        if log_odds is None:
            return None
        cell_probability = self._belief.cell_probability()
        return {
            "max_cell_probability": round(float(cell_probability.max()), 3),
            "suspect_cells": int((cell_probability >= 0.5).sum()),
            "searched_cells": int(self._belief.searched_mask().sum()),
        }

    def _set_probability_error(self, error: str) -> None:
        LOGGER.warning("P(obiekt) wyłączone: %s", error)
        with self._lock:
            self._probability_status.update(enabled=False, error=error)

    def _accumulate_match(self, match: MatchStats) -> None:
        totals = self._match_totals
        if match.obstacle_on_occupied is not None:
            totals["obstacle_points"] += match.obstacle_points
            totals["obstacle_hits"] += match.obstacle_on_occupied * match.obstacle_points
        if match.floor_on_free is not None:
            totals["floor_points"] += match.floor_points
            totals["floor_hits"] += match.floor_on_free * match.floor_points

    def _floor_z(self) -> Optional[float]:
        """Wysokość podłogi w odom z estymaty płaszczyzny podłoża robota (gpe)."""
        try:
            state = self._robot_state_client.get_robot_state(timeout=self.config.timeout)
            odom_T_gpe = get_a_tform_b(
                state.kinematic_state.transforms_snapshot, ODOM_FRAME_NAME, GROUND_PLANE_FRAME_NAME
            )
        except Exception:  # noqa: BLE001 - bez podłogi działa wszystko poza miarą zgodności
            LOGGER.debug("Brak wysokości podłogi (gpe).", exc_info=True)
            return None
        return float(odom_T_gpe.z) if odom_T_gpe is not None else None

    # --- Zapytania (wywoływane z wątków FastAPI) ---

    def project(self, source: str, u: int, v: int) -> dict:
        """Kliknięty piksel (u, v) w oryginalnym, nieobróconym obrazie -> punkt w odom + komórka."""
        state = self.get_state()
        if state is None:
            raise LookupError("Brak jeszcze danych z kamer.")
        projection = state.projections.get(source)
        if projection is None:
            raise KeyError(source)
        view = projection.view
        height, width = view.shape
        if not (0 <= u < width and 0 <= v < height):
            raise ValueError(f"Piksel poza obrazem {width}x{height}.")

        result: dict[str, Any] = {
            "source": source,
            "pixel": [u, v],
            "acquisition_time": view.acquisition_time,
            "warning": None,
        }
        hit = project_pixel(view, u, v, state.grid, self.config.min_depth, self.config.max_depth)
        if hit is not None:
            point, depth_m, method = hit.point, hit.depth_m, "depth"
            if depth_m > _ACCURATE_DEPTH_M:
                result["warning"] = f"Głębia {depth_m:.1f} m > {_ACCURATE_DEPTH_M} m — mniejsza dokładność."
        else:
            point, kind, error = self._ray_cast(view, u, v)
            if point is None:
                result.update(method="none", warning=error)
                return result
            depth_m, method = None, f"ray_cast:{kind}"
            result["warning"] = "Brak głębi w pobliżu piksela — użyto ray cast."

        row, col, inside = state.grid.xy_to_rowcol(point[0], point[1])
        row, col, inside = int(row), int(col), bool(inside)
        pixel_probability = state.probabilities.get(source)
        if pixel_probability is not None:
            result["pixel_probability"] = round(float(pixel_probability[v, u]), 3)
            if inside and state.probability is not None and state.probability_observed[row, col]:
                result["cell_probability"] = round(float(state.probability[row, col]), 3)
        cell_map = self.latest_cell_map()
        occupancy = CELL_NAMES.get(int(cell_map[row, col])) if inside and cell_map is not None else None
        result.update(
            method=method,
            depth_m=round(depth_m, 3) if depth_m is not None else None,
            point_odom=[round(float(c), 3) for c in point],
            grid_cell={"row": row, "col": col},
            in_bounds=inside,
            occupancy=occupancy,
            grid_resolution=state.grid.resolution,
        )
        return result

    def _ray_cast(self, view, u: int, v: int) -> tuple[Optional[np.ndarray], Optional[str], Optional[str]]:
        if self._ray_cast_client is None:
            return None, None, "Brak głębi, a ray cast jest niedostępny."
        origin, direction = pixel_ray_odom(view, u, v)
        try:
            response = self._ray_cast_client.raycast(
                [float(c) for c in origin],
                [float(c) for c in direction],  # jednostkowy: distance_meters jest w jego jednostkach
                _RAY_CAST_TYPES,
                min_distance=self.config.min_depth,
                frame_name=ODOM_FRAME_NAME,
                timeout=self.config.timeout,
            )
        except Exception as exc:  # noqa: BLE001
            return None, None, f"Ray cast nie powiódł się: {type(exc).__name__}"
        if not response.hits:
            return None, None, "Brak głębi i brak trafienia ray cast."
        hit = min(response.hits, key=lambda h: h.distance_meters)
        position = hit.hit_position_in_hit_frame
        point = np.array([position.x, position.y, position.z])
        if response.hit_frame_name and response.hit_frame_name != ODOM_FRAME_NAME:
            odom_T_hit = get_a_tform_b(response.transforms_snapshot, ODOM_FRAME_NAME, response.hit_frame_name)
            if odom_T_hit is None:
                return None, None, f"Nieznana ramka trafienia {response.hit_frame_name}."
            point = np.array(odom_T_hit.transform_point(*point))
        kind = ray_cast_pb2.RayIntersection.Type.Name(hit.type).replace("TYPE_", "").lower()
        return point, kind, None

    def cell_pixels(self, row: int, col: int) -> dict:
        """Odwrotnie: które piksele najnowszych zdjęć trafiają w komórkę (row, col)."""
        state = self.get_state()
        if state is None:
            raise LookupError("Brak jeszcze danych z kamer.")
        if not (0 <= row < state.grid.size and 0 <= col < state.grid.size):
            raise ValueError(f"Komórka poza siatką {state.grid.size}x{state.grid.size}.")
        index = row * state.grid.size + col
        cameras = {}
        for source, projection in state.projections.items():
            vs, us = np.nonzero(projection.cell_index == index)
            if vs.size:
                cameras[source] = {
                    "pixels": int(vs.size),
                    "bbox_uv": [int(us.min()), int(vs.min()), int(us.max()), int(vs.max())],
                    "centroid_uv": [round(float(us.mean()), 1), round(float(vs.mean()), 1)],
                }
        x, y = state.grid.rowcol_to_xy(row, col)
        return {"grid_cell": {"row": row, "col": col}, "cell_center_odom": [round(x, 3), round(y, 3)], "cameras": cameras}


def _ratio(hits: float, total: int) -> Optional[float]:
    return round(hits / total, 4) if total else None
