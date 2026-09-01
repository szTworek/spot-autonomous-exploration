"""Aktualizacja trójstanowej mapy z obserwacji Local Grid (odom XY)."""

from __future__ import annotations

import numpy as np

from .cell_constants import FREE, OCCUPIED


def update_map_from_observation(
    cell_map: np.ndarray,
    pts_odom_xy: np.ndarray,
    occupied: np.ndarray,
    cell_unknown: np.ndarray | None,
    origin_xy: np.ndarray,
    half_extent: float,
    resolution: float,
) -> None:
    """
    cell_unknown: True = komórka w danych LG oznaczona jako nieznana (pomijamy update).
    occupied: True = przeszkoda wg progu dystansu (już z maskowaniem unknown jak w live).
    """
    size = cell_map.shape[0]
    min_xy = origin_xy - half_extent

    if cell_unknown is None:
        unk = np.zeros(len(occupied), dtype=bool)
    else:
        unk = cell_unknown.astype(bool)

    valid = ~unk
    if not np.any(valid):
        return

    xy = pts_odom_xy[valid]
    occ = occupied[valid]
    ix = np.floor((xy[:, 0] - min_xy[0]) / resolution).astype(np.int64)
    iy = np.floor((xy[:, 1] - min_xy[1]) / resolution).astype(np.int64)
    inside = (ix >= 0) & (ix < size) & (iy >= 0) & (iy < size)
    ix = ix[inside]
    iy = iy[inside]
    occ = occ[inside]
    if ix.size == 0:
        return

    if np.any(occ):
        cell_map[iy[occ], ix[occ]] = OCCUPIED

    free_m = ~occ
    if np.any(free_m):
        cell_map[iy[free_m], ix[free_m]] = FREE
