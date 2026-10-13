"""Testy mapowania kamer na syntetycznej scenie o znanej geometrii (bez robota).

Scena: podłoga z = 0, ściana x = 3.5 m. Kamera 0.6 m nad podłogą, patrzy wzdłuż +x,
pochylona 20° w dół. Siatka zajętości: FREE przed ścianą, OCCUPIED w pasie ±0.2 m wokół ściany
(tak jak próg obstacle_distance w silniku).

Uruchomienie (z backend/): python -m unittest discover -s tests
"""

from __future__ import annotations

import io
import math
import time
import unittest

import numpy as np
from PIL import Image

from bosdyn.api import geometry_pb2, image_pb2, ray_cast_pb2, robot_state_pb2
from bosdyn.client import math_helpers

from services.autonomous_exploration.cell_constants import FREE, OCCUPIED, UNKNOWN, robot_xy_to_ij
from services.autonomous_exploration.grid_update import update_map_from_observation
from services.camera_mapping.layers import ColourLayer, dilate, match_metric
from services.camera_mapping.projection import (
    CameraView,
    GridSpec,
    point_to_pixel,
    project_pixel,
    project_view,
)
from services.camera_mapping.render import colour_layer_overlay, overlay_image, to_png, topdown_image
from services.camera_mapping.spot_capture import responses_to_views
from services.camera_mapping.worker import CameraMappingConfig, CameraMappingWorker

H, W = 240, 320
FX = FY = 165.0
CX, CY = 160.0, 120.0
WALL_X = 3.5
FLOOR_RGB = (100, 100, 100)
WALL_RGB = (200, 30, 30)
GRID = GridSpec(origin_x=1.0, origin_y=2.0, half_extent=5.0, resolution=0.1)
MIN_D, MAX_D = 0.3, 6.0


def _camera_pose(position=(1.0, 2.0, 0.6), pitch_down_deg=20.0) -> np.ndarray:
    """odom_T_cam dla ramki optycznej (x w prawo, y w dół, z do przodu) patrzącej wzdłuż +x."""
    pitch = math.radians(pitch_down_deg)
    forward = np.array([math.cos(pitch), 0.0, -math.sin(pitch)])
    right = np.array([0.0, -1.0, 0.0])
    down = np.cross(forward, right)
    pose = np.eye(4)
    pose[:3, :3] = np.column_stack([right, down, forward])
    pose[:3, 3] = position
    return pose


ODOM_T_CAM = _camera_pose()
ODOM_T_BODY = np.eye(4)
ODOM_T_BODY[:3, 3] = (0.6, 2.0, 0.5)


def _render_scene(odom_T_cam: np.ndarray = ODOM_T_CAM) -> tuple[np.ndarray, np.ndarray]:
    """Ray tracing podłogi i ściany -> (rgb, głębia wzdłuż osi optycznej)."""
    v, u = np.mgrid[0:H, 0:W]
    dirs_cam = np.stack([(u - CX) / FX, (v - CY) / FY, np.ones_like(u, dtype=float)], axis=-1)
    dirs = dirs_cam @ odom_T_cam[:3, :3].T  # z_cam = 1 na jednostkę t, więc głębia = t
    origin = odom_T_cam[:3, 3]
    with np.errstate(divide="ignore", invalid="ignore"):
        t_floor = np.where(dirs[..., 2] < 0, -origin[2] / dirs[..., 2], np.inf)
        t_wall = np.where(dirs[..., 0] > 0, (WALL_X - origin[0]) / dirs[..., 0], np.inf)
    depth = np.minimum(t_floor, t_wall)
    rgb = np.where((t_wall < t_floor)[..., None], WALL_RGB, FLOOR_RGB).astype(np.uint8)
    depth = np.where(np.isfinite(depth) & (depth < 10.0), depth, 0.0).astype(np.float32)
    return rgb, depth


def _view(depth: np.ndarray | None = None) -> CameraView:
    rgb, scene_depth = _render_scene()
    return CameraView(
        source="frontleft",
        rgb=rgb,
        depth_m=scene_depth if depth is None else depth,
        fx=FX,
        fy=FY,
        cx=CX,
        cy=CY,
        odom_T_cam=ODOM_T_CAM,
        odom_T_body=ODOM_T_BODY,
        acquisition_time=1000.0,
    )


def _occupancy() -> np.ndarray:
    cell_map = np.full((GRID.size, GRID.size), UNKNOWN, dtype=np.uint8)
    min_x, _ = GRID.min_xy
    col_x = min_x + (np.arange(GRID.size) + 0.5) * GRID.resolution
    cell_map[:, col_x < WALL_X - 0.2] = FREE
    cell_map[:, (col_x >= WALL_X - 0.2) & (col_x < WALL_X + 0.2)] = OCCUPIED
    return cell_map


# --- Protokoły Spota (jak z robota) ---


def _edge(snapshot, child: str, parent: str, parent_T_child: np.ndarray | None) -> None:
    edge = snapshot.child_to_parent_edge_map[child]
    edge.parent_frame_name = parent
    if parent_T_child is not None:
        edge.parent_tform_child.CopyFrom(math_helpers.SE3Pose.from_matrix(parent_T_child).to_proto())


def _spot_snapshot(snapshot, sensor: str | None = "frontleft_fisheye") -> None:
    body_T_odom = np.linalg.inv(ODOM_T_BODY)
    _edge(snapshot, "body", "", None)
    _edge(snapshot, "odom", "body", body_T_odom)
    _edge(snapshot, "gpe", "odom", np.eye(4))  # podłoga na z = 0 w odom
    if sensor:
        _edge(snapshot, sensor, "body", body_T_odom @ ODOM_T_CAM)


def _spot_responses(depth: np.ndarray | None = None) -> list[image_pb2.ImageResponse]:
    rgb, scene_depth = _render_scene()
    depth = scene_depth if depth is None else depth
    responses = []
    for name, is_depth in (("frontleft_fisheye_image", False), ("frontleft_depth_in_visual_frame", True)):
        resp = image_pb2.ImageResponse(status=image_pb2.ImageResponse.STATUS_OK)
        src = resp.source
        src.name, src.rows, src.cols = name, H, W
        src.pinhole.intrinsics.focal_length.x = FX
        src.pinhole.intrinsics.focal_length.y = FY
        src.pinhole.intrinsics.principal_point.x = CX
        src.pinhole.intrinsics.principal_point.y = CY
        shot = resp.shot
        shot.image.rows, shot.image.cols = H, W
        shot.frame_name_image_sensor = "frontleft_fisheye"
        shot.acquisition_time.FromNanoseconds(1_000_000_000_000)
        _spot_snapshot(shot.transforms_snapshot)
        if is_depth:
            src.image_type = image_pb2.ImageSource.IMAGE_TYPE_DEPTH
            src.depth_scale = 1000.0
            shot.image.format = image_pb2.Image.FORMAT_RAW
            shot.image.pixel_format = image_pb2.Image.PIXEL_FORMAT_DEPTH_U16
            shot.image.data = np.round(depth * 1000.0).astype(np.uint16).tobytes()
        else:
            src.image_type = image_pb2.ImageSource.IMAGE_TYPE_VISUAL
            buffer = io.BytesIO()
            Image.fromarray(rgb).save(buffer, format="JPEG", quality=95)
            shot.image.format = image_pb2.Image.FORMAT_JPEG
            shot.image.pixel_format = image_pb2.Image.PIXEL_FORMAT_RGB_U8
            shot.image.data = buffer.getvalue()
        responses.append(resp)
    return responses


class FakeImageClient:
    def __init__(self, responses):
        self.by_name = {r.source.name: r for r in responses}

    def get_image(self, requests, timeout=None):
        return [self.by_name[r.image_source_name] for r in requests]


class FakeRobotStateClient:
    def get_robot_state(self, timeout=None):
        state = robot_state_pb2.RobotState()
        _spot_snapshot(state.kinematic_state.transforms_snapshot, sensor=None)
        return state


class FakeRayCastClient:
    """Przecina promień z podłogą z = 0 (jak TYPE_GROUND_PLANE)."""

    def __init__(self):
        self.calls = []

    def raycast(self, origin, direction, types, min_distance=0.0, frame_name=None, timeout=None):
        self.calls.append((origin, direction, frame_name))
        resp = ray_cast_pb2.RaycastResponse(status=ray_cast_pb2.RaycastResponse.STATUS_OK, hit_frame_name=frame_name)
        if direction[2] < 0:
            t = -origin[2] / direction[2]
            hit = resp.hits.add(type=ray_cast_pb2.RayIntersection.TYPE_GROUND_PLANE, distance_meters=t)
            hit.hit_position_in_hit_frame.CopyFrom(
                geometry_pb2.Vec3(x=origin[0] + t * direction[0], y=origin[1] + t * direction[1], z=0.0)
            )
        return resp


# --- Testy ---


class GridSpecTest(unittest.TestCase):
    def test_matches_engine_helpers(self):
        rng = np.random.default_rng(0)
        origin = np.array([GRID.origin_x, GRID.origin_y])
        min_x, min_y = GRID.min_xy
        for x, y in rng.uniform((min_x + 0.01, min_y + 0.01), (min_x + 9.99, min_y + 9.99), size=(200, 2)):
            row, col, inside = GRID.xy_to_rowcol(x, y)
            self.assertTrue(inside)
            self.assertEqual((int(row), int(col)), robot_xy_to_ij(np.array([x, y]), origin, 5.0, 0.1, GRID.size))

    def test_matches_grid_update(self):
        points = np.array([[0.123, 2.456], [-3.95, -2.99], [5.94, 6.97]])
        for point in points:
            cell_map = np.zeros((GRID.size, GRID.size), dtype=np.uint8)
            update_map_from_observation(
                cell_map, point[None], np.array([True]), None, np.array([GRID.origin_x, GRID.origin_y]), 5.0, 0.1
            )
            row, col, _ = GRID.xy_to_rowcol(point[0], point[1])
            self.assertEqual(tuple(np.argwhere(cell_map == OCCUPIED)[0]), (int(row), int(col)))

    def test_outside_points_are_flagged(self):
        _, _, inside = GRID.xy_to_rowcol(np.array([-4.01, 6.0, 1.0]), np.array([2.0, 2.0, 7.0]))
        self.assertEqual(inside.tolist(), [False, False, False])


class ProjectionTest(unittest.TestCase):
    def test_floor_and_wall_points_land_on_their_surfaces(self):
        view = _view()
        projection = project_view(view, GRID, MIN_D, MAX_D)
        colours = view.rgb[projection.v, projection.u]
        floor = (colours == FLOOR_RGB).all(axis=1)
        wall = (colours == WALL_RGB).all(axis=1)
        self.assertGreater(floor.sum(), 1000)
        self.assertGreater(wall.sum(), 1000)
        np.testing.assert_allclose(projection.points[floor, 2], 0.0, atol=1e-6)
        np.testing.assert_allclose(projection.points[wall, 0], WALL_X, atol=1e-6)

    def test_pixel_point_pixel_round_trip(self):
        view = _view()
        for u, v in ((10, 200), (160, 150), (300, 230), (160, 60)):
            hit = project_pixel(view, u, v, GRID, MIN_D, MAX_D, window=0)
            self.assertIsNotNone(hit)
            pu, pv, depth = point_to_pixel(view, hit.point)
            self.assertAlmostEqual(pu, u, places=6)
            self.assertAlmostEqual(pv, v, places=6)
            self.assertAlmostEqual(depth, hit.depth_m, places=6)

    def test_floor_click_matches_analytic_distance(self):
        # Piksel (160, 200): 20° + atan(80/165) pod poziomem, kamera 0.6 m nad podłogą.
        hit = project_pixel(_view(), 160, 200, GRID, MIN_D, MAX_D)
        expected_ahead = 0.6 / math.tan(math.radians(20.0) + math.atan(80.0 / 165.0))
        self.assertAlmostEqual(hit.point[0] - 1.0, expected_ahead, delta=0.01)
        self.assertAlmostEqual(hit.point[2], 0.0, delta=0.01)

    def test_window_median_fills_depth_holes(self):
        _, depth = _render_scene()
        depth[198:203, 158:163] = 0.0  # dziura w głębi wokół klikniętego piksela
        hit = project_pixel(_view(depth), 160, 200, GRID, MIN_D, MAX_D, window=3)
        self.assertIsNotNone(hit)
        self.assertAlmostEqual(hit.point[2], 0.0, delta=0.02)
        self.assertIsNone(project_pixel(_view(depth), 160, 200, GRID, MIN_D, MAX_D, window=1))

    def test_cell_index_map(self):
        _, depth = _render_scene()
        depth[100:140, 50:90] = 0.0  # piksele bez głębi
        view = _view(depth)
        projection = project_view(view, GRID, MIN_D, MAX_D)
        self.assertEqual(projection.cell_index.shape, (H, W))
        self.assertTrue((projection.cell_index[100:140, 50:90] == -1).all())
        self.assertGreater(int((projection.cell_index >= 0).sum()), H * W // 2)
        k = len(projection.v) // 2
        v, u = projection.v[k], projection.u[k]
        self.assertEqual(
            projection.cell_index[v, u], projection.rows[k] * GRID.size + projection.cols[k]
        )


class LayersTest(unittest.TestCase):
    def test_colour_layer_keeps_highest_point_and_blends(self):
        layer = ColourLayer(size=4, alpha=0.5)
        rows, cols = np.array([1, 1, 2]), np.array([1, 1, 3])
        layer.update(rows, cols, np.array([0.0, 1.0, 0.0]), np.array([[0, 0, 0], [200, 0, 0], [0, 100, 0]]), 1.0)
        colour, observed = layer.image()
        self.assertEqual(colour[1, 1].tolist(), [200, 0, 0])
        self.assertEqual(colour[2, 3].tolist(), [0, 100, 0])
        self.assertEqual(int(observed.sum()), 2)
        layer.update(np.array([1]), np.array([1]), np.array([0.0]), np.array([[0, 0, 200]]), 2.0)
        self.assertEqual(layer.image()[0][1, 1].tolist(), [100, 0, 100])

    def test_dilate(self):
        mask = np.zeros((5, 5), dtype=bool)
        mask[2, 2] = True
        self.assertEqual(int(dilate(mask, 1).sum()), 9)
        self.assertEqual(int(dilate(mask, 2).sum()), 25)

    def test_match_metric_on_synthetic_scene(self):
        projection = project_view(_view(), GRID, MIN_D, MAX_D)
        inside = projection.inside
        stats = match_metric(
            projection.rows[inside], projection.cols[inside], projection.points[inside, 2], _occupancy()
        )
        self.assertGreater(stats.obstacle_points, 1000)
        self.assertGreaterEqual(stats.obstacle_on_occupied, 0.99)
        self.assertGreater(stats.floor_on_free, 0.7)


class SpotCaptureTest(unittest.TestCase):
    def test_responses_to_views_decodes_spot_protos(self):
        views, errors = responses_to_views(_spot_responses())
        self.assertEqual(errors, [])
        self.assertEqual(len(views), 1)
        view = views[0]
        rgb, depth = _render_scene()
        self.assertEqual(view.source, "frontleft")
        self.assertEqual((view.fx, view.fy, view.cx, view.cy), (FX, FY, CX, CY))
        np.testing.assert_allclose(view.odom_T_cam, ODOM_T_CAM, atol=1e-6)
        np.testing.assert_allclose(view.odom_T_body, ODOM_T_BODY, atol=1e-6)
        np.testing.assert_allclose(view.depth_m, depth, atol=6e-4)  # kwantyzacja 1 mm
        self.assertLess(np.abs(view.rgb.astype(int) - rgb.astype(int)).mean(), 3.0)  # JPEG
        self.assertTrue(view.jpeg.startswith(b"\xff\xd8"))

    def test_missing_pair_is_reported(self):
        views, errors = responses_to_views(_spot_responses()[:1])
        self.assertEqual(views, [])
        self.assertEqual(len(errors), 1)


class WorkerTest(unittest.TestCase):
    def _worker(self, depth=None, ray_cast=None):
        worker = CameraMappingWorker(
            FakeImageClient(_spot_responses(depth)),
            ray_cast,
            FakeRobotStateClient(),
            GRID,
            _occupancy,
            CameraMappingConfig(sources=("frontleft",), min_depth=MIN_D, max_depth=MAX_D),
        )
        worker._run_cycle(time.perf_counter())
        return worker

    def test_cycle_maps_image_onto_grid(self):
        worker = self._worker()
        state = worker.get_state()
        self.assertEqual(state.floor_z, 0.0)
        self.assertIn("frontleft", state.projections)
        self.assertGreater(int(state.observed.sum()), 50)
        self.assertGreaterEqual(state.match.obstacle_on_occupied, 0.99)
        status = worker.get_status()
        self.assertEqual(status["cycle"], 1)
        self.assertEqual(status["last_cycle"]["errors"], [])

    def test_click_on_wall_and_floor(self):
        worker = self._worker()
        wall = worker.project("frontleft", 160, 80)
        self.assertEqual(wall["method"], "depth")
        self.assertEqual(wall["occupancy"], "OCCUPIED")
        self.assertAlmostEqual(wall["point_odom"][0], WALL_X, delta=0.01)
        floor = worker.project("frontleft", 160, 200)
        self.assertEqual(floor["occupancy"], "FREE")
        self.assertAlmostEqual(floor["point_odom"][2], 0.0, delta=0.01)

        cell = floor["grid_cell"]
        pixels = worker.cell_pixels(cell["row"], cell["col"])
        u0, v0, u1, v1 = pixels["cameras"]["frontleft"]["bbox_uv"]
        self.assertTrue(u0 <= 160 <= u1 and v0 <= 200 <= v1)

    def test_click_without_depth_uses_ray_cast(self):
        _, depth = _render_scene()
        depth[180:221, 140:181] = 0.0
        ray_cast = FakeRayCastClient()
        worker = self._worker(depth, ray_cast)
        result = worker.project("frontleft", 160, 200)
        self.assertEqual(result["method"], "ray_cast:ground_plane")
        self.assertEqual(result["occupancy"], "FREE")
        _, direction, frame = ray_cast.calls[0]
        self.assertEqual(frame, "odom")
        self.assertAlmostEqual(float(np.linalg.norm(direction)), 1.0, places=9)
        expected_ahead = 0.6 / math.tan(math.radians(20.0) + math.atan(80.0 / 165.0))
        self.assertAlmostEqual(result["point_odom"][0] - 1.0, expected_ahead, delta=0.01)

    def test_bad_requests(self):
        worker = self._worker()
        with self.assertRaises(KeyError):
            worker.project("back", 1, 1)
        with self.assertRaises(ValueError):
            worker.project("frontleft", W, 0)
        with self.assertRaises(ValueError):
            worker.cell_pixels(GRID.size, 0)

    def test_debug_images_render(self):
        worker = self._worker()
        state = worker.get_state()
        cameras = {name: p.view.odom_T_cam for name, p in state.projections.items()}
        overlay, weight = colour_layer_overlay(state.colour, state.observed)
        topdown = to_png(topdown_image(state.grid, _occupancy(), overlay, weight, cameras, state.robot_xy, (50, 30)))
        projection = state.projections["frontleft"]
        for mode in ("occupancy", "grid"):
            overlay = to_png(overlay_image(projection, GRID, _occupancy(), mode=mode, mark_cell=(50, 30), mark_pixel=(5, 5)))
            self.assertTrue(overlay.startswith(b"\x89PNG"))
        self.assertTrue(topdown.startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
