"""Wybór celu sterowany mapą prawdopodobieństwa: punkty widokowe oceniane szansą wykrycia na sekundę.

Kandydaci g: reprezentanci klastrów frontier + kratka osiągalnych komórek (co ~0.8 m) — kratka
pokrywa obszar "zbadany, ale nieprzeszukany" (Local Grid widział go z 4 m, kamery nie z bliska).

    G_bel(g) = sum_{c in V(g)} w(c) * P_d(r) / 2        w(c) = prior(c) exp(L(c))  (search_belief.py)
    G_geo(g) = |{c in V(g): c = UNKNOWN}|                 klasyczny zysk frontierowy (González-Baños)
    U(g)     = ((1-beta) G_geo/max + beta G_bel/max) / (dlugosc_sciezki/v_max + t_look)

V(g) to komórki w zasięgu r_max widoczne promieniami po znanej mapie (OCCUPIED zatrzymuje promień
i jest wliczany, UNKNOWN jest przezroczysty). 1/2 = średnia cos^2 po FOV — pięć kamer Spota widzi
prawie 360°, więc orientacja w punkcie jest pomijana. Długości ścieżek do wszystkich kandydatów daje
jeden Dijkstra (scipy). Wzory i porównanie z obecnym rankingiem frontierów:
poc_ml/frontier_probability_tradeoff_poc.ipynb (sekcje 6, 13).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Optional

import numpy as np
from scipy import ndimage
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

from .cell_constants import OCCUPIED, UNKNOWN
from .frontiers import frontier_mask

_NEIGHBOURS = ((0, 1, 1.0), (1, 0, 1.0), (1, 1, math.sqrt(2.0)), (1, -1, math.sqrt(2.0)))


@dataclass(frozen=True)
class GoalSearchConfig:
    beta: float = 1.0  # 0 = zysk geometryczny (frontiery), 1 = zysk z mapy przeszukania
    v_max: float = 0.35  # [m/s]
    t_look: float = 2.0  # [s] stała w mianowniku użyteczności (bliskie cele nie dostają nieskończonej wartości)
    p_d_max: float = 0.7  # jak DetectorModel
    r_good: float = 1.8  # [m]
    r_max: float = 3.5  # [m]
    lattice_m: float = 0.8
    min_goal_dist_m: float = 0.6
    min_geo_cells: int = 25  # mniej nieznanych komórek w widoku = kieszeń za meblem, nie warto jechać
    min_bel_fraction: float = 0.05  # zysk < 5 % w pełni nieznanego widoku = nie ma już czego szukać
    max_candidates: int = 300
    ray_step_deg: float = 4.0
    hysteresis: float = 0.8  # obecny cel zostaje, dopóki jest wart >= 80 % najlepszego


@dataclass
class PathCosts:
    """Wynik jednego Dijkstry od robota: koszt [komórki] do każdej komórki, inf = nieosiągalna."""

    cost: np.ndarray
    pred: np.ndarray
    index: np.ndarray
    nodes: np.ndarray

    def reachable(self, ij: tuple[int, int]) -> bool:
        return bool(np.isfinite(self.cost[ij]))

    def path_to(self, goal_ij: tuple[int, int]) -> list[tuple[int, int]]:
        node = int(self.index[goal_ij])
        if node < 0 or not np.isfinite(self.cost[goal_ij]):
            return []
        out = []
        width = self.cost.shape[1]
        while node >= 0:
            flat = int(self.nodes[node])
            out.append((flat // width, flat % width))
            node = int(self.pred[node])
        return out[::-1]


@dataclass
class GoalChoice:
    goal: Optional[tuple[int, int]]
    path: list[tuple[int, int]]
    exhausted: bool
    candidates: np.ndarray = field(default_factory=lambda: np.zeros((0, 2), np.int64))
    utilities: np.ndarray = field(default_factory=lambda: np.zeros(0))
    g_bel: np.ndarray = field(default_factory=lambda: np.zeros(0))
    g_geo: np.ndarray = field(default_factory=lambda: np.zeros(0))
    kept_current: bool = False


def path_costs(walkable: np.ndarray, start_ij: tuple[int, int]) -> PathCosts:
    """8-sąsiedztwo, koszt 1 / sqrt(2) jak w planner.astar; start musi być przejezdny."""
    height, width = walkable.shape
    index = np.full(walkable.shape, -1, dtype=np.int64)
    nodes = np.flatnonzero(walkable)
    index.reshape(-1)[nodes] = np.arange(nodes.size)
    if index[start_ij] < 0:
        return PathCosts(np.full(walkable.shape, np.inf), np.zeros(0, np.int64), index, nodes)
    src, dst, weights = [], [], []
    for dr, dc, step in _NEIGHBOURS:
        r0, r1, c0, c1 = max(0, -dr), height - max(0, dr), max(0, -dc), width - max(0, dc)
        rr, cc = np.nonzero(walkable[r0:r1, c0:c1] & walkable[r0 + dr:r1 + dr, c0 + dc:c1 + dc])
        src.append(index[rr + r0, cc + c0])
        dst.append(index[rr + r0 + dr, cc + c0 + dc])
        weights.append(np.full(rr.size, step))
    graph = csr_matrix(
        (np.concatenate(weights), (np.concatenate(src), np.concatenate(dst))), shape=(nodes.size, nodes.size)
    )
    dist, pred = dijkstra(graph, directed=False, indices=int(index[start_ij]), return_predecessors=True)
    cost = np.full(walkable.shape, np.inf)
    cost.reshape(-1)[nodes] = dist
    return PathCosts(cost, pred, index, nodes)


def cast_rays(
    blocking: np.ndarray,
    origins_xy: np.ndarray,
    angles: np.ndarray,
    max_range_cells: float,
    step_cells: float = 0.5,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Promienie po siatce w jednostkach komórek (x = kolumna, y = wiersz, środek komórki = +0.5).

    Zwraca (rows, cols, valid) o kształcie (K, R, S); promień jest ważny do pierwszej komórki
    blokującej włącznie i kończy się na brzegu mapy.
    """
    origins_xy = np.atleast_2d(np.asarray(origins_xy, dtype=np.float64))
    steps = np.arange(1, int(max_range_cells / step_cells) + 1) * step_cells
    x = origins_xy[:, 0, None, None] + np.cos(angles)[None, :, None] * steps
    y = origins_xy[:, 1, None, None] + np.sin(angles)[None, :, None] * steps
    height, width = blocking.shape
    cols = np.floor(x).astype(np.int64)
    rows = np.floor(y).astype(np.int64)
    inside = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
    rows = np.clip(rows, 0, height - 1)
    cols = np.clip(cols, 0, width - 1)
    blocked = blocking[rows, cols] & inside
    valid = inside & ((np.cumsum(blocked, axis=-1) - blocked) == 0) & np.cumprod(inside, axis=-1).astype(bool)
    return rows, cols, valid


def _nearest_reachable(costs: PathCosts, ij: tuple[int, int], radius: int = 10) -> Optional[tuple[int, int]]:
    i, j = ij
    i0, j0 = max(i - radius, 0), max(j - radius, 0)
    window = np.isfinite(costs.cost[i0:i + radius + 1, j0:j + radius + 1])
    if not window.any():
        return None
    rr, cc = np.nonzero(window)
    k = int(np.argmin((rr + i0 - i) ** 2 + (cc + j0 - j) ** 2))
    return int(rr[k] + i0), int(cc[k] + j0)


def candidate_viewpoints(
    cell_map: np.ndarray,
    costs: PathCosts,
    start_ij: tuple[int, int],
    resolution: float,
    config: GoalSearchConfig,
) -> np.ndarray:
    """(K, 2) komórek-kandydatów: najbliższa osiągalna komórka środka każdego klastra frontier
    (min. 3 komórki) + osiągalna kratka co lattice_m; bez komórek bliżej niż min_goal_dist_m."""
    reachable = np.isfinite(costs.cost)
    frontier_cells: set[tuple[int, int]] = set()
    labels, _ = ndimage.label(frontier_mask(cell_map))
    for k, box in enumerate(ndimage.find_objects(labels), start=1):
        if box is None:
            continue
        rr, cc = np.nonzero(labels[box] == k)
        if rr.size < 3:
            continue
        ij = _nearest_reachable(costs, (int(rr.mean()) + box[0].start, int(cc.mean()) + box[1].start))
        if ij is not None:
            frontier_cells.add(ij)

    step = max(1, int(round(config.lattice_m / resolution)))
    lattice = np.zeros_like(reachable)
    lattice[step // 2::step, step // 2::step] = True
    lattice_cells = {(int(i), int(j)) for i, j in zip(*np.nonzero(reachable & lattice))} - frontier_cells

    min_dist = config.min_goal_dist_m / resolution

    def far_enough(cells: set[tuple[int, int]]) -> list[tuple[int, int]]:
        return [c for c in cells if math.hypot(c[0] - start_ij[0], c[1] - start_ij[1]) >= min_dist]

    frontier_list = far_enough(frontier_cells)
    lattice_list = sorted(far_enough(lattice_cells), key=lambda c: costs.cost[c])
    chosen = frontier_list + lattice_list[: max(0, config.max_candidates - len(frontier_list))]
    return np.array(sorted(chosen), dtype=np.int64).reshape(-1, 2)


def viewpoint_gains(
    cell_map: np.ndarray,
    weights: np.ndarray,
    candidates: np.ndarray,
    resolution: float,
    config: GoalSearchConfig,
) -> tuple[np.ndarray, np.ndarray]:
    """(G_bel, G_geo) dla każdego kandydata — wektorowo, unikalne komórki na kandydata."""
    k_count = len(candidates)
    if k_count == 0:
        return np.zeros(0), np.zeros(0)
    height, width = cell_map.shape
    origins = np.stack([candidates[:, 1] + 0.5, candidates[:, 0] + 0.5], axis=1)
    angles = np.radians(np.arange(0.0, 360.0, config.ray_step_deg))
    rows, cols, valid = cast_rays(cell_map == OCCUPIED, origins, angles, config.r_max / resolution, step_cells=0.7)
    key = np.unique((np.arange(k_count)[:, None, None] * (height * width) + rows * width + cols)[valid])
    k, cell = key // (height * width), key % (height * width)
    r_m = np.hypot(cell // width + 0.5 - origins[k, 1], cell % width + 0.5 - origins[k, 0]) * resolution
    p_d = config.p_d_max * np.clip((config.r_max - r_m) / (config.r_max - config.r_good), 0.0, 1.0) * 0.5
    g_bel = np.bincount(k, weights=weights.reshape(-1)[cell] * p_d, minlength=k_count)
    g_geo = np.bincount(k, weights=(cell_map.reshape(-1)[cell] == UNKNOWN).astype(np.float64), minlength=k_count)
    return g_bel, g_geo


def full_view_gain(resolution: float, config: GoalSearchConfig) -> float:
    """G_bel punktu, z którego wszystko w zasięgu jest nieznane (w = 1) — skala progu "wyczerpania"."""
    r = np.arange(resolution / 2, config.r_max, resolution)
    mean_pd = config.p_d_max * 0.5 * float(np.mean(np.clip((config.r_max - r) / (config.r_max - config.r_good), 0, 1)))
    return mean_pd * math.pi * config.r_max**2 / resolution**2


def utility(g_bel: np.ndarray, g_geo: np.ndarray, path_len_m: np.ndarray, config: GoalSearchConfig) -> np.ndarray:
    norm_bel = g_bel / g_bel.max() if g_bel.size and g_bel.max() > 0 else g_bel
    norm_geo = g_geo / g_geo.max() if g_geo.size and g_geo.max() > 0 else g_geo
    gain = (1.0 - config.beta) * norm_geo + config.beta * norm_bel
    return gain / (path_len_m / config.v_max + config.t_look)


def choose_goal(
    cell_map: np.ndarray,
    weights: Optional[np.ndarray],
    walkable: np.ndarray,
    start_ij: tuple[int, int],
    resolution: float,
    config: GoalSearchConfig,
    current_goal: Optional[tuple[int, int]] = None,
) -> GoalChoice:
    """Najlepszy punkt widokowy i ścieżka do niego. weights=None (brak mapy przeszukania, np. model
    jeszcze się ładuje) -> czysto geometrycznie (beta = 0). current_goal włącza histerezę."""
    if weights is None and config.beta > 0:
        config = replace(config, beta=0.0)
        weights = np.ones(cell_map.shape)
    walkable = walkable.copy()
    walkable[start_ij] = True
    costs = path_costs(walkable, start_ij)
    candidates = candidate_viewpoints(cell_map, costs, start_ij, resolution, config)
    keep = current_goal is not None and costs.reachable(current_goal)
    if keep:
        candidates = np.vstack([candidates, np.array(current_goal, dtype=np.int64)[None]])
    if len(candidates) == 0:
        return GoalChoice(None, [], exhausted=True)

    g_bel, g_geo = viewpoint_gains(cell_map, weights, candidates, resolution, config)
    g_geo = np.where(g_geo >= config.min_geo_cells, g_geo, 0.0)
    live_geo = config.beta < 1.0 and g_geo.max() > 0
    live_bel = config.beta > 0.0 and g_bel.max() > config.min_bel_fraction * full_view_gain(resolution, config)
    if not (live_geo or live_bel):
        return GoalChoice(None, [], True, candidates, np.zeros(len(candidates)), g_bel, g_geo)

    utilities = utility(g_bel, g_geo, costs.cost[candidates[:, 0], candidates[:, 1]] * resolution, config)
    best = int(np.argmax(utilities))
    kept = keep and utilities[-1] >= config.hysteresis * utilities[best]
    goal = tuple(int(v) for v in (candidates[-1] if kept else candidates[best]))
    return GoalChoice(goal, costs.path_to(goal), False, candidates, utilities, g_bel, g_geo, kept)
