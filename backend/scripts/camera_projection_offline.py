"""Odtwarza zapisane odpowiedzi kamer (z check_spot_cameras.py) przez kod mapowania kamer.

Bez robota, ten sam kod co wątek w backendzie: spot_capture -> projection -> layers -> render.
Siatka jest wyśrodkowana na robocie. Offline nie ma siatki zajętości (tło = UNKNOWN) ani gpe,
więc wysokość podłogi jest szacowana z punktów (2. percentyl z).

Uruchomienie (z backend/):
    python scripts/camera_projection_offline.py spot_camera_check/20261013_195658
    python scripts/camera_projection_offline.py spot_camera_check/20261013_195658 --object-model models/object_model.pkl

Wynik w <folder>/offline_projection/:
    topdown.png               widok z góry z kolorami kamer i osiami kamer
    <kamera>_grid.png         zdjęcie z narysowaną siatką mapy (komórki + linie co 1 m)
    <kamera>_cells.npy        mapa piksel -> indeks komórki (row * size + col, -1 = brak)
z --object-model dodatkowo (wymaga requirements-vision.txt):
    topdown_probability.png   P(obiekt) komórek siatki (niebieski 0 -> czerwony 1)
    <kamera>_probability.png  mapa P(obiekt) na zdjęciu
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/ — jak przy uvicorn main:app

from bosdyn.api import image_pb2  # noqa: E402

from services.camera_mapping.layers import OBSTACLE_MAX_HEIGHT_M, ColourLayer, ProbabilityLayer  # noqa: E402
from services.camera_mapping.projection import GridSpec, project_view  # noqa: E402
from services.camera_mapping.render import (  # noqa: E402
    colour_layer_overlay,
    overlay_image,
    probability_layer_overlay,
    to_png,
    topdown_image,
)
from services.camera_mapping.spot_capture import DEPTH_SUFFIX, VISUAL_SUFFIX, response_to_view  # noqa: E402

CAMERAS = ("frontleft", "frontright", "left", "right", "back")


def _load(path: Path) -> image_pb2.ImageResponse:
    response = image_pb2.ImageResponse()
    response.ParseFromString(path.read_bytes())
    return response


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", help="katalog wyników check_spot_cameras.py")
    parser.add_argument("--out", help="katalog wyjściowy (domyślnie <folder>/offline_projection)")
    parser.add_argument("--resolution", type=float, default=0.05, help="rozmiar komórki [m]")
    parser.add_argument("--half-extent", type=float, default=6.0, help="połowa rozmiaru siatki [m]")
    parser.add_argument("--min-depth", type=float, default=0.3)
    parser.add_argument("--max-depth", type=float, default=3.5)
    parser.add_argument("--object-model", help="object_model.pkl z prob_map_poc -> warstwa P(obiekt)")
    args = parser.parse_args()

    folder = Path(args.folder)
    out_dir = Path(args.out) if args.out else folder / "offline_projection"
    out_dir.mkdir(parents=True, exist_ok=True)

    views = []
    for camera in CAMERAS:
        visual = folder / f"{camera}{VISUAL_SUFFIX}__rgb.response.pb"
        if not visual.exists():
            visual = folder / f"{camera}{VISUAL_SUFFIX}.response.pb"  # skala szarości
        depth = folder / f"{camera}{DEPTH_SUFFIX}.response.pb"
        if not (visual.exists() and depth.exists()):
            print(f"  ! {camera}: brak plików {visual.name} / {depth.name}, pomijam")
            continue
        views.append(response_to_view(camera, _load(visual), _load(depth)))
    if not views or views[0].odom_T_body is None:
        print("Brak widoków z pozą robota.", file=sys.stderr)
        return 1

    body = views[0].odom_T_body
    grid = GridSpec(float(body[0, 3]), float(body[1, 3]), args.half_extent, args.resolution)
    projections = [project_view(view, grid, args.min_depth, args.max_depth) for view in views]
    floor_z = float(np.percentile(np.concatenate([p.points[:, 2] for p in projections]), 2))
    print(f"Grid {grid.size}x{grid.size} @ {grid.resolution} m around body ({grid.origin_x:.2f}, {grid.origin_y:.2f});"
          f" estimated floor z = {floor_z:.3f}")

    model = None
    if args.object_model:
        from services.object_probability.estimator import ObjectProbabilityModel  # torch tylko gdy potrzebny

        model = ObjectProbabilityModel(args.object_model)
        print(f"Object model {args.object_model} on {model.device}")

    layer = ColourLayer(grid.size)
    probability_layer = ProbabilityLayer(grid.size)
    for projection in projections:
        view = projection.view
        keep = projection.inside & (projection.points[:, 2] - floor_z < OBSTACLE_MAX_HEIGHT_M)
        layer.update(
            projection.rows[keep],
            projection.cols[keep],
            projection.points[keep, 2],
            view.rgb[projection.v[keep], projection.u[keep]],
            stamp=0.0,
        )
        (out_dir / f"{view.source}_grid.png").write_bytes(to_png(overlay_image(projection, grid, None, mode="grid")))
        np.save(out_dir / f"{view.source}_cells.npy", projection.cell_index)
        if model is not None:
            started = time.perf_counter()
            pixel_probability = model.predict_pixels(view.rgb)
            elapsed_ms = (time.perf_counter() - started) * 1000
            probability_layer.update(
                projection.rows[keep], projection.cols[keep], pixel_probability[projection.v[keep], projection.u[keep]]
            )
            image = overlay_image(projection, grid, None, mode="probability", probability=pixel_probability)
            (out_dir / f"{view.source}_probability.png").write_bytes(to_png(image))
            print(f"  {view.source:<10} P(object) max {pixel_probability.max():.3f},"
                  f" pixels > 0.5: {int((pixel_probability > 0.5).sum())} ({elapsed_ms:.0f} ms)")
        mapped = int((projection.cell_index >= 0).sum())
        print(f"  {view.source:<10} pixels mapped to cells: {mapped:>6} ({mapped / projection.cell_index.size:.0%}),"
              f" points kept for colour layer: {int(keep.sum())}")

    cameras = {p.view.source: p.view.odom_T_cam for p in projections}
    robot_xy = (grid.origin_x, grid.origin_y)
    colour, observed = layer.image()
    overlay, weight = colour_layer_overlay(colour, observed)
    (out_dir / "topdown.png").write_bytes(to_png(topdown_image(grid, None, overlay, weight, cameras, robot_xy)))
    if model is not None:
        probability, probability_observed = probability_layer.image()
        overlay, weight = probability_layer_overlay(probability, probability_observed)
        image = topdown_image(grid, None, overlay, weight, cameras, robot_xy)
        (out_dir / "topdown_probability.png").write_bytes(to_png(image))
        print(f"Cell P(object): max {probability.max():.3f}, cells > 0.5: {int((probability > 0.5).sum())}")
    print(f"Observed cells: {int(observed.sum())}. Written to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
