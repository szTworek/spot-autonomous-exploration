"""Wykrywanie frontierów (FREE obok UNKNOWN) i wybór celów eksploracji."""

from __future__ import annotations

import math

import numpy as np

from .cell_constants import FREE, UNKNOWN


def frontier_mask(cell_map: np.ndarray) -> np.ndarray:
    u = np.pad(cell_map == UNKNOWN, ((1, 1), (1, 1)), constant_values=False)
    f = cell_map == FREE
    return f & (
        u[0:-2, 1:-1] | u[2:, 1:-1] | u[1:-1, 0:-2] | u[1:-1, 2:]
    )


def _cluster_frontiers(fr: np.ndarray) -> list[list[tuple[int, int]]]:
    """BFS 4-spójne klastry na maski frontier."""
    h, w = fr.shape
    vis = np.zeros_like(fr, dtype=bool)
    clusters: list[list[tuple[int, int]]] = []

    for i in range(h):
        for j in range(w):
            if not fr[i, j] or vis[i, j]:
                continue
            comp: list[tuple[int, int]] = []
            stack = [(i, j)]
            vis[i, j] = True
            while stack:
                ci, cj = stack.pop()
                comp.append((ci, cj))
                for di, dj in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    ni, nj = ci + di, cj + dj
                    if 0 <= ni < h and 0 <= nj < w and fr[ni, nj] and not vis[ni, nj]:
                        vis[ni, nj] = True
                        stack.append((ni, nj))
            if comp:
                clusters.append(comp)
    return clusters


def _dist_sq(a: tuple[int, int], b: tuple[int, int]) -> float:
    return float((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2)


def _unknown_neighbor_count(cell_map: np.ndarray, i: int, j: int) -> int:
    h, w = cell_map.shape
    n = 0
    for di, dj in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        ni, nj = i + di, j + dj
        if 0 <= ni < h and 0 <= nj < w and cell_map[ni, nj] == UNKNOWN:
            n += 1
    return n


def frontier_goal_candidates_explore(
    cell_map: np.ndarray,
    start_ij: tuple[int, int],
    w_unknown: float = 1.0,
    w_size: float = 0.5,
    w_dist: float = 0.35,
) -> list[tuple[int, int]]:
    """
    Jedna reprezentatywna komórka na klaster frontier, posortowana malejąco po score:
    score = w_unknown * avg_info + w_size * log1p(|klaster|) - w_dist * sqrt(d_min²)
    avg_info = średnia liczba sąsiadów UNKNOWN (4-spójnych) na komórkę w klastrze.
    Reprezentant = komórka w klastrze z największym lokalnym info (remis: dalej od startu).
    """
    fr = frontier_mask(cell_map)
    if not np.any(fr):
        return []
    clusters = _cluster_frontiers(fr)
    scored: list[tuple[float, tuple[int, int]]] = []

    for comp in clusters:
        info_gain = 0
        for ci, cj in comp:
            info_gain += _unknown_neighbor_count(cell_map, ci, cj)
        avg_info = float(info_gain) / max(1, len(comp))
        d_min_sq = min(_dist_sq(c, start_ij) for c in comp)
        score = (
            w_unknown * avg_info
            + w_size * math.log1p(len(comp))
            - w_dist * math.sqrt(d_min_sq)
        )

        best_local = -1
        best_cell = comp[0]
        best_d = -1.0
        for ci, cj in comp:
            loc = _unknown_neighbor_count(cell_map, ci, cj)
            d_here = _dist_sq((ci, cj), start_ij)
            if loc > best_local or (loc == best_local and d_here > best_d):
                best_local = loc
                best_cell = (ci, cj)
                best_d = d_here

        scored.append((score, best_cell))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [c for _, c in scored]


def frontier_goal_candidates_ordered(
    cell_map: np.ndarray,
    start_ij: tuple[int, int],
) -> list[tuple[int, int]]:
    """
    Zwraca listę reprezentatywnych celów (wiersz, kolumna), jeden na klaster,
    posortowane po minimalnej odległości euklidesowej klastra od start_ij.
    Cel = komórka frontier z klastra najbliższa startowi (punkt wejścia do A*).
    """
    fr = frontier_mask(cell_map)
    if not np.any(fr):
        return []
    clusters = _cluster_frontiers(fr)
    scored: list[tuple[float, tuple[int, int]]] = []
    for comp in clusters:
        best_cell = min(comp, key=lambda c: _dist_sq(c, start_ij))
        d_min = min(_dist_sq(c, start_ij) for c in comp)
        scored.append((d_min, best_cell))
    scored.sort(key=lambda x: x[0])
    return [c for _, c in scored]
