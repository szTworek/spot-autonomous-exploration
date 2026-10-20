"""Pobieranie par (kolor, głębia w ramce obrazu) z kamer Spota i konwersja do CameraView.

Pary <kamera>_fisheye_image + <kamera>_depth_in_visual_frame są wyrównane piksel w piksel
(sprawdzone na robocie — SPOT_CAMERAS.txt); response_to_view i tak to weryfikuje.
"""

from __future__ import annotations

import io
import logging
from typing import Any, Optional

import numpy as np
from PIL import Image

from bosdyn.api import image_pb2
from bosdyn.client.frame_helpers import BODY_FRAME_NAME, ODOM_FRAME_NAME, get_a_tform_b
from bosdyn.client.image import build_image_request

from .projection import CameraView

LOGGER = logging.getLogger(__name__)

VISUAL_SUFFIX = "_fisheye_image"
DEPTH_SUFFIX = "_depth_in_visual_frame"

# Dopuszczalna różnica kalibracji obrazu i głębi [px].
_MAX_INTRINSICS_DIFF_PX = 0.5


def build_requests(cameras: list[str], jpeg_quality: int = 75) -> list[Any]:
    requests = []
    for camera in cameras:
        requests.append(
            build_image_request(
                camera + VISUAL_SUFFIX,
                quality_percent=jpeg_quality,
                image_format=image_pb2.Image.FORMAT_JPEG,
                pixel_format=image_pb2.Image.PIXEL_FORMAT_RGB_U8,
                # Kamera potrafi chwilowo odmówić koloru — wtedy lepszy obraz w skali szarości niż żaden.
                fallback_formats=[image_pb2.Image.PIXEL_FORMAT_GREYSCALE_U8],
            )
        )
        requests.append(build_image_request(camera + DEPTH_SUFFIX))
    return requests


def _first_line(exc: BaseException) -> str:
    lines = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {lines[0] if lines else ''}"[:200]


def start_capture(image_client: Any, cameras: list[str], timeout: float) -> Optional[Any]:
    """Zaczyna pobieranie w tle (get_image_async) — wynik odbiera capture_responses(pending=...).

    Dzięki temu pobieranie kolejnej paczki (~0.35 s przez hotspot) nakłada się z przetwarzaniem
    bieżącej. None, gdy klient nie ma wersji asynchronicznej (np. atrapy w testach).
    """
    get_image_async = getattr(image_client, "get_image_async", None)
    if get_image_async is None:
        return None
    try:
        return get_image_async(build_requests(cameras), timeout=timeout)
    except Exception:  # noqa: BLE001 - wtedy cykl pobierze obrazy synchronicznie
        LOGGER.debug("get_image_async nie wystartowało.", exc_info=True)
        return None


def capture_responses(
    image_client: Any, cameras: list[str], timeout: float, pending: Optional[Any] = None
) -> tuple[list[Any], list[str]]:
    """Jedno żądanie na wszystkie kamery (albo wynik wcześniej rozpoczętego `pending`);
    gdy się nie uda — po kamerze, żeby wskazać winną."""
    try:
        if pending is not None:
            return list(pending.result(timeout=timeout)), []
        return list(image_client.get_image(build_requests(cameras), timeout=timeout)), []
    except Exception as exc:  # noqa: BLE001 - SDK rzuca na pierwszym złym obrazie w paczce
        LOGGER.warning("Zbiorcze pobranie obrazów nie powiodło się (%s) — próbuję po kamerze.", _first_line(exc))

    responses: list[Any] = []
    errors: list[str] = []
    for camera in cameras:
        try:
            responses.extend(image_client.get_image(build_requests([camera]), timeout=timeout))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{camera}: {_first_line(exc)}")
    return responses, errors


def _pinhole(response: Any) -> tuple[float, float, float, float]:
    if not response.source.HasField("pinhole"):
        raise ValueError(f"{response.source.name}: oczekiwano modelu pinhole")
    intr = response.source.pinhole.intrinsics
    return intr.focal_length.x, intr.focal_length.y, intr.principal_point.x, intr.principal_point.y


def decode_rgb(response: Any) -> np.ndarray:
    image = response.shot.image
    if image.format == image_pb2.Image.FORMAT_JPEG:
        return np.asarray(Image.open(io.BytesIO(image.data)).convert("RGB"))
    if image.format == image_pb2.Image.FORMAT_RAW:
        channels = {
            image_pb2.Image.PIXEL_FORMAT_RGB_U8: 3,
            image_pb2.Image.PIXEL_FORMAT_RGBA_U8: 4,
            image_pb2.Image.PIXEL_FORMAT_GREYSCALE_U8: 1,
        }.get(image.pixel_format)
        if channels is None:
            raise ValueError(f"{response.source.name}: nieobsługiwany format pikseli {image.pixel_format}")
        array = np.frombuffer(image.data, dtype=np.uint8).reshape(image.rows, image.cols, channels)
        return np.repeat(array, 3, axis=2) if channels == 1 else array[:, :, :3].copy()
    raise ValueError(f"{response.source.name}: nieobsługiwany format obrazu {image.format}")


def decode_depth_m(response: Any) -> np.ndarray:
    image = response.shot.image
    if image.pixel_format != image_pb2.Image.PIXEL_FORMAT_DEPTH_U16 or image.format != image_pb2.Image.FORMAT_RAW:
        raise ValueError(f"{response.source.name}: oczekiwano RAW DEPTH_U16")
    raw = np.frombuffer(image.data, dtype=np.uint16).reshape(image.rows, image.cols)
    scale = response.source.depth_scale or 1000.0
    depth = raw.astype(np.float32) / scale
    depth[(raw == 0) | (raw == np.iinfo(np.uint16).max)] = 0.0
    return depth


def response_to_view(camera: str, visual: Any, depth: Any) -> CameraView:
    rgb = decode_rgb(visual)
    depth_m = decode_depth_m(depth)
    if rgb.shape[:2] != depth_m.shape:
        raise ValueError(f"{camera}: rozmiar obrazu {rgb.shape[:2]} != głębi {depth_m.shape}")

    fx, fy, cx, cy = _pinhole(depth)
    visual_intrinsics = _pinhole(visual)
    if max(abs(a - b) for a, b in zip((fx, fy, cx, cy), visual_intrinsics)) > _MAX_INTRINSICS_DIFF_PX:
        raise ValueError(f"{camera}: kalibracja obrazu i głębi się różni — para nie jest wyrównana")

    shot = depth.shot
    odom_T_cam = get_a_tform_b(shot.transforms_snapshot, ODOM_FRAME_NAME, shot.frame_name_image_sensor)
    if odom_T_cam is None:
        raise ValueError(f"{camera}: brak transformacji odom <- {shot.frame_name_image_sensor}")
    odom_T_body = get_a_tform_b(shot.transforms_snapshot, ODOM_FRAME_NAME, BODY_FRAME_NAME)

    is_jpeg = visual.shot.image.format == image_pb2.Image.FORMAT_JPEG
    return CameraView(
        source=camera,
        rgb=rgb,
        depth_m=depth_m,
        fx=fx,
        fy=fy,
        cx=cx,
        cy=cy,
        odom_T_cam=odom_T_cam.to_matrix(),
        odom_T_body=odom_T_body.to_matrix() if odom_T_body is not None else None,
        acquisition_time=shot.acquisition_time.ToNanoseconds() / 1e9,
        frame_name=shot.frame_name_image_sensor,
        jpeg=bytes(visual.shot.image.data) if is_jpeg else b"",
    )


def responses_to_views(responses: list[Any]) -> tuple[list[CameraView], list[str]]:
    """Paruje odpowiedzi po nazwie kamery i dekoduje; zwraca (widoki, błędy)."""
    visual: dict[str, Any] = {}
    depth: dict[str, Any] = {}
    for response in responses:
        name = response.source.name
        if name.endswith(VISUAL_SUFFIX):
            visual[name[: -len(VISUAL_SUFFIX)]] = response
        elif name.endswith(DEPTH_SUFFIX):
            depth[name[: -len(DEPTH_SUFFIX)]] = response

    views: list[CameraView] = []
    errors: list[str] = []
    for camera in sorted(set(visual) | set(depth)):
        if camera not in visual or camera not in depth:
            errors.append(f"{camera}: brak pary obraz/głębia")
            continue
        try:
            views.append(response_to_view(camera, visual[camera], depth[camera]))
        except Exception as exc:  # noqa: BLE001 - jedna zła kamera nie zatrzymuje pozostałych
            errors.append(f"{camera}: {_first_line(exc)}")
    return views, errors
