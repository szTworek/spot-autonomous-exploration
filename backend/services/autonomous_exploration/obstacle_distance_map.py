"""Helpery do obstacle_distance (Local Grid) — rozpakowanie i konwersja do chmury punktów.

Przeniesione z szymon_examples/2d_map/obstacle_distance_map.py (bez części CLI / zapisu).
Wymaga działającego estop zgodnie z wymaganiami Boston Dynamics API.
"""

from __future__ import annotations

import logging

import numpy as np

from bosdyn.api import local_grid_pb2
from bosdyn.client.frame_helpers import (
    GROUND_PLANE_FRAME_NAME,
    VISION_FRAME_NAME,
    get_a_tform_b,
)

LOGGER = logging.getLogger(__name__)

GRID_TYPE = 'obstacle_distance'


def _local_grid_response_ok():
    """Protobuf może wystawić STATUS_OK na klasie lub w zagnieżdżonym Status."""
    cls = local_grid_pb2.LocalGridResponse
    ok = getattr(cls, 'STATUS_OK', None)
    if ok is not None:
        return ok
    return cls.Status.STATUS_OK


LG_STATUS_OK = _local_grid_response_ok()


def expand_data_by_rle_count(local_grid_proto, data_type=np.int16):
    """Rozpakuj RLE — jak w examples/visualizer/basic_streaming_visualizer.py."""
    cells_pz = np.frombuffer(local_grid_proto.local_grid.data, dtype=data_type)
    cells_pz_full = []
    for i in range(0, len(local_grid_proto.local_grid.rle_counts)):
        for _j in range(0, local_grid_proto.local_grid.rle_counts[i]):
            cells_pz_full.append(cells_pz[i])
    return np.array(cells_pz_full)


def get_numpy_data_type(local_grid_proto):
    if local_grid_proto.cell_format == local_grid_pb2.LocalGrid.CELL_FORMAT_UINT16:
        return np.uint16
    if local_grid_proto.cell_format == local_grid_pb2.LocalGrid.CELL_FORMAT_INT16:
        return np.int16
    if local_grid_proto.cell_format == local_grid_pb2.LocalGrid.CELL_FORMAT_UINT8:
        return np.uint8
    if local_grid_proto.cell_format == local_grid_pb2.LocalGrid.CELL_FORMAT_INT8:
        return np.int8
    if local_grid_proto.cell_format == local_grid_pb2.LocalGrid.CELL_FORMAT_FLOAT64:
        return np.float64
    if local_grid_proto.cell_format == local_grid_pb2.LocalGrid.CELL_FORMAT_FLOAT32:
        return np.float32
    return None


def unpack_grid(local_grid_proto):
    """Rozpakuj surową lub RLE siatkę — jak w basic_streaming_visualizer."""
    data_type = get_numpy_data_type(local_grid_proto.local_grid)
    if data_type is None:
        return None
    if local_grid_proto.local_grid.encoding == local_grid_pb2.LocalGrid.ENCODING_RAW:
        full_grid = np.frombuffer(local_grid_proto.local_grid.data, dtype=data_type)
    elif local_grid_proto.local_grid.encoding == local_grid_pb2.LocalGrid.ENCODING_RLE:
        full_grid = expand_data_by_rle_count(local_grid_proto, data_type=data_type)
    else:
        return None
    if local_grid_proto.local_grid.cell_value_scale == 0:
        return full_grid
    full_grid_float = full_grid.astype(np.float64)
    full_grid_float *= local_grid_proto.local_grid.cell_value_scale
    full_grid_float += local_grid_proto.local_grid.cell_value_offset
    return full_grid_float


def offset_grid_pixels(pts, vision_tform_local_grid, cell_size):
    x_base = vision_tform_local_grid.position.x + cell_size * 0.5
    y_base = vision_tform_local_grid.position.y + cell_size * 0.5
    pts[:, 0] += x_base
    pts[:, 1] += y_base
    return pts


def ground_height_z_in_vision_frame(robot_state) -> float:
    vision_tform_gpe = get_a_tform_b(
        robot_state.kinematic_state.transforms_snapshot,
        VISION_FRAME_NAME,
        GROUND_PLANE_FRAME_NAME,
    )
    if vision_tform_gpe is None:
        raise RuntimeError('Brak transformacji vision<-gpe w drzewie klatek.')
    return vision_tform_gpe.position.z


def obstacle_grid_points_vision(local_grid_response, robot_state) -> tuple[np.ndarray, np.ndarray]:
    """
    Zwraca (pts_Nx3_w_vision, values_N) — wszystkie komórki (do maskowania zajętości osobno).
    """
    lg = local_grid_response.local_grid
    cell_size = lg.extent.cell_size
    nx = lg.extent.num_cells_x
    ny = lg.extent.num_cells_y
    cells_obstacle_dist = unpack_grid(local_grid_response)
    if cells_obstacle_dist is None:
        raise RuntimeError('Nie udało się rozpakować obstacle_distance.')

    ys, xs = np.mgrid[0:nx, 0:ny]
    cell_count = nx * ny
    if cells_obstacle_dist.size != cell_count:
        raise RuntimeError(
            f'Niezgodny rozmiar siatki: dane {cells_obstacle_dist.size}, oczekiwano {cell_count}.'
        )

    z_ground = ground_height_z_in_vision_frame(robot_state)
    z = np.ones(cell_count, dtype=np.float32) * z_ground
    pts = np.vstack([np.ravel(xs).astype(np.float32), np.ravel(ys).astype(np.float32), z]).T
    pts[:, [0, 1]] *= cell_size

    transforms_snapshot = lg.transforms_snapshot
    vision_tform_local_grid = get_a_tform_b(
        transforms_snapshot,
        VISION_FRAME_NAME,
        lg.frame_name_local_grid_data,
    )
    if vision_tform_local_grid is None:
        raise RuntimeError('Brak transformacji vision<-local_grid w snapshot siatki.')
    pts = offset_grid_pixels(pts, vision_tform_local_grid, cell_size)

    vals = cells_obstacle_dist.astype(np.float32).ravel()
    return pts, vals


def unknown_mask_flat(local_grid_response, expected_count: int) -> np.ndarray | None:
    """Ta sama kolejność co pole data siatki."""
    raw = local_grid_response.local_grid.unknown_cells
    if not raw:
        return None
    u = np.frombuffer(raw, dtype=np.uint8)
    if u.size != expected_count:
        LOGGER.warning(
            'unknown_cells ma rozmiar %d, oczekiwano %d — ignoruję maskę.', u.size, expected_count
        )
        return None
    return u != 0
