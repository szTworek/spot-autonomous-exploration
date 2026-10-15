"""Testy trybów EXPLORE / VERIFY / FOUND (services/autonomous_exploration/search_mode.py).

Uruchomienie (z backend/): python -m unittest discover -s tests
"""

from __future__ import annotations

import unittest

import numpy as np

from services.autonomous_exploration.cell_constants import FREE, OCCUPIED
from services.autonomous_exploration.search_goals import path_costs
from services.autonomous_exploration.search_mode import EXPLORE, FOUND, VERIFY, SearchModeMachine

SIZE = 60
RES = 0.1
TARGET = (30, 30)


def _probability(value: float) -> np.ndarray:
    p = np.full((SIZE, SIZE), 0.01)
    p[TARGET[0] - 1:TARGET[0] + 2, TARGET[1] - 1:TARGET[1] + 2] = value
    return p


def _hits(*positions) -> dict[int, set]:
    return {TARGET[0] * SIZE + TARGET[1]: set(positions)}


class SearchModeTest(unittest.TestCase):
    def setUp(self):
        self.machine = SearchModeMachine((SIZE, SIZE), RES)

    def test_nothing_suspicious_stays_in_explore(self):
        update = self.machine.update(0.0, np.full((SIZE, SIZE), 0.01), {})
        self.assertEqual(update.mode, EXPLORE)
        self.assertFalse(update.changed)

    def test_suspect_cluster_starts_verify_once(self):
        first = self.machine.update(0.0, _probability(0.6), {})
        self.assertEqual(first.mode, VERIFY)
        self.assertTrue(first.changed)
        np.testing.assert_allclose(first.target_ij, (TARGET[0] + 0.5, TARGET[1] + 0.5))
        self.assertFalse(self.machine.update(1.0, _probability(0.7), {}).changed)

    def test_found_needs_hits_from_two_positions(self):
        self.assertEqual(self.machine.update(0.0, _probability(0.97), _hits((0, 0))).mode, VERIFY)
        found = self.machine.update(1.0, _probability(0.97), _hits((0, 0), (1, 0)))
        self.assertEqual(found.mode, FOUND)
        self.assertAlmostEqual(found.probability, 0.97)

    def test_rejected_by_evidence_goes_back_to_explore(self):
        self.machine.update(0.0, _probability(0.6), {})
        update = self.machine.update(1.0, _probability(0.2), {})
        self.assertEqual(update.mode, EXPLORE)
        self.assertTrue(update.changed)

    def test_cluster_is_ignored_after_max_views_but_can_still_be_found(self):
        self.machine.update(0.0, _probability(0.6), {})
        for k in range(3):
            self.machine.viewpoint_done((10 + 10 * k, 10), t=1.0)
        self.assertEqual(self.machine.update(2.0, _probability(0.6), {}).mode, EXPLORE)
        self.assertEqual(self.machine.update(2.0 + 61.0, _probability(0.6), {}).mode, VERIFY)  # ignorowanie wygasa
        machine = SearchModeMachine((SIZE, SIZE), RES)
        machine.update(0.0, _probability(0.6), {})
        machine.give_up(t=0.0)
        self.assertEqual(machine.update(1.0, _probability(0.97), _hits((0, 0), (1, 0))).mode, FOUND)

    def test_verify_viewpoint_has_line_of_sight_and_avoids_visited_spots(self):
        cell_map = np.full((SIZE, SIZE), FREE, dtype=np.uint8)
        cell_map[:, 20] = OCCUPIED  # ściana na lewo od celu; robot zaczyna po jej lewej stronie
        cell_map[50:, 20] = FREE  # przejście na dole
        walkable = cell_map == FREE
        costs = path_costs(walkable, (30, 5))
        self.machine.update(0.0, _probability(0.6), {})
        first = self.machine.verify_viewpoint(cell_map, costs)
        self.assertIsNotNone(first)
        self.assertGreater(first[1], 20)  # zza ściany celu nie widać
        distance = np.hypot(first[0] + 0.5 - 30.5, first[1] + 0.5 - 30.5) * RES
        self.assertTrue(0.6 <= distance <= 2.0, distance)
        self.machine.viewpoint_done(first, t=1.0)
        second = self.machine.verify_viewpoint(cell_map, costs)
        self.assertGreater(np.hypot(second[0] - first[0], second[1] - first[1]) * RES, 0.7)


if __name__ == "__main__":
    unittest.main()
