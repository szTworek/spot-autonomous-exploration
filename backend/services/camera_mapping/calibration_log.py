"""Nagrywanie danych do estymacji P_fa i P_d (MLE).

Rejestrator jest włączany z ekranu „Kalibracja detektora” (routers/calibration.py) i działa w każdej
sesji z wykrywaniem obiektu (tryb manualny z szukaniem albo misja): wątek kamer (worker.py) po każdym
cyklu oddaje piksele każdej kamery przypisane do komórek siatki, a rejestrator agreguje je w komórce.

Pliki (logs/ jest w .gitignore), backend/logs/calibration/:
- <id>.csv — jeden wiersz na (cykl, komórka, kamera): jedno spojrzenie jednej kamery na jedną komórkę.
  Mapa w czasie działania łączy kamery maksimum (p(c) = max p, P_d(c) = max P_d), więc estymator
  odtwarza to samo grupując wiersze po (cycle, row, col). Geometria (r, a = theta/theta_half) jest
  zapisana surowo, żeby P_d(r, a; phi) dało się policzyć dla dowolnych parametrów phi.
- <id>-object.csv (tylko scenario = "object") — jeden wiersz na (cykl, kamera): środek obiektu
  zrzutowany do kamery (czy w kadrze, głębia, kąt, rozmiar w pikselach, czy zasłonięty) i max p w oknie
  wokół niego. To krzywa wykrycia na poziomie obiektu, niezależna od tego, czy obiekt ma głębię.
- <id>.json — ustawienia, pozycja obiektu, model detektora, model obiektu, statystyki pokrycia.

Etykieta m w <id>.csv:
- scenario = "no_object": obiektu nie ma, każda komórka ma m = 0 (dane do P_fa),
- scenario = "object": m = 1, gdy środek komórki leży w promieniu object_radius_m od obiektu, inaczej 0.
  dist_obj_m pozwala przy estymacji wybrać inny promień i pierścień wykluczenia wokół obiektu.

Pozycja obiektu (scenario = "object"): albo podana wprost w odom (objects), albo „obiekt stoi przed
Spotem”: object_ahead_m = zmierzona odległość od przedniej ściany korpusu (kamery przednie) do środka
obiektu, object_lateral_m = przesunięcie w bok (+ w lewo). Pozycja jest ustalana raz, w pierwszym cyklu
z pozą robota — robot musi wtedy stać tam, gdzie mierzono. Przód korpusu = średnie x kamer przednich w
układzie korpusu (z kalibracji robota), w razie braku FRONT_OFFSET_FALLBACK_M.
"""

from __future__ import annotations

import csv
import json
import logging
import math
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional

import numpy as np
from pydantic import BaseModel, Field, model_validator

from .search_belief import DetectorModel, detection_probability

LOGGER = logging.getLogger(__name__)

CALIBRATION_DIR = Path(__file__).resolve().parents[2] / "logs" / "calibration"

COLUMNS = (
    "cycle",  # numer cyklu kamer od początku nagrania (1, 2, ...)
    "t_s",  # czas od startu nagrania [s]
    "camera",  # frontleft / frontright / left / right / back
    "row",  # komórka siatki (row = y, col = x)
    "col",
    "cell_x",  # środek komórki w odom [m]
    "cell_y",
    "robot_x",  # pozycja i kurs korpusu w odom w chwili zdjęcia [m, rad]
    "robot_y",
    "robot_yaw",
    "n_px",  # ile pikseli tej kamery trafiło w komórkę
    "p_max",  # max P(obiekt) po pikselach — to, co mapa bierze jako p(c)
    "p_mean",
    "frac_hit_px",  # ułamek pikseli z p > threshold
    "r_mean",  # głębia Z wzdłuż osi optycznej [m] — r w P_d(r, theta)
    "r_min",
    "a_mean",  # theta / theta_half (0 = oś optyczna, 1 = krawędź kadru) — kąt w P_d
    "a_min",
    "h_mean",  # wysokość punktów nad podłogą [m] (puste bez estymaty podłogi)
    "occupancy",  # siatka zajętości: 0 nieznana, 1 wolna, 2 zajęta (cell_constants)
    "pd_model",  # max P_d po pikselach z modelem użytym podczas nagrania (DetectorModel w .json)
    "m",  # 1 = obiekt w komórce, 0 = brak, puste = nieznane (pozycja obiektu jeszcze nieustalona)
    "dist_obj_m",  # odległość środka komórki od środka obiektu [m]
)

OBJECT_COLUMNS = (
    "cycle",
    "t_s",
    "camera",
    "robot_x",
    "robot_y",
    "robot_yaw",
    "in_fov",  # 1 = środek obiektu przed kamerą i w kadrze
    "u",  # piksel środka obiektu w surowym obrazie (jak głębia i projekcja)
    "v",
    "z_cam_m",  # głębia środka obiektu wzdłuż osi optycznej [m] — r w P_d
    "dist_m",  # odległość kamera -> środek obiektu [m]
    "a",  # theta / theta_half z kolumny u — kąt w P_d
    "size_px",  # szerokość obiektu na obrazie: object_size_m * fx / z
    "win_px",  # promień okna wokół (u, v), w którym liczone są p i głębia
    "depth_med_m",  # mediana poprawnej głębi w oknie (puste = brak głębi)
    "depth_valid_frac",  # ułamek pikseli okna z poprawną głębią
    "occluded",  # 1 = w oknie coś bliżej niż obiekt (depth_med < z_cam - OCCLUSION_MARGIN_M)
    "p_win_max",  # max P(obiekt) w oknie
    "p_win_mean",
    "z_hit",  # 1 = p_win_max > threshold
    "cells_m1",  # ile wierszy <id>.csv z m = 1 dała ta kamera w tym cyklu (komórki obiektu z głębią)
    "p_cells_max",  # max p_max po tych komórkach (puste, gdy brak) — to widzi mapa
)

# Kosze pokrycia pokazywane w aplikacji: odległość [m] x kąt (a = theta / theta_half).
R_EDGES = (0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, math.inf)
A_EDGES = (0.0, 1 / 3, 2 / 3, math.inf)

FRONT_CAMERAS = ("frontleft", "frontright")
FRONT_OFFSET_FALLBACK_M = 0.45  # środek korpusu -> przód, gdy brak kalibracji kamer przednich
OCCLUSION_MARGIN_M = 0.25
MIN_WINDOW_PX = 3


class ObjectPosition(BaseModel):
    x: float
    y: float


class CalibrationConfig(BaseModel):
    title: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=2000, description="Opis otoczenia, oświetlenia, przedmiotów mylących.")
    scenario: Literal["no_object", "object"] = Field(
        default="no_object", description="no_object = obiektu nie ma (wszystkie m = 0, dane do P_fa)."
    )
    objects: list[ObjectPosition] = Field(default_factory=list, description="Położenia obiektu w odom (scenario=object).")
    object_ahead_m: Optional[float] = Field(
        default=None, ge=0.0, le=5.0, description="Odległość od przodu korpusu Spota do środka obiektu [m] (obiekt przed robotem)."
    )
    object_lateral_m: float = Field(default=0.0, ge=-3.0, le=3.0, description="Przesunięcie obiektu w bok [m], + = w lewo.")
    object_size_m: float = Field(default=0.2, gt=0.0, le=2.0, description="Szerokość / wysokość obiektu [m].")
    object_radius_m: float = Field(default=0.15, gt=0.0, le=1.0, description="Promień śladu obiektu na siatce [m] (m = 1).")

    @model_validator(mode="after")
    def _object_position(self) -> "CalibrationConfig":
        self.title = self.title.strip()
        if self.scenario == "object" and not self.objects and self.object_ahead_m is None:
            raise ValueError("Scenariusz z obiektem wymaga odległości obiektu przed Spotem albo położeń w odom.")
        return self


@dataclass
class _Stats:
    cycles: int = 0
    rows: int = 0
    hits: int = 0  # wiersze z p_max > threshold
    last_cycle_wall: Optional[float] = None


def _bins() -> np.ndarray:
    return np.zeros((len(R_EDGES) - 1, len(A_EDGES) - 1), dtype=np.int64)


def _bin_index(r: np.ndarray, a: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    r_bin = np.clip(np.searchsorted(R_EDGES, r, side="right") - 1, 0, len(R_EDGES) - 2)
    a_bin = np.clip(np.searchsorted(A_EDGES, a, side="right") - 1, 0, len(A_EDGES) - 2)
    return r_bin, a_bin


class CalibrationRecorder:
    """Jedno nagranie naraz; zapis z wątku kamer, start/stop/stan z wątków FastAPI."""

    def __init__(self, directory: Path = CALIBRATION_DIR) -> None:
        self.directory = directory
        self._lock = threading.Lock()
        self._id: Optional[str] = None
        self._config: Optional[CalibrationConfig] = None
        self._handle = None
        self._writer: Optional[Any] = None
        self._object_handle = None
        self._object_writer: Optional[Any] = None
        self._started_wall = 0.0
        self._started_at: Optional[str] = None
        self._stats = _Stats()
        self._looks = _bins()
        self._bin_hits = _bins()
        self._obj_looks = _bins()  # obiekt w kadrze i niezasłonięty
        self._obj_hits = _bins()
        self._obj_cell_looks = 0  # wiersze z m = 1
        self._obj_cell_hits = 0
        self._cells: set[int] = set()
        self._object_xy: Optional[np.ndarray] = None  # (k, 2) w odom
        self._object_info: Optional[dict] = None
        self._meta: dict[str, Any] = {}
        self._last: Optional[dict] = None  # podsumowanie ostatniego zakończonego nagrania
        self._error: Optional[str] = None

    # --- sterowanie ---

    def is_active(self) -> bool:
        return self._writer is not None  # odczyt bez locka: worker tylko decyduje, czy zbierać piksele

    def start(self, config: CalibrationConfig, meta: Optional[dict] = None) -> dict:
        with self._lock:
            if self._writer is not None:
                raise RuntimeError("Nagrywanie już trwa.")
            self.directory.mkdir(parents=True, exist_ok=True)
            self._id = datetime.now().strftime("%Y%m%d-%H%M%S")
            suffix = 2
            while self._path(".csv").exists():  # dwa nagrania w tej samej sekundzie
                self._id = f"{datetime.now():%Y%m%d-%H%M%S}-{suffix}"
                suffix += 1
            self._config = config
            self._handle = self._path(".csv").open("w", newline="", encoding="utf-8")
            self._writer = csv.writer(self._handle)
            self._writer.writerow(COLUMNS)
            if config.scenario == "object":
                self._object_handle = self._path("-object.csv").open("w", newline="", encoding="utf-8")
                self._object_writer = csv.writer(self._object_handle)
                self._object_writer.writerow(OBJECT_COLUMNS)
            self._started_wall = time.time()
            self._started_at = datetime.now().isoformat(timespec="seconds")
            self._stats = _Stats()
            for array in (self._looks, self._bin_hits, self._obj_looks, self._obj_hits):
                array[:] = 0
            self._obj_cell_looks = self._obj_cell_hits = 0
            self._cells = set()
            self._error = None
            self._object_xy = None
            self._object_info = None
            if config.scenario == "object" and config.objects:
                self._object_xy = np.array([[o.x, o.y] for o in config.objects], dtype=np.float64)
                self._object_info = {"source": "odom", "xy": self._object_xy.round(3).tolist(), "cycle": 0}
            self._meta = {
                "id": self._id,
                "started_at": self._started_at,
                "finished_at": None,
                "columns": list(COLUMNS),
                "object_columns": list(OBJECT_COLUMNS) if config.scenario == "object" else None,
                "row_definition": "jedno spojrzenie jednej kamery na jedną komórkę w jednym cyklu",
                **config.model_dump(),
                "object_position": self._object_info,
                **(meta or {}),
            }
            self._write_meta()
        LOGGER.info("Kalibracja %s: nagrywanie (%s, %s).", self._id, config.scenario, config.title or "bez tytułu")
        return self.get_state()

    def stop(self) -> Optional[dict]:
        """Zamyka pliki; None, gdy nic nie było nagrywane."""
        with self._lock:
            if self._writer is None:
                return None
            self._handle.close()
            self._handle = self._writer = None
            if self._object_handle is not None:
                self._object_handle.close()
            self._object_handle = self._object_writer = None
            self._meta["finished_at"] = datetime.now().isoformat(timespec="seconds")
            self._meta["stats"] = self._stats_dict()
            self._write_meta()
            self._last = {"id": self._id, "title": self._config.title if self._config else "", **self._meta["stats"]}
            LOGGER.info("Kalibracja %s: koniec, %d wierszy z %d cykli.", self._id, self._stats.rows, self._stats.cycles)
        return self.get_state()

    def object_xy(self) -> Optional[tuple[float, float]]:
        """Pozycja obiektu bieżącego nagrania w odom (do zaznaczenia na mapach) albo None."""
        if self._writer is None or self._object_xy is None:
            return None
        return float(self._object_xy[0, 0]), float(self._object_xy[0, 1])

    def get_state(self) -> dict:
        with self._lock:
            active = self._writer is not None
            age = None
            if active and self._stats.last_cycle_wall is not None:
                age = round(time.time() - self._stats.last_cycle_wall, 1)
            return {
                "active": active,
                "id": self._id if active else None,
                "title": self._config.title if active and self._config else "",
                "scenario": self._config.scenario if active and self._config else None,
                "started_at": self._started_at if active else None,
                "last_cycle_age_s": age,
                "error": self._error,
                "object": dict(self._object_info) if active and self._object_info else None,
                "stats": self._stats_dict() if active else None,
                "last": self._last,
            }

    # --- zapis z wątku kamer ---

    def record_cycle(
        self,
        views: list[dict],
        grid: Any,
        cell_map: Optional[np.ndarray],
        odom_T_body: Optional[np.ndarray],
        detector: DetectorModel,
        floor_z: Optional[float] = None,
    ) -> None:
        """views: [{source, rows, cols, p, depth, angle, height, view, probability}] — piksele jednej
        kamery z tego cyklu (te same, które dostaje SearchBelief), CameraView i pełna mapa P(obiekt).
        Błąd zapisu jest tylko logowany."""
        if self._writer is None:
            return
        try:
            self._record(views, grid, cell_map, odom_T_body, detector, floor_z)
        except Exception as exc:  # noqa: BLE001 - nagrywanie nie może zepsuć mapowania
            LOGGER.exception("Kalibracja: błąd zapisu cyklu.")
            with self._lock:
                self._error = f"{type(exc).__name__}: {exc}"[:300]

    def _record(self, views, grid, cell_map, odom_T_body, detector: DetectorModel, floor_z) -> None:
        now = time.time()
        config = self._config
        robot = ("", "", "")
        if odom_T_body is not None:
            yaw = math.atan2(float(odom_T_body[1, 0]), float(odom_T_body[0, 0]))
            robot = (_f(odom_T_body[0, 3], 3), _f(odom_T_body[1, 3], 3), _f(yaw, 4))
        with self._lock:
            cycle = self._stats.cycles + 1
        if config is not None and config.scenario == "object" and self._object_xy is None and odom_T_body is not None:
            self._fix_object_ahead(config, views, odom_T_body, cycle)
        objects = self._object_xy
        threshold = detector.hit_threshold
        size = grid.size
        min_x, min_y = grid.min_xy
        t_s = _f(now - self._started_wall, 2)

        out_rows: list[tuple] = []
        object_rows: list[tuple] = []
        looks, bin_hits = _bins(), _bins()
        obj_looks, obj_hits = _bins(), _bins()
        obj_cell_looks = obj_cell_hits = 0
        cells_seen: set[int] = set()

        for view in views:
            rows = np.asarray(view["rows"], dtype=np.int64)
            m1_count, m1_pmax = 0, None
            if rows.size:
                cols = np.asarray(view["cols"], dtype=np.int64)
                p = np.asarray(view["p"], dtype=np.float64)
                depth = np.asarray(view["depth"], dtype=np.float64)
                angle = np.asarray(view["angle"], dtype=np.float64)
                height = view.get("height")

                flat = rows * size + cols
                cells, inverse, counts = np.unique(flat, return_inverse=True, return_counts=True)
                n = cells.size
                p_max = np.full(n, -np.inf)
                np.maximum.at(p_max, inverse, p)
                r_min = np.full(n, np.inf)
                np.minimum.at(r_min, inverse, depth)
                a_min = np.full(n, np.inf)
                np.minimum.at(a_min, inverse, angle)
                pd_max = np.zeros(n)
                np.maximum.at(pd_max, inverse, detection_probability(depth, angle, detector))
                p_mean = np.bincount(inverse, weights=p, minlength=n) / counts
                frac_hit = np.bincount(inverse, weights=(p > threshold).astype(np.float64), minlength=n) / counts
                r_mean = np.bincount(inverse, weights=depth, minlength=n) / counts
                a_mean = np.bincount(inverse, weights=angle, minlength=n) / counts
                h_mean = None
                if height is not None:
                    h_mean = np.bincount(inverse, weights=np.asarray(height, dtype=np.float64), minlength=n) / counts

                cell_rows, cell_cols = cells // size, cells % size
                cx = min_x + (cell_cols + 0.5) * grid.resolution
                cy = min_y + (cell_rows + 0.5) * grid.resolution
                occupancy = cell_map[cell_rows, cell_cols] if cell_map is not None else None

                if config is None or config.scenario == "no_object":
                    labels, dist = np.zeros(n, dtype=np.int64), None
                elif objects is not None:
                    dist = np.min(np.hypot(cx[:, None] - objects[None, :, 0], cy[:, None] - objects[None, :, 1]), axis=1)
                    labels = (dist <= config.object_radius_m).astype(np.int64)
                else:
                    labels, dist = None, None

                source = view["source"]
                for k in range(n):
                    out_rows.append(
                        (
                            cycle, t_s, source, int(cell_rows[k]), int(cell_cols[k]), _f(cx[k], 3), _f(cy[k], 3), *robot,
                            int(counts[k]), _f(p_max[k], 4), _f(p_mean[k], 4), _f(frac_hit[k], 3),
                            _f(r_mean[k], 3), _f(r_min[k], 3), _f(a_mean[k], 3), _f(a_min[k], 3),
                            _f(h_mean[k], 3) if h_mean is not None else "",
                            int(occupancy[k]) if occupancy is not None else "",
                            _f(pd_max[k], 4),
                            int(labels[k]) if labels is not None else "",
                            _f(dist[k], 3) if dist is not None else "",
                        )
                    )
                r_bin, a_bin = _bin_index(r_mean, a_mean)
                np.add.at(looks, (r_bin, a_bin), 1)
                np.add.at(bin_hits, (r_bin, a_bin), (p_max > threshold).astype(np.int64))
                cells_seen.update(cells.tolist())
                if labels is not None and config is not None and config.scenario == "object":
                    on_object = labels == 1
                    m1_count = int(on_object.sum())
                    if m1_count:
                        m1_pmax = float(p_max[on_object].max())
                        obj_cell_looks += m1_count
                        obj_cell_hits += int((p_max[on_object] > threshold).sum())

            if objects is not None and config is not None and view.get("view") is not None:
                row = self._object_row(view, objects[0], config, floor_z, odom_T_body, threshold)
                if row is not None:
                    values, z_cam, a, in_fov, occluded, hit = row
                    object_rows.append((cycle, t_s, view["source"], *robot, *values, m1_count, _f(m1_pmax, 4) if m1_pmax is not None else ""))
                    if in_fov and not occluded:
                        rb, ab = _bin_index(np.array([z_cam]), np.array([a]))
                        obj_looks[rb[0], ab[0]] += 1
                        obj_hits[rb[0], ab[0]] += int(hit)

        with self._lock:
            if self._writer is None:  # stop() w trakcie cyklu
                return
            self._writer.writerows(out_rows)
            self._handle.flush()
            if self._object_writer is not None and object_rows:
                self._object_writer.writerows(object_rows)
                self._object_handle.flush()
            self._stats.cycles = cycle
            self._stats.rows += len(out_rows)
            self._stats.hits += int(bin_hits.sum())
            self._stats.last_cycle_wall = now
            self._looks += looks
            self._bin_hits += bin_hits
            self._obj_looks += obj_looks
            self._obj_hits += obj_hits
            self._obj_cell_looks += obj_cell_looks
            self._obj_cell_hits += obj_cell_hits
            self._cells |= cells_seen
            if "detector_model" not in self._meta:  # model czujnika z wątku kamer (pd_model, hit_threshold)
                self._meta["detector_model"] = asdict(detector)
                self._meta["grid_resolution_m"] = grid.resolution
                self._write_meta()

    def _fix_object_ahead(self, config: CalibrationConfig, views: list[dict], odom_T_body: np.ndarray, cycle: int) -> None:
        """Obiekt przed Spotem: pozycja w odom z pozy korpusu w pierwszym cyklu (robot stoi, gdzie mierzono)."""
        body_T_odom = np.linalg.inv(odom_T_body)
        offsets = [
            float((body_T_odom @ v["view"].odom_T_cam)[0, 3])
            for v in views
            if v["source"] in FRONT_CAMERAS and v.get("view") is not None
        ]
        front, source = (float(np.mean(offsets)), "front_cameras") if offsets else (FRONT_OFFSET_FALLBACK_M, "fallback")
        ahead = front + float(config.object_ahead_m)
        point_body = np.array([ahead, config.object_lateral_m, 0.0, 1.0])
        point = odom_T_body @ point_body
        self._object_xy = np.array([[point[0], point[1]]])
        yaw = math.atan2(float(odom_T_body[1, 0]), float(odom_T_body[0, 0]))
        self._object_info = {
            "source": "ahead_of_robot",
            "xy": [[round(float(point[0]), 3), round(float(point[1]), 3)]],
            "cycle": cycle,
            "robot_pose": [round(float(odom_T_body[0, 3]), 3), round(float(odom_T_body[1, 3]), 3), round(yaw, 4)],
            "measured_ahead_m": config.object_ahead_m,
            "lateral_m": config.object_lateral_m,
            "body_front_offset_m": round(front, 3),
            "body_front_offset_source": source,
            "distance_from_body_center_m": round(ahead, 3),
        }
        with self._lock:
            self._meta["object_position"] = self._object_info
            self._write_meta()
        LOGGER.info("Kalibracja %s: obiekt w odom (%.2f, %.2f), przód korpusu %.2f m (%s).", self._id, point[0], point[1], front, source)

    @staticmethod
    def _object_row(view: dict, obj_xy: np.ndarray, config: CalibrationConfig, floor_z, odom_T_body, threshold: float):
        """Środek obiektu zrzutowany do kamery + p i głębia w oknie wokół niego (kolumny OBJECT_COLUMNS)."""
        cam = view["view"]
        probability = view.get("probability")
        if floor_z is None:
            floor_z = float(odom_T_body[2, 3]) - 0.5 if odom_T_body is not None else 0.0
        point = np.array([obj_xy[0], obj_xy[1], floor_z + config.object_size_m / 2, 1.0])
        x, y, z = (np.linalg.inv(cam.odom_T_cam) @ point)[:3]
        dist = math.sqrt(x * x + y * y + z * z)
        height, width = cam.shape
        if z <= 0.05:  # obiekt za kamerą
            return (0, *("",) * 13), z, 0.0, False, False, False
        u, v = cam.fx * x / z + cam.cx, cam.fy * y / z + cam.cy
        theta_half = math.atan(max(cam.cx, width - cam.cx) / cam.fx)
        a = math.atan(abs(u - cam.cx) / cam.fx) / theta_half
        size_px = config.object_size_m * cam.fx / z
        in_fov = 0 <= u < width and 0 <= v < height
        if not in_fov:
            values = (0, _f(u, 1), _f(v, 1), _f(z, 3), _f(dist, 3), _f(a, 3), _f(size_px, 1), *("",) * 7)
            return values, z, a, False, False, False
        win = max(MIN_WINDOW_PX, int(round(size_px / 2)))
        ui, vi = int(u), int(v)
        u0, u1, v0, v1 = max(ui - win, 0), min(ui + win + 1, width), max(vi - win, 0), min(vi + win + 1, height)
        depth_patch = cam.depth_m[v0:v1, u0:u1]
        valid = depth_patch[depth_patch > 0]
        depth_med = float(np.median(valid)) if valid.size else None
        occluded = depth_med is not None and depth_med < z - OCCLUSION_MARGIN_M
        p_max = p_mean = None
        if probability is not None:
            patch = probability[v0:v1, u0:u1]
            p_max, p_mean = float(patch.max()), float(patch.mean())
        hit = p_max is not None and p_max > threshold
        values = (
            1, _f(u, 1), _f(v, 1), _f(z, 3), _f(dist, 3), _f(a, 3), _f(size_px, 1), win,
            _f(depth_med, 3) if depth_med is not None else "",
            _f(valid.size / max(depth_patch.size, 1), 3),
            int(occluded),
            _f(p_max, 4) if p_max is not None else "",
            _f(p_mean, 4) if p_mean is not None else "",
            int(hit),
        )
        return values, z, a, True, occluded, hit

    # --- pomocnicze ---

    def _stats_dict(self) -> dict:
        stats = {
            "cycles": self._stats.cycles,
            "rows": self._stats.rows,
            "hits": self._stats.hits,
            "cells": len(self._cells),
            "r_edges": [e if math.isfinite(e) else None for e in R_EDGES],
            "a_edges": [round(e, 4) if math.isfinite(e) else None for e in A_EDGES],
            "looks": self._looks.tolist(),
            "bin_hits": self._bin_hits.tolist(),
        }
        if self._config is not None and self._config.scenario == "object":
            stats["object"] = {
                "looks": self._obj_looks.tolist(),  # obiekt w kadrze i niezasłonięty, kosze z_cam x a
                "hits": self._obj_hits.tolist(),  # z nich p_win_max > threshold
                "cell_looks": self._obj_cell_looks,  # wiersze <id>.csv z m = 1
                "cell_hits": self._obj_cell_hits,
            }
        return stats

    def _path(self, suffix: str) -> Path:
        return self.directory / f"{self._id}{suffix}"

    def _write_meta(self) -> None:
        try:
            self._path(".json").write_text(json.dumps(self._meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001
            LOGGER.warning("Kalibracja: nie udało się zapisać metadanych.", exc_info=True)


def _f(value: Optional[float], digits: int) -> str:
    if value is None:
        return ""
    value = float(value)
    return "" if not math.isfinite(value) else f"{value:.{digits}f}"


# Singleton współdzielony przez worker.py i routers/calibration.py.
calibration_recorder = CalibrationRecorder()
