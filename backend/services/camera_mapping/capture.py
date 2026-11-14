"""Zrzut wszystkich kamer na koniec misji (do ekranu wyniku w aplikacji).

Po znalezieniu obiektu: kamera, która go widzi (rzut celu z mapy przeszukania na zdjęcia), dostaje
na zdjęciu czerwony okrąg wokół obiektu — to „zdjęcie przedmiotu”. Pozostałe kamery to widok
z tej samej chwili. Gdy obiektu nie znaleziono, zrzut to po prostu ostatnie klatki ze wszystkich kamer.

Klatki biorę z podglądu na żywo (świeże JPEG-i, kilka kl./s), a gdy go nie ma — z ostatniego cyklu
mapowania kamer. Przy VISION=on zrzut ma też drugą wersję każdego zdjęcia: z nałożoną mapą cieplną
P(obiekt) z modelu (ostatni cykl mapowania kamer).
"""

from __future__ import annotations

import io
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from PIL import Image, ImageDraw

from .preview import CameraPreview
from .projection import point_to_pixel
from .render import overlay_image, to_jpeg, view_jpeg
from .upright import point_to_upright, swaps_sides, upright_jpeg, upright_pil
from .worker import CameraMappingState, CameraMappingWorker

LOGGER = logging.getLogger(__name__)

# Spot stoi ~0,5 m nad podłogą; wysokość obiektu, gdy nie znamy podłogi z mapowania.
_BODY_HEIGHT_M = 0.5
_OBJECT_HEIGHT_M = 0.05


@dataclass(frozen=True)
class MissionCapture:
    taken_at: float  # time.time()
    found: bool
    frames: dict[str, bytes] = field(default_factory=dict)  # kamera -> JPEG w pionie (jak widzi model)
    object_camera: Optional[str] = None  # kamera, na której jest obiekt (z zaznaczeniem)
    target: Optional[tuple[float, float]] = None  # cel w odom [m]
    probability_frames: dict[str, bytes] = field(default_factory=dict)  # kamera -> JPEG z mapą P(obiekt), w pionie

    def to_dict(self) -> dict:
        return {
            "available": bool(self.frames),
            "found": self.found,
            "taken_at": self.taken_at,
            "object_camera": self.object_camera,
            "target": list(self.target) if self.target else None,
            "cameras": sorted(self.frames),
            "probability_cameras": sorted(self.probability_frames),
        }


def capture_cameras(
    preview: Optional[CameraPreview],
    worker: Optional[CameraMappingWorker],
    found: bool,
    target: Optional[tuple[float, float]],
) -> MissionCapture:
    state = worker.get_state() if worker is not None else None
    if state is not None and not hasattr(state, "projections"):
        state = None  # atrapa wątku kamer (symulator web/tools) — bez zdjęć
    frames: dict[str, bytes] = {}
    if state is not None:
        for source, projection in state.projections.items():
            frames[source] = upright_jpeg(view_jpeg(projection.view), source)
    if preview is not None:
        for source in preview.sources:
            frame = preview.latest(source)
            if frame is not None:
                frames[source] = frame.jpeg  # świeższe niż cykl mapowania, już w pionie

    probability_frames: dict[str, bytes] = {}
    if state is not None and state.probabilities:
        cell_map = worker.latest_cell_map() if worker is not None else None
        for source, probability in state.probabilities.items():
            projection = state.projections.get(source)
            if projection is None:
                continue
            try:
                image = overlay_image(projection, state.grid, cell_map, mode="probability", probability=probability)
                probability_frames[source] = to_jpeg(upright_pil(image, source))
            except Exception:  # noqa: BLE001 - bez nakładki zostaje zwykłe zdjęcie
                LOGGER.warning("Nie udało się nałożyć P(obiekt) na zdjęcie %s.", source, exc_info=True)

    object_camera = None
    if found and state is not None:
        located = _locate_object(state, target)
        if located is not None:
            object_camera, (u, v), (width, height) = located
            # Zdjęcie przedmiotu = to samo ujęcie, które analizował model (cykl mapowania), a nie świeższa
            # klatka podglądu: punkt obiektu liczymy z pozy kamery tego ujęcia, więc na innej klatce (robot
            # się ruszył) okrąg byłby przesunięty, a warstwy Zdjęcie / P(obiekt) pokazywałyby różne chwile.
            frames[object_camera] = upright_jpeg(view_jpeg(state.projections[object_camera].view), object_camera)
            # zdjęcia są w pionie, więc punkt obiektu też (obrót o 90° zamienia boki)
            x, y = point_to_upright(u, v, width, height, object_camera)
            size = (height, width) if swaps_sides(object_camera) else (width, height)
            for store in (frames, probability_frames):
                if object_camera not in store:
                    continue
                try:
                    store[object_camera] = _mark_object(store[object_camera], x, y, size)
                except Exception:  # noqa: BLE001 - bez zaznaczenia zdjęcie dalej jest użyteczne
                    LOGGER.warning("Nie udało się zaznaczyć obiektu na zdjęciu.", exc_info=True)
        else:
            object_camera = _most_probable_camera(state)
    if object_camera not in frames:
        object_camera = None

    LOGGER.info(
        "Zrzut kamer na koniec misji: %s (obiekt: %s).",
        ", ".join(sorted(frames)) or "brak klatek",
        object_camera or "—",
    )
    return MissionCapture(time.time(), found, frames, object_camera, target, probability_frames)


def _locate_object(
    state: CameraMappingState, target: Optional[tuple[float, float]]
) -> Optional[tuple[str, tuple[float, float], tuple[int, int]]]:
    """Kamera, w której kadrze cel jest najbliżej środka: (kamera, (u, v), (W, H) zdjęcia mapowania)."""
    if target is None:
        return None
    best = None
    for source, projection in state.projections.items():
        view = projection.view
        if state.floor_z is not None:
            z = state.floor_z + _OBJECT_HEIGHT_M
        elif view.odom_T_body is not None:
            z = float(view.odom_T_body[2, 3]) - _BODY_HEIGHT_M + _OBJECT_HEIGHT_M
        else:
            continue
        pixel = point_to_pixel(view, np.array([target[0], target[1], z]))
        if pixel is None:
            continue
        u, v, _ = pixel
        h, w = view.shape
        if not (0 <= u < w and 0 <= v < h):
            continue
        off_centre = ((u - w / 2) / w) ** 2 + ((v - h / 2) / h) ** 2
        if best is None or off_centre < best[0]:
            best = (off_centre, source, (u, v), (w, h))
    return (best[1], best[2], best[3]) if best is not None else None


def _most_probable_camera(state: CameraMappingState) -> Optional[str]:
    """Bez celu w kadrze: kamera z najwyższym P(obiekt) na zdjęciu."""
    if not state.probabilities:
        return None
    return max(state.probabilities, key=lambda s: float(np.nanmax(state.probabilities[s])))


def _mark_object(jpeg: bytes, u: float, v: float, size: tuple[int, int]) -> bytes:
    image = Image.open(io.BytesIO(jpeg)).convert("RGB")
    sx, sy = image.width / size[0], image.height / size[1]  # podgląd może mieć inną rozdzielczość
    x, y = u * sx, v * sy
    r = max(18, image.width // 12)
    draw = ImageDraw.Draw(image)
    width = max(3, image.width // 160)
    draw.ellipse((x - r - 1, y - r - 1, x + r + 1, y + r + 1), outline=(255, 255, 255), width=width + 2)
    draw.ellipse((x - r, y - r, x + r, y + r), outline=(220, 40, 40), width=width)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=88)
    return buffer.getvalue()
