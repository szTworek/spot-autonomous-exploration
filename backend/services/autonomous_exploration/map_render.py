"""PNG mapy eksploracji z warstwą z kamer — wspólne dla /exploration/map.png i zapisu map przejazdu
eksperymentu (run_log.py). Paleta i orientacja (+y w górę) jak w aplikacji."""

from __future__ import annotations

from typing import Any, Optional

from services.camera_mapping.projection import GridSpec
from services.camera_mapping.render import (
    belief_layer_overlay,
    colour_layer_overlay,
    probability_layer_overlay,
    to_png,
    topdown_image,
)

from .cell_constants import UNKNOWN
from .snapshot import MapSnapshot

LAYERS = ("occupancy", "colour", "probability", "belief")


def render_map_png(
    snapshot: MapSnapshot,
    camera_state: Optional[Any],
    layer: str = "occupancy",
    crop: bool = True,
    mark: Optional[tuple[int, int]] = None,
) -> bytes:
    """layer=colour / probability / belief dokłada warstwę z wątku kamer (gdy ma dane dla tej siatki;
    belief = mapa przeszukania L(c)). Kadr jest wspólny dla wszystkich warstw (znane komórki + widziane
    przez kamery), żeby mapy wyświetlane obok siebie miały identyczny kadr i skalę."""
    grid = GridSpec(snapshot.origin_xy[0], snapshot.origin_xy[1], snapshot.half_extent, snapshot.resolution)
    overlay = weight = None
    cameras = {}
    crop_to = snapshot.cells != UNKNOWN
    if camera_state is not None and camera_state.grid == grid:
        crop_to = crop_to | camera_state.observed
        cameras = {name: p.view.odom_T_cam for name, p in camera_state.projections.items()}
        if layer == "colour":
            overlay, weight = colour_layer_overlay(camera_state.colour, camera_state.observed)
        elif layer == "probability" and camera_state.probability is not None:
            overlay, weight = probability_layer_overlay(camera_state.probability, camera_state.probability_observed)
        elif layer == "belief" and camera_state.search_log_odds is not None:
            overlay, weight = belief_layer_overlay(camera_state.search_log_odds)
    robot = snapshot.robot or {}
    image = topdown_image(
        grid,
        snapshot.cells,
        overlay,
        weight,
        cameras,
        robot_xy=(robot["x"], robot["y"]) if robot else None,
        robot_yaw=robot.get("yaw"),
        trajectory=snapshot.trajectory,
        path=snapshot.path,
        goal=snapshot.goal,
        crop=crop,
        crop_to=crop_to,
        mark=mark,
    )
    return to_png(image)
