"""Testy bayesowskiej mapy przeszukania (services/camera_mapping/search_belief.py).

Uruchomienie (z backend/): python -m unittest discover -s tests
"""

from __future__ import annotations

import math
import unittest

import numpy as np

from services.autonomous_exploration.cell_constants import FREE, OCCUPIED
from services.camera_mapping.search_belief import (
    DetectorModel,
    SearchBelief,
    detection_probability,
    log_likelihood_ratio,
    pixel_angle_ratio,
)

MODEL = DetectorModel()


def _look(belief: SearchBelief, cell: tuple[int, int], p: float, depth: float, angle: float = 0.0, robot_xy=(0.0, 0.0)):
    rows, cols = np.array([cell[0]]), np.array([cell[1]])
    return belief.update(rows, cols, np.array([p]), np.array([depth]), np.array([angle]), robot_xy)


class SensorModelTest(unittest.TestCase):
    def test_undecided_score_and_unseen_cell_carry_no_evidence(self):
        self.assertAlmostEqual(float(log_likelihood_ratio(0.5, 0.7, MODEL.p_fa)), 0.0, places=12)
        for p in (0.0, 0.3, 0.9, 1.0):
            self.assertAlmostEqual(float(log_likelihood_ratio(p, 0.0, MODEL.p_fa)), 0.0, places=12)

    def test_hit_raises_miss_lowers_and_close_looks_count_more(self):
        close, far = detection_probability(1.0, 0.0, MODEL), detection_probability(3.2, 0.0, MODEL)
        self.assertGreater(close, far)
        self.assertGreater(log_likelihood_ratio(0.95, close, MODEL.p_fa), log_likelihood_ratio(0.95, far, MODEL.p_fa) + 1.0)
        self.assertLess(log_likelihood_ratio(0.05, close, MODEL.p_fa), log_likelihood_ratio(0.05, far, MODEL.p_fa) - 0.5)
        self.assertGreater(log_likelihood_ratio(0.95, far, MODEL.p_fa), 0.0)  # trafienie z daleka nigdy nie jest dowodem przeciw

    def test_hard_scores_reduce_to_binary_likelihood_ratios(self):
        p_d = 0.7
        q1 = 1 - (1 - p_d) * (1 - MODEL.p_fa)
        self.assertAlmostEqual(float(log_likelihood_ratio(1.0, p_d, MODEL.p_fa)), math.log(q1 / MODEL.p_fa))
        self.assertAlmostEqual(float(log_likelihood_ratio(0.0, p_d, MODEL.p_fa)), math.log((1 - q1) / (1 - MODEL.p_fa)))

    def test_detection_probability_vanishes_beyond_range_and_at_image_edge(self):
        self.assertEqual(float(detection_probability(MODEL.r_max + 0.1, 0.0, MODEL)), 0.0)
        self.assertAlmostEqual(float(detection_probability(1.0, 1.0, MODEL)), 0.0, places=12)
        self.assertAlmostEqual(float(detection_probability(1.0, 0.0, MODEL)), MODEL.p_d_max)

    def test_pixel_angle_ratio(self):
        ratio = pixel_angle_ratio(np.array([320.0, 0.0, 640.0]), cx=320.0, fx=330.0, width=640)
        np.testing.assert_allclose(ratio, [0.0, 1.0, 1.0])


class SearchBeliefTest(unittest.TestCase):
    def test_repeated_close_hits_from_two_positions_confirm_the_object(self):
        belief = SearchBelief(10)
        for k in range(6):
            _look(belief, (4, 5), p=0.95, depth=1.0, robot_xy=(0.0, 0.5 * (k % 2)))
        self.assertGreater(belief.cell_probability()[4, 5], 0.95)
        self.assertEqual(len(belief.hit_positions(np.array([4 * 10 + 5]))), 2)

    def test_misses_mark_cell_as_searched_and_clamp_bounds_log_odds(self):
        belief = SearchBelief(10)
        for _ in range(20):
            _look(belief, (2, 2), p=0.02, depth=1.0)
        self.assertEqual(float(belief.log_odds[2, 2]), MODEL.l_min)
        self.assertTrue(belief.searched_mask()[2, 2])
        for _ in range(20):
            _look(belief, (3, 3), p=0.99, depth=0.8)
        self.assertEqual(float(belief.log_odds[3, 3]), MODEL.l_max)

    def test_far_misses_barely_count(self):
        belief = SearchBelief(10)
        for _ in range(5):
            _look(belief, (1, 1), p=0.05, depth=3.3)
        self.assertGreater(float(belief.log_odds[1, 1]), -0.5)

    def test_single_false_alarm_is_forgotten(self):
        belief = SearchBelief(10)
        _look(belief, (5, 5), p=0.9, depth=1.2)
        for _ in range(4):
            _look(belief, (5, 5), p=0.05, depth=1.2)
        self.assertLess(belief.cell_probability()[5, 5], MODEL.p0)

    def test_cell_uses_max_score_and_best_view_of_its_pixels(self):
        belief = SearchBelief(10)
        rows, cols = np.array([0, 0, 0]), np.array([0, 0, 0])
        belief.update(rows, cols, np.array([0.1, 0.95, 0.2]), np.array([3.4, 1.0, 1.0]), np.zeros(3))
        expected = log_likelihood_ratio(0.95, detection_probability(1.0, 0.0, MODEL), MODEL.p_fa)
        self.assertAlmostEqual(float(belief.log_odds[0, 0]), float(expected), places=5)

    def test_weights_keep_prior_for_unseen_cells(self):
        belief = SearchBelief(4)
        _look(belief, (0, 0), p=0.02, depth=1.0)
        cell_map = np.full((4, 4), FREE, dtype=np.uint8)
        cell_map[3, 3] = OCCUPIED
        w = belief.weights(cell_map)
        self.assertLess(w[0, 0], 1.0)
        self.assertEqual(w[1, 1], 1.0)
        self.assertAlmostEqual(w[3, 3], MODEL.occupied_prior)


if __name__ == "__main__":
    unittest.main()
