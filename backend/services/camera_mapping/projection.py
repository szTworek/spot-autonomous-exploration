"""Geometria: piksel obrazu <-> punkt 3D w odom <-> komórka siatki eksploracji.

Czysty numpy (bez bosdyn), więc testowalne offline. Konwencje:
- ramka kamery optyczna: x w prawo, y w dół, z do przodu — jak
  bosdyn.client.image.pixel_to_camera_space / depth_image_to_pointcloud,
- głębia to odległość wzdłuż osi optycznej (z), nie długość promienia,
- komórka: col = floor((x - min_x) / res), row = floor((y - min_y) / res) — identycznie jak
  grid_update.update_map_from_observation, więc obraz i siatka zajętości trafiają w te same komórki.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np

from services.autonomous_exploration.cell_constants import grid_size

# Prostopadłościan wokół korpusu (w ramce body), z którego odrzucamy punkty — nogi i korpus
# widoczne w kamerach bocznych/tylnej nie mogą trafić na mapę jako przeszkody.
ROBOT_BOX_HALF_LENGTH_M = 0.65
ROBOT_BOX_HALF_WIDTH_M = 0.35


@dataclass(frozen=True)
class GridSpec:
    """Geometria siatki eksploracji — te same wartości, których używa ExplorationEngine."""

    origin_x: float
    origin_y: float
    half_extent: float
    resolution: float

    @property
    def size(self) -> int:
        return grid_size(self.half_extent, self.resolution)

    @property
    def min_xy(self) -> tuple[float, float]:
        return self.origin_x - self.half_extent, self.origin_y - self.half_extent

    def xy_to_rowcol(self, x, y) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Zwraca (row, col, inside) — wektorowo; inside=False dla punktów poza mapą."""
        min_x, min_y = self.min_xy
        col = np.floor((np.asarray(x, dtype=np.float64) - min_x) / self.resolution).astype(np.int64)
        row = np.floor((np.asarray(y, dtype=np.float64) - min_y) / self.resolution).astype(np.int64)
        size = self.size
        inside = (col >= 0) & (col < size) & (row >= 0) & (row < size)
        return row, col, inside

    def rowcol_to_xy(self, row: int, col: int) -> tuple[float, float]:
        """Środek komórki (jak cell_constants.ij_to_world_xy_center)."""
        min_x, min_y = self.min_xy
        return min_x + (col + 0.5) * self.resolution, min_y + (row + 0.5) * self.resolution


@dataclass(frozen=True)
class CameraView:
    """Jedno zdjęcie: kolor + wyrównana głębia + kalibracja + poza kamery w odom."""

    source: str  # nazwa kamery, np. "frontleft"
    rgb: np.ndarray  # (H, W, 3) uint8
    depth_m: np.ndarray  # (H, W) float32, 0 = brak głębi
    fx: float
    fy: float
    cx: float
    cy: float
    odom_T_cam: np.ndarray  # (4, 4)
    odom_T_body: Optional[np.ndarray]  # (4, 4) w chwili zdjęcia
    acquisition_time: float  # [s], zegar robota
    frame_name: str = ""
    jpeg: bytes = b""  # oryginalny JPEG (do podglądu), jeśli robot go zwrócił

    @property
    def shape(self) -> tuple[int, int]:
        return self.depth_m.shape[0], self.depth_m.shape[1]


@dataclass(frozen=True)
class ViewProjection:
    """Wynik rzutowania jednego widoku na siatkę."""

    view: CameraView
    v: np.ndarray  # (N,) wiersze pikseli z poprawną głębią (po filtrach)
    u: np.ndarray  # (N,) kolumny pikseli
    points: np.ndarray  # (N, 3) punkty w odom
    rows: np.ndarray  # (N,) wiersz komórki
    cols: np.ndarray  # (N,) kolumna komórki
    inside: np.ndarray  # (N,) czy komórka leży na mapie
    cell_index: np.ndarray  # (H, W) int32: row * size + col, -1 = brak głębi / poza mapą


@dataclass(frozen=True)
class PixelProjection:
    point: np.ndarray  # (3,) odom
    depth_m: float
    row: int
    col: int
    inside: bool


def transform_points(a_T_b: np.ndarray, points_b: np.ndarray) -> np.ndarray:
    return points_b @ a_T_b[:3, :3].T + a_T_b[:3, 3]


def valid_depth_mask(view: CameraView, min_depth: float, max_depth: float) -> np.ndarray:
    depth = view.depth_m
    return (depth > min_depth) & (depth < max_depth)


def backproject(view: CameraView, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Piksele z maski -> (v, u, punkty w odom)."""
    v, u = np.nonzero(mask)
    z = view.depth_m[v, u].astype(np.float64)
    points_cam = np.stack(
        [(u - view.cx) / view.fx * z, (v - view.cy) / view.fy * z, z],
        axis=1,
    )
    return v, u, transform_points(view.odom_T_cam, points_cam)


def outside_robot_box(view: CameraView, points_odom: np.ndarray) -> np.ndarray:
    """True dla punktów poza obrysem korpusu (w rzucie z góry, w ramce body)."""
    if view.odom_T_body is None or len(points_odom) == 0:
        return np.ones(len(points_odom), dtype=bool)
    points_body = transform_points(np.linalg.inv(view.odom_T_body), points_odom)
    inside = (np.abs(points_body[:, 0]) < ROBOT_BOX_HALF_LENGTH_M) & (
        np.abs(points_body[:, 1]) < ROBOT_BOX_HALF_WIDTH_M
    )
    return ~inside


def project_view(view: CameraView, grid: GridSpec, min_depth: float, max_depth: float) -> ViewProjection:
    """Rzutuje wszystkie piksele z poprawną głębią na siatkę i buduje mapę piksel -> komórka."""
    v, u, points = backproject(view, valid_depth_mask(view, min_depth, max_depth))
    keep = outside_robot_box(view, points)
    v, u, points = v[keep], u[keep], points[keep]
    rows, cols, inside = grid.xy_to_rowcol(points[:, 0], points[:, 1])

    cell_index = np.full(view.shape, -1, dtype=np.int32)
    cell_index[v[inside], u[inside]] = (rows[inside] * grid.size + cols[inside]).astype(np.int32)
    return ViewProjection(view, v, u, points, rows, cols, inside, cell_index)


def project_pixel(
    view: CameraView,
    u: int,
    v: int,
    grid: GridSpec,
    min_depth: float,
    max_depth: float,
    window: int = 3,
) -> Optional[PixelProjection]:
    """Kliknięty piksel -> punkt w odom. Głębia to mediana poprawnych wartości w oknie
    (2*window+1)^2, bo głębia stereo ma dziury. None, gdy w oknie nie ma głębi."""
    height, width = view.shape
    patch = view.depth_m[max(v - window, 0): min(v + window + 1, height),
                         max(u - window, 0): min(u + window + 1, width)]
    valid = patch[(patch > min_depth) & (patch < max_depth)]
    if valid.size == 0:
        return None
    z = float(np.median(valid))
    point_cam = np.array([[(u - view.cx) / view.fx * z, (v - view.cy) / view.fy * z, z]])
    point = transform_points(view.odom_T_cam, point_cam)[0]
    row, col, inside = grid.xy_to_rowcol(point[0], point[1])
    return PixelProjection(point, z, int(row), int(col), bool(inside))


def pixel_ray_odom(view: CameraView, u: float, v: float) -> tuple[np.ndarray, np.ndarray]:
    """Promień przez piksel: (początek, kierunek jednostkowy) w odom."""
    direction_cam = np.array([(u - view.cx) / view.fx, (v - view.cy) / view.fy, 1.0])
    direction_cam /= np.linalg.norm(direction_cam)
    return view.odom_T_cam[:3, 3].copy(), view.odom_T_cam[:3, :3] @ direction_cam


def point_to_pixel(view: CameraView, point_odom: np.ndarray) -> Optional[tuple[float, float, float]]:
    """Punkt w odom -> (u, v, głębia). None, gdy punkt jest za kamerą."""
    point_cam = transform_points(np.linalg.inv(view.odom_T_cam), np.asarray(point_odom, dtype=np.float64)[None])[0]
    if point_cam[2] <= 0:
        return None
    return (
        view.fx * point_cam[0] / point_cam[2] + view.cx,
        view.fy * point_cam[1] / point_cam[2] + view.cy,
        float(point_cam[2]),
    )
