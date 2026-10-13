"""Odtwarza zapisane odpowiedzi kamer (z check_spot_cameras.py) przez kod mapowania kamer.

Bez robota, ten sam kod co wątek w backendzie: spot_capture -> projection -> layers -> render.
Siatka jest wyśrodkowana na robocie. Offline nie ma siatki zajętości (tło = UNKNOWN) ani gpe,
więc wysokość podłogi jest szacowana z punktów (2. percentyl z).

Uruchomienie (z backend/):
    python scripts/camera_projection_offline.py spot_camera_check/20261013_195658

Wynik w <folder>/offline_projection/:
    topdown.png          widok z góry z kolorami kamer i osiami kamer
    <kamera>_grid.png    zdjęcie z narysowaną siatką mapy (komórki + linie co 1 m)
    <kamera>_cells.npy   mapa piksel -> indeks komórki (row * size + col, -1 = brak)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/ — jak przy uvicorn main:app

from bosdyn.api import image_pb2  # noqa: E402

from services.camera_mapping.layers import OBSTACLE_MAX_HEIGHT_M, ColourLayer  # noqa: E402
from services.camera_mapping.projection import GridSpec, project_view  # noqa: E402
from services.camera_mapping.render import overlay_image, to_png, topdown_image  # noqa: E402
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

    layer = ColourLayer(grid.size)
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
        mapped = int((projection.cell_index >= 0).sum())
        print(f"  {view.source:<10} pixels mapped to cells: {mapped:>6} ({mapped / projection.cell_index.size:.0%}),"
              f" points kept for colour layer: {int(keep.sum())}")

    colour, observed = layer.image()
    cameras = {p.view.source: p.view.odom_T_cam for p in projections}
    topdown = topdown_image(grid, None, colour, observed, cameras, (grid.origin_x, grid.origin_y))
    (out_dir / "topdown.png").write_bytes(to_png(topdown))
    print(f"Observed cells: {int(observed.sum())}. Written to {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
