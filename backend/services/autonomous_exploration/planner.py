"""Inflacja przeszkód i A* na siatce."""

from __future__ import annotations

import heapq
import math
from typing import Optional

import numpy as np

from .cell_constants import FREE, OCCUPIED


def stamp_robot_footprint_free(
    cell_map: np.ndarray,
    row: int,
    col: int,
    chebyshev_radius: int,
) -> None:
    """
    Wymusza FREE w kwadracie wokół (row, col).

    LOCAL GRID często oznacza komórki pod / bardzo blisko ciała jako OCCUPIED albo
    pozostawia UNKNOWN tam, gdzie nie ma pewnego pomiaru — wtedy A* nie ma startu.
    """
    if chebyshev_radius < 0:
        return
    h, w = cell_map.shape
    for di in range(-chebyshev_radius, chebyshev_radius + 1):
        for dj in range(-chebyshev_radius, chebyshev_radius + 1):
            ni, nj = row + di, col + dj
            if 0 <= ni < h and 0 <= nj < w:
                cell_map[ni, nj] = FREE


def occupied_bool(cell_map: np.ndarray) -> np.ndarray:
    return cell_map == OCCUPIED


def inflate_obstacles(occ: np.ndarray, radius_cells: int) -> np.ndarray:
    """occ: bool [H,W]. Zwraca bool zablokowanych komórek po dilacji (8-sąsiedztwo)."""
    cur = occ.astype(bool)
    if radius_cells <= 0:
        return cur.copy()
    h, w = cur.shape
    for _ in range(int(radius_cells)):
        nxt = cur.copy()
        for i in range(h):
            for j in range(w):
                if not cur[i, j]:
                    continue
                for di in (-1, 0, 1):
                    for dj in (-1, 0, 1):
                        if di == 0 and dj == 0:
                            continue
                        ni, nj = i + di, j + dj
                        if 0 <= ni < h and 0 <= nj < w:
                            nxt[ni, nj] = True
        cur = nxt
    return cur


def walkable_for_planning(cell_map: np.ndarray, inflated_block: np.ndarray) -> np.ndarray:
    return (cell_map == FREE) & ~inflated_block


def astar(
    start: tuple[int, int],
    goal: tuple[int, int],
    walkable: np.ndarray,
) -> Optional[list[tuple[int, int]]]:
    """8-sąsiedztwo, koszt 1 lub sqrt(2). start/goal to (wiersz, kolumna)."""
    h, w = walkable.shape
    si, sj = start
    gi, gj = goal
    if not (0 <= si < h and 0 <= sj < w and walkable[si, sj]):
        return None
    if not (0 <= gi < h and 0 <= gj < w and walkable[gi, gj]):
        return None

    def hfun(i: int, j: int) -> float:
        return math.hypot(gi - i, gj - j)

    open_heap: list[tuple[float, float, tuple[int, int]]] = []
    heapq.heappush(open_heap, (hfun(si, sj), 0.0, (si, sj)))
    came: dict[tuple[int, int], tuple[int, int] | None] = {(si, sj): None}
    gscore: dict[tuple[int, int], float] = {(si, sj): 0.0}

    neigh = []
    for di in (-1, 0, 1):
        for dj in (-1, 0, 1):
            if di == 0 and dj == 0:
                continue
            step = math.sqrt(2) if di != 0 and dj != 0 else 1.0
            neigh.append((di, dj, step))

    while open_heap:
        _, g_pop, (ci, cj) = heapq.heappop(open_heap)
        if abs(g_pop - gscore[(ci, cj)]) > 1e-9:
            continue
        if (ci, cj) == (gi, gj):
            path = []
            cur: tuple[int, int] | None = (gi, gj)
            while cur is not None:
                path.append(cur)
                cur = came[cur]
            path.reverse()
            return path

        cg = gscore[(ci, cj)]
        for di, dj, step in neigh:
            ni, nj = ci + di, cj + dj
            if not (0 <= ni < h and 0 <= nj < w):
                continue
            if not walkable[ni, nj]:
                continue
            tent = cg + step
            key = (ni, nj)
            if key not in gscore or tent < gscore[key]:
                gscore[key] = tent
                came[key] = (ci, cj)
                f = tent + hfun(ni, nj)
                heapq.heappush(open_heap, (f, tent, key))
    return None
