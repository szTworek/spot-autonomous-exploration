"""Testy wyboru celu sterowanego mapą przeszukania (services/autonomous_exploration/search_goals.py).

Mapy: 0.1 m/komórkę. Korytarz na dole, nad nim dwa pokoje z drzwiami — scenariusze z planu (faza 3).
Uruchomienie (z backend/): python -m unittest discover -s tests
"""

from __future__ import annotations

import math
import unittest

import numpy as np

from services.autonomous_exploration.cell_constants import FREE, OCCUPIED, UNKNOWN
from services.autonomous_exploration.search_goals import (
    GoalSearchConfig,
    cast_rays,
    choose_goal,
    path_costs,
)

RES = 0.1
SIZE = 80
START = (10, 10)  # (wiersz, kolumna) w korytarzu


def _two_rooms(room_state: int = FREE) -> np.ndarray:
    """Korytarz (wiersze 2-19) + pokój lewy (kolumny 2-37) i prawy (42-77) nad ścianą w wierszu 20."""
    cell_map = np.full((SIZE, SIZE), FREE, dtype=np.uint8)
    cell_map[0:2, :] = cell_map[-2:, :] = OCCUPIED
    cell_map[:, 0:2] = cell_map[:, -2:] = OCCUPIED
    cell_map[20:22, :] = OCCUPIED
    cell_map[22:, 38:42] = OCCUPIED
    cell_map[20:22, 15:25] = FREE  # drzwi do lewego pokoju
    cell_map[20:22, 55:65] = FREE  # drzwi do prawego pokoju
    rooms = np.zeros_like(cell_map, dtype=bool)
    rooms[22:-2, 2:38] = rooms[22:-2, 42:-2] = True
    cell_map[rooms] = room_state
    return cell_map


def _walkable(cell_map: np.ndarray) -> np.ndarray:
    return cell_map == FREE


def _in_room(goal, left: bool) -> bool:
    return goal[0] >= 22 and (goal[1] < 38 if left else goal[1] > 41)


class PathCostsTest(unittest.TestCase):
    def test_costs_and_path_on_open_grid(self):
        walkable = np.ones((20, 20), dtype=bool)
        costs = path_costs(walkable, (0, 0))
        self.assertAlmostEqual(costs.cost[0, 10], 10.0)
        self.assertAlmostEqual(costs.cost[10, 10], 10 * math.sqrt(2))
        path = costs.path_to((5, 7))
        self.assertEqual(path[0], (0, 0))
        self.assertEqual(path[-1], (5, 7))

    def test_walls_make_cells_unreachable(self):
        walkable = np.ones((10, 10), dtype=bool)
        walkable[:, 5] = False
        costs = path_costs(walkable, (0, 0))
        self.assertFalse(costs.reachable((0, 9)))
        self.assertEqual(costs.path_to((0, 9)), [])


class CastRaysTest(unittest.TestCase):
    def test_ray_stops_at_first_obstacle_and_includes_it(self):
        blocking = np.zeros((10, 20), dtype=bool)
        blocking[:, 8] = True
        rows, cols, valid = cast_rays(blocking, np.array([[2.5, 5.5]]), np.array([0.0]), max_range_cells=15)
        seen = set(cols[valid].tolist())
        self.assertIn(8, seen)
        self.assertFalse(any(c > 8 for c in seen))


class ChooseGoalTest(unittest.TestCase):
    config = GoalSearchConfig()

    def test_unknown_rooms_attract_both_frontier_and_belief_strategies(self):
        cell_map = _two_rooms(room_state=UNKNOWN)
        for beta in (0.0, 1.0):
            choice = choose_goal(cell_map, np.ones(cell_map.shape), _walkable(cell_map), START, RES,
                                 GoalSearchConfig(beta=beta))
            self.assertFalse(choice.exhausted, beta)
            self.assertIsNotNone(choice.goal)
            self.assertEqual(choice.path[0], START)
            self.assertEqual(choice.path[-1], choice.goal)

    def test_glimpsed_but_unsearched_room_only_belief_goes_in(self):
        cell_map = _two_rooms(room_state=FREE)  # Local Grid widział pokoje z korytarza — brak frontierów
        weights = np.ones(cell_map.shape)
        weights[2:20, :] = math.exp(-4.0)  # korytarz przeszukany kamerami, pokoje nie
        weights[22:, 42:] = math.exp(-4.0)  # prawy pokój też przeszukany
        frontier = choose_goal(cell_map, weights, _walkable(cell_map), START, RES, GoalSearchConfig(beta=0.0))
        self.assertTrue(frontier.exhausted)
        belief = choose_goal(cell_map, weights, _walkable(cell_map), START, RES, GoalSearchConfig(beta=1.0))
        self.assertFalse(belief.exhausted)
        self.assertTrue(_in_room(belief.goal, left=True), belief.goal)

    def test_weak_cue_decides_between_equal_rooms(self):
        cell_map = _two_rooms(room_state=FREE)
        weights = np.ones(cell_map.shape)
        weights[2:20, :] = math.exp(-4.0)
        middle = (10, 40)  # w połowie drogi między drzwiami — pokoje są symetryczne
        plain = choose_goal(cell_map, weights, _walkable(cell_map), middle, RES, GoalSearchConfig(beta=1.0))
        cue_left = not _in_room(plain.goal, left=True)  # ślad dajemy do pokoju, którego robot NIE wybrał
        rows, cols = (slice(50, 54), slice(16, 20)) if cue_left else (slice(50, 54), slice(60, 64))
        weights[rows, cols] = math.exp(2.0)  # słaby ślad obiektu (L = +2 na 16 komórkach)
        choice = choose_goal(cell_map, weights, _walkable(cell_map), middle, RES, GoalSearchConfig(beta=1.0))
        self.assertTrue(_in_room(choice.goal, left=cue_left), (plain.goal, choice.goal))

    def test_searched_map_is_exhausted(self):
        cell_map = _two_rooms(room_state=FREE)
        weights = np.full(cell_map.shape, math.exp(-4.0))
        choice = choose_goal(cell_map, weights, _walkable(cell_map), START, RES, GoalSearchConfig(beta=1.0))
        self.assertTrue(choice.exhausted)
        self.assertIsNone(choice.goal)

    def test_hysteresis_keeps_current_goal_when_almost_as_good(self):
        cell_map = _two_rooms(room_state=UNKNOWN)
        first = choose_goal(cell_map, None, _walkable(cell_map), START, RES, self.config)
        others = [tuple(c) for c, u in zip(first.candidates, first.utilities)
                  if tuple(c) != first.goal and u >= 0.85 * first.utilities.max()]
        self.assertTrue(others, "potrzebny drugi prawie równie dobry kandydat")
        again = choose_goal(cell_map, None, _walkable(cell_map), START, RES, self.config, current_goal=others[0])
        self.assertTrue(again.kept_current)
        self.assertEqual(again.goal, others[0])

    def test_without_belief_falls_back_to_geometric_gain(self):
        cell_map = _two_rooms(room_state=FREE)
        choice = choose_goal(cell_map, None, _walkable(cell_map), START, RES, GoalSearchConfig(beta=1.0))
        self.assertTrue(choice.exhausted)  # beta=0: brak frontierów


if __name__ == "__main__":
    unittest.main()
