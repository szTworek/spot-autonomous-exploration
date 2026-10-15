"""Testy szybszego podglądu: wątek podglądu (same JPEG-i), strumień MJPEG i pobieranie z wyprzedzeniem."""

from __future__ import annotations

import concurrent.futures
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import main
import routers.object_model as object_model_router
from services.autonomous_exploration.manager import manager
from services.camera_mapping.preview import CameraPreview
from services.camera_mapping.worker import CameraMappingConfig, CameraMappingWorker
from services.object_probability.workbench import ObjectModelWorkbench

from test_camera_projection import GRID, MAX_D, MIN_D, FakeImageClient, FakeRobotStateClient, _occupancy, _spot_responses


class AsyncFakeImageClient(FakeImageClient):
    """Atrapa z get_image_async (jak ImageClient) — liczy wywołania obu wersji."""

    def __init__(self, responses):
        super().__init__(responses)
        self.sync_calls = 0
        self.async_calls = 0

    def get_image(self, requests, timeout=None):
        self.sync_calls += 1
        return super().get_image(requests, timeout)

    def get_image_async(self, requests, timeout=None):
        self.async_calls += 1
        future = concurrent.futures.Future()
        future.set_result(super().get_image(requests, timeout))
        return future


class PreviewTest(unittest.TestCase):
    def test_keeps_latest_jpeg_per_camera(self):
        preview = CameraPreview(FakeImageClient(_spot_responses()), ("frontleft",), rate_hz=50.0)
        preview.start()
        try:
            deadline = time.time() + 5
            first = None
            while first is None:
                self.assertLess(time.time(), deadline)
                first = preview.latest("frontleft")
                time.sleep(0.01)
            while preview.latest("frontleft").seq == first.seq:
                self.assertLess(time.time(), deadline)
                time.sleep(0.01)
        finally:
            preview.stop()
            preview.join(timeout=5)
        self.assertTrue(first.jpeg.startswith(b"\xff\xd8"))
        self.assertIsNone(preview.latest("back"))
        self.assertFalse(preview.is_alive())


class PrefetchTest(unittest.TestCase):
    def test_next_capture_starts_during_the_current_cycle(self):
        client = AsyncFakeImageClient(_spot_responses())
        worker = CameraMappingWorker(
            client, None, FakeRobotStateClient(), GRID, _occupancy,
            CameraMappingConfig(sources=("frontleft",), min_depth=MIN_D, max_depth=MAX_D),
        )
        pending = worker._run_cycle(time.perf_counter())  # pierwszy cykl: pobranie synchroniczne
        self.assertEqual((client.sync_calls, client.async_calls), (1, 1))
        worker._run_cycle(time.perf_counter(), pending)  # drugi: używa pobrania z wyprzedzeniem
        self.assertEqual((client.sync_calls, client.async_calls), (1, 2))
        self.assertEqual(worker.get_status()["cycle"], 2)


class LiveEndpointsTest(unittest.TestCase):
    def setUp(self):
        self.preview = CameraPreview(FakeImageClient(_spot_responses()), ("frontleft",))
        self.preview._store(_spot_responses())  # jedna klatka, bez uruchamiania wątku
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            mock.patch.object(manager, "get_camera_preview", return_value=self.preview),
            mock.patch.object(object_model_router, "workbench",
                              ObjectModelWorkbench(Path(self.tmp.name), Path(self.tmp.name) / "m.pkl")),
        ]
        for patch in self.patches:
            patch.start()
        self.client = TestClient(main.app)

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.tmp.cleanup()

    def test_mjpeg_stream_sends_the_frame(self):
        # Wątek podglądu nie działa, więc strumień wysyła ostatnią klatkę i się kończy.
        r = self.client.get("/exploration/camera/frontleft/live.mjpg")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-type"].startswith("multipart/x-mixed-replace"))
        jpeg = self.preview.latest("frontleft").jpeg
        self.assertIn(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpeg)).encode(), r.content)
        self.assertIn(jpeg, r.content)
        self.assertEqual(self.client.get("/exploration/camera/back/live.mjpg").status_code, 404)

    def test_save_as_reference_uses_the_live_frame(self):
        r = self.client.post("/object-model/api/capture", json={"source": "frontleft"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["name"].startswith("spot_frontleft_"))


if __name__ == "__main__":
    unittest.main()
