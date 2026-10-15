"""Testy panelu /debug, warsztatu modelu obiektu (/object-model) i podmiany modelu w wątku kamer.

Bez GPU i bez robota: zadania z DINOv2/SAM (propose/build) nie są tu wywoływane.
"""

from __future__ import annotations

import io
import logging
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

import main
import routers.object_model as object_model_router
from services.autonomous_exploration.cell_constants import FREE, OCCUPIED, make_empty_map
from services.autonomous_exploration.manager import manager
from services.autonomous_exploration.snapshot import MapSnapshot
from services.camera_mapping.projection import GridSpec
from services.camera_mapping.worker import CameraMappingConfig, CameraMappingState, CameraMappingWorker
from services.debug_log import RingBufferHandler
from services.object_probability.references import ReferenceStore
from services.object_probability.workbench import ObjectModelWorkbench, WorkbenchBusyError

from test_camera_projection import GRID, FakeImageClient, FakeRobotStateClient, _occupancy, _spot_responses


def _jpeg(colour, size=(64, 48)) -> bytes:
    buffer = io.BytesIO()
    image = Image.new("RGB", size, colour)
    image.paste((255 - colour[0], 128, 30), (10, 10, 30, 30))  # różne miniatury dla różnych kolorów
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


class ReferenceStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ReferenceStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_detects_duplicates_and_sanitises_names(self):
        name, duplicate = self.store.add_bytes(_jpeg((200, 0, 0)), "my photo!.png")
        self.assertEqual((name, duplicate), ("my_photo.jpg", False))
        self.assertEqual(self.store.add_bytes(_jpeg((200, 0, 0)), "again.jpg"), ("my_photo.jpg", True))
        name2, _ = self.store.add_bytes(_jpeg((0, 0, 200)), "my photo!.png")
        self.assertEqual(name2, "my_photo_2.jpg")
        with self.assertRaises(ValueError):
            self.store.add_bytes(b"not an image", "x.jpg")
        with self.assertRaises(KeyError):
            self.store.image_path("../../etc/passwd")

    def test_mask_states_and_delete(self):
        name, _ = self.store.add_bytes(_jpeg((10, 200, 10)), "a.jpg")
        self.assertEqual(self.store.state()[0]["source"], None)
        mask = np.zeros((48, 64), dtype=bool)
        mask[5:20, 5:20] = True
        self.store.write_mask(name, mask, proposal_confidence=0.4)
        state = self.store.state()[0]
        self.assertEqual((state["source"], state["check"]), ("auto", True))
        self.store.write_mask(name, mask)
        self.assertEqual(self.store.state()[0]["source"], "edited")
        saved = np.asarray(Image.open(self.store.mask_path(name))) > 127
        np.testing.assert_array_equal(saved, mask)
        self.store.delete(name)
        self.assertEqual(self.store.names(), [])
        self.assertFalse(self.store.mask_path(name).exists())


class WorkbenchTest(unittest.TestCase):
    def test_only_one_job_at_a_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            workbench = ObjectModelWorkbench(Path(tmp), Path(tmp) / "model.pkl")
            with workbench._exclusive():
                self.assertTrue(workbench.state()["busy"])
                with self.assertRaises(WorkbenchBusyError):
                    with workbench._exclusive():
                        pass
            self.assertFalse(workbench.state()["busy"])

    def test_propose_needs_two_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            workbench = ObjectModelWorkbench(Path(tmp), Path(tmp) / "model.pkl")
            with self.assertRaises(ValueError):
                workbench.propose()


class LogBufferTest(unittest.TestCase):
    def test_records_and_since(self):
        handler = RingBufferHandler(capacity=3)
        logger = logging.getLogger("test.debug_log")
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            for i in range(5):
                logger.info("message %d", i)
        finally:
            logger.removeHandler(handler)
        records = handler.since(0)
        self.assertEqual([r["message"] for r in records], ["message 2", "message 3", "message 4"])
        self.assertEqual(handler.since(records[-1]["id"]), [])


class WorkerReloadTest(unittest.TestCase):
    def test_reload_request_is_handled_by_the_worker_thread(self):
        worker = CameraMappingWorker(
            FakeImageClient(_spot_responses()),
            None,
            FakeRobotStateClient(),
            GRID,
            _occupancy,
            CameraMappingConfig(sources=("frontleft",), period=0.05, object_model_path="missing/model.pkl"),
        )
        worker.start()
        try:
            deadline = time.time() + 10
            while "Brak pliku" not in str(worker.get_status()["object_probability"]["error"]):
                self.assertLess(time.time(), deadline)
                time.sleep(0.02)
            worker._probability_status["error"] = None
            worker.reload_probability_model()
            while worker.get_status()["object_probability"]["error"] is None:
                self.assertLess(time.time(), deadline)
                time.sleep(0.02)
        finally:
            worker.stop()
            worker.join(timeout=5)


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workbench = ObjectModelWorkbench(Path(self.tmp.name), Path(self.tmp.name) / "model.pkl")
        self.patches = [
            mock.patch.object(object_model_router, "workbench", self.workbench),
            mock.patch.object(manager, "get_camera_worker", return_value=None),
        ]
        for patch in self.patches:
            patch.start()
        self.client = TestClient(main.app)

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.tmp.cleanup()

    def test_pages_and_debug_endpoints(self):
        self.assertEqual(self.client.get("/", follow_redirects=False).headers["location"], "/debug")
        self.assertIn("Spot backend", self.client.get("/debug").text)
        self.assertEqual(self.client.get("/object-model", follow_redirects=False).headers["location"], "/debug#object-model")
        self.assertIn("Reference photos", self.client.get("/debug").text)
        script = self.client.get("/static/object_model.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn("references-changed", script.text)
        self.assertEqual(self.client.get("/exploration/camera/view", follow_redirects=False).headers["location"], "/debug")
        self.assertIn("records", self.client.get("/debug/logs").json())
        info = self.client.get("/debug/info").json()
        self.assertIn("session", info)
        self.assertIsNone(info["camera"])

    def test_reference_upload_flow(self):
        r = self.client.post("/object-model/api/upload?name=pack.jpg", content=_jpeg((200, 50, 50)))
        self.assertEqual(r.json(), {"name": "pack.jpg", "duplicate": False})
        state = self.client.get("/object-model/api/state").json()
        self.assertEqual([i["name"] for i in state["images"]], ["pack.jpg"])
        self.assertEqual(state["spot_cameras"], [])
        self.assertEqual(self.client.get("/object-model/references/pack.jpg").status_code, 200)
        self.assertEqual(self.client.get("/object-model/masks/pack.jpg").status_code, 404)
        self.assertEqual(self.client.get("/object-model/references/nope.jpg").status_code, 404)
        self.assertEqual(self.client.post("/object-model/api/propose", json={}).status_code, 400)  # < 2 zdjęć
        self.assertEqual(self.client.post("/object-model/api/upload?name=x.jpg", content=b"nope").status_code, 400)
        self.assertEqual(self.client.delete("/object-model/api/images/pack.jpg").json(), {"ok": True})

    def test_capture_needs_running_camera_thread(self):
        self.assertEqual(self.client.post("/object-model/api/capture", json={"source": "frontleft"}).status_code, 409)

    def test_slam_map_png(self):
        with mock.patch.object(manager, "get_latest_snapshot", return_value=None):
            self.assertEqual(self.client.get("/exploration/map.png").status_code, 409)
        cells = make_empty_map(5.0, 0.1)
        cells[40:60, 40:60] = FREE
        cells[40:60, 60] = OCCUPIED
        snapshot = MapSnapshot(
            iteration=3, status="running", resolution=0.1, half_extent=5.0, origin_xy=(0.0, 0.0),
            robot={"x": 0.0, "y": 0.0, "yaw": 0.5}, trajectory=[[0, 0], [0.5, 0.2]], path=[[0, 0], [0.8, 0.8]],
            goal=[0.8, 0.8], cells=cells,
        )
        with mock.patch.object(manager, "get_latest_snapshot", return_value=snapshot):
            for layer in ("occupancy", "colour", "probability", "belief"):
                r = self.client.get(f"/exploration/map.png?layer={layer}&mark_row=50&mark_col=50")
                self.assertEqual(r.status_code, 200, layer)
                self.assertTrue(r.content.startswith(b"\x89PNG"))

    def test_side_by_side_maps_share_framing(self):
        """Warstwa kamer widzi dalej niż siatka zajętości — obie mapy i tak mają ten sam kadr."""
        cells = make_empty_map(5.0, 0.1)
        cells[45:55, 45:55] = FREE
        snapshot = MapSnapshot(
            iteration=3, status="running", resolution=0.1, half_extent=5.0, origin_xy=(0.0, 0.0),
            robot={"x": 0.0, "y": 0.0, "yaw": 0.0}, cells=cells,
        )
        grid = GridSpec(0.0, 0.0, 5.0, 0.1)
        observed = np.zeros((grid.size, grid.size), dtype=bool)
        observed[20:80, 30:90] = True  # kamery sięgają dalej niż znana część siatki
        probability = np.where(observed, 0.2, 0.0).astype(np.float32)
        state = CameraMappingState(
            cycle=1, wall_time=0.0, grid=grid, projections={},
            colour=np.zeros((grid.size, grid.size, 3), dtype=np.uint8), observed=observed,
            cell_map=cells, floor_z=0.0, robot_xy=(0.0, 0.0), match=None,
            probability=probability, probability_observed=observed,
        )
        worker = mock.Mock()
        worker.get_state.return_value = state
        with mock.patch.object(manager, "get_latest_snapshot", return_value=snapshot), \
                mock.patch.object(manager, "get_camera_worker", return_value=worker):
            sizes = {
                layer: Image.open(io.BytesIO(self.client.get(f"/exploration/map.png?layer={layer}").content)).size
                for layer in ("occupancy", "probability", "colour", "belief")
            }
        self.assertEqual(len(set(sizes.values())), 1, sizes)


if __name__ == "__main__":
    unittest.main()
