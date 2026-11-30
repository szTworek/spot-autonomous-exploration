"""Testy warstwy P(obiekt): bramka z histerezą, warstwa siatki i cykl wątku kamer.

Model DINOv2 jest zastąpiony atrapą (predict_pixels), więc testy nie wymagają torch.
Scena jak w test_camera_projection: "obiektem" są piksele ściany.
"""

from __future__ import annotations

import time
import unittest

import numpy as np

from services.camera_mapping.layers import ProbabilityLayer
from services.camera_mapping.render import overlay_image, probability_layer_overlay, to_png, topdown_image
from services.camera_mapping.worker import CameraMappingConfig, CameraMappingWorker
from services.object_probability.gate import gate_thresholds, hysteresis_mask

from test_camera_projection import (
    GRID,
    MAX_D,
    MIN_D,
    WALL_RGB,
    FakeImageClient,
    FakeRobotStateClient,
    _occupancy,
    _spot_responses,
)


class WallModel:
    """Atrapa modelu: P = 0.9 na pikselach ściany, 0.05 gdzie indziej."""

    device = "fake"

    def predict_pixels(self, rgb: np.ndarray) -> np.ndarray:
        wall = (np.abs(rgb.astype(int) - WALL_RGB).sum(axis=2) < 60)
        return np.where(wall, 0.9, 0.05).astype(np.float32)


class GateTest(unittest.TestCase):
    def test_hysteresis_keeps_regions_connected_to_a_seed(self):
        similarity = np.array(
            [
                [0.9, 0.6, 0.6, 0.0, 0.6],
                [0.0, 0.0, 0.6, 0.0, 0.6],
                [0.0, 0.0, 0.0, 0.0, 0.6],
            ]
        )
        mask = hysteresis_mask(similarity, high=0.8, low=0.5)
        expected = np.zeros_like(mask)
        expected[0, :3] = True  # ziarno 0.9 i łatki >= 0.5 połączone z nim
        expected[1, 2] = True
        np.testing.assert_array_equal(mask, expected)  # prawa kolumna (0.6) nie ma połączenia z ziarnem

    def test_gate_thresholds(self):
        similarity = np.array([[0.9, 0.6, 0.0, 0.6]])
        np.testing.assert_allclose(gate_thresholds(similarity, 0.8, 0.5), [[0.5, 0.5, 0.8, 0.8]])
        np.testing.assert_allclose(gate_thresholds(similarity, 0.8, None), [[0.8, 0.8, 0.8, 0.8]])


class ProbabilityLayerTest(unittest.TestCase):
    def test_cell_takes_max_then_blends(self):
        layer = ProbabilityLayer(size=4, alpha=0.5)
        layer.update(np.array([1, 1, 2]), np.array([1, 1, 3]), np.array([0.1, 0.8, 0.3]))
        probability, observed = layer.image()
        self.assertAlmostEqual(float(probability[1, 1]), 0.8, places=6)
        self.assertAlmostEqual(float(probability[2, 3]), 0.3, places=6)
        self.assertEqual(int(observed.sum()), 2)
        layer.update(np.array([1]), np.array([1]), np.array([0.0]))  # znowu widziana, bez obiektu
        self.assertAlmostEqual(float(layer.image()[0][1, 1]), 0.4, places=6)


class WorkerProbabilityTest(unittest.TestCase):
    def setUp(self):
        self.worker = CameraMappingWorker(
            FakeImageClient(_spot_responses()),
            None,
            FakeRobotStateClient(),
            GRID,
            _occupancy,
            CameraMappingConfig(sources=("frontleft",), min_depth=MIN_D, max_depth=MAX_D),
            probability_model=WallModel(),
        )
        self.worker._run_cycle(time.perf_counter())
        self.state = self.worker.get_state()

    def test_object_pixels_land_on_object_cells(self):
        probability, observed = self.state.probability, self.state.probability_observed
        min_x, _ = GRID.min_xy
        col_x = min_x + (np.arange(GRID.size) + 0.5) * GRID.resolution
        wall_cells = observed & (np.abs(col_x - 3.5) < 0.1)[None, :]
        floor_cells = observed & (col_x < 3.2)[None, :]
        self.assertGreater(int(wall_cells.sum()), 10)
        self.assertGreaterEqual(float(probability[wall_cells].min()), 0.9 - 1e-6)
        self.assertLessEqual(float(probability[floor_cells].max()), 0.05 + 1e-6)

    def test_search_belief_rises_on_object_cells_and_falls_on_floor(self):
        log_odds, observed = self.state.search_log_odds, self.state.probability_observed
        self.assertIsNotNone(log_odds)
        min_x, _ = GRID.min_xy
        col_x = min_x + (np.arange(GRID.size) + 0.5) * GRID.resolution
        wall_cells = observed & (np.abs(col_x - 3.5) < 0.1)[None, :]
        near_floor = observed & (col_x < 2.5)[None, :]  # bliżej niż r_good od kamery (x = 1.0)
        self.assertGreater(float(log_odds[wall_cells].mean()), 0.0)
        self.assertLess(float(log_odds[near_floor].max()), 0.0)
        self.assertTrue(self.state.search_hits)  # trafienia (p = 0.9) zapisane z pozycją robota
        self.assertIn("search", self.worker.get_status())

    def test_status_and_click_report_probability(self):
        status = self.worker.get_status()
        self.assertTrue(status["object_probability"]["enabled"])
        self.assertIsNotNone(status["last_cycle"]["inference_ms"])
        self.assertAlmostEqual(status["cameras"]["frontleft"]["max_probability"], 0.9, places=3)
        wall = self.worker.project("frontleft", 160, 80)
        self.assertAlmostEqual(wall["pixel_probability"], 0.9, places=3)
        self.assertAlmostEqual(wall["cell_probability"], 0.9, places=3)
        floor = self.worker.project("frontleft", 160, 200)
        self.assertAlmostEqual(floor["cell_probability"], 0.05, places=3)

    def test_probability_images_render(self):
        overlay, weight = probability_layer_overlay(self.state.probability, self.state.probability_observed)
        topdown = to_png(topdown_image(GRID, _occupancy(), overlay, weight, {}, self.state.robot_xy))
        projection = self.state.projections["frontleft"]
        heatmap = to_png(overlay_image(projection, GRID, None, mode="probability",
                                       probability=self.state.probabilities["frontleft"]))
        self.assertTrue(topdown.startswith(b"\x89PNG") and heatmap.startswith(b"\x89PNG"))
        with self.assertRaises(ValueError):
            overlay_image(projection, GRID, None, mode="probability")

    def test_missing_model_file_disables_probability_only(self):
        worker = CameraMappingWorker(
            FakeImageClient(_spot_responses()),
            None,
            FakeRobotStateClient(),
            GRID,
            _occupancy,
            CameraMappingConfig(sources=("frontleft",), object_model_path="does/not/exist.pkl"),
        )
        worker._load_probability_model()
        worker._run_cycle(time.perf_counter())
        status = worker.get_status()
        self.assertFalse(status["object_probability"]["enabled"])
        self.assertIn("Brak pliku modelu", status["object_probability"]["error"])
        self.assertIsNone(worker.get_state().probability)
        self.assertEqual(status["cycle"], 1)


if __name__ == "__main__":
    unittest.main()
