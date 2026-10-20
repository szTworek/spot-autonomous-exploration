"""Podgląd kamer na żywo: same JPEG-i kolorowe (bez głębi) kilka razy na sekundę.

Cykl mapowania (kolor + głębia + model P(obiekt)) trwa ~1 s, bo 5 obrazów głębi to ~3 MB.
Same JPEG-i z 5 kamer to ~130 KB i ~30 ms (zmierzone na AZORZE przez hotspot), więc podgląd
działa w osobnym, lekkim wątku. JPEG-i nie są dekodowane — trafiają prosto do przeglądarki.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

from bosdyn.api import image_pb2
from bosdyn.client.image import build_image_request

from .spot_capture import VISUAL_SUFFIX

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreviewFrame:
    jpeg: bytes
    seq: int  # rośnie z każdą nową klatką tej kamery
    acquisition_time: float  # [s], zegar robota


class CameraPreview(threading.Thread):
    def __init__(self, image_client: Any, sources: tuple[str, ...], rate_hz: float = 5.0, timeout: float = 5.0) -> None:
        super().__init__(name="camera-preview", daemon=True)
        self.sources = sources
        self.rate_hz = rate_hz
        self._image_client = image_client
        self._timeout = timeout
        self._requests = [
            build_image_request(
                camera + VISUAL_SUFFIX,
                quality_percent=75,
                image_format=image_pb2.Image.FORMAT_JPEG,
                pixel_format=image_pb2.Image.PIXEL_FORMAT_RGB_U8,
                fallback_formats=[image_pb2.Image.PIXEL_FORMAT_GREYSCALE_U8],
            )
            for camera in sources
        ]
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._frames: dict[str, PreviewFrame] = {}
        self._seq = 0
        self._errors = 0

    def stop(self) -> None:
        self._stop_event.set()

    def latest(self, source: str) -> Optional[PreviewFrame]:
        with self._lock:
            return self._frames.get(source)

    def run(self) -> None:
        LOGGER.info("Podgląd kamer: start (%s, %.0f kl./s).", ", ".join(self.sources), self.rate_hz)
        period = 1.0 / self.rate_hz
        while not self._stop_event.is_set():
            started = time.perf_counter()
            try:
                responses = self._image_client.get_image(self._requests, timeout=self._timeout)
                self._store(responses)
            except Exception as exc:  # noqa: BLE001 - podgląd nie może zatrzymać się na pojedynczym błędzie
                self._errors += 1
                if self._errors == 1 or self._errors % 50 == 0:
                    LOGGER.warning("Podgląd kamer: błąd pobierania (%d razy): %s", self._errors, exc)
            self._stop_event.wait(max(0.0, period - (time.perf_counter() - started)))
        LOGGER.info("Podgląd kamer: stop.")

    def _store(self, responses: list[Any]) -> None:
        with self._lock:
            for response in responses:
                name = response.source.name
                if not name.endswith(VISUAL_SUFFIX) or response.shot.image.format != image_pb2.Image.FORMAT_JPEG:
                    continue
                self._seq += 1
                self._frames[name[: -len(VISUAL_SUFFIX)]] = PreviewFrame(
                    jpeg=bytes(response.shot.image.data),
                    seq=self._seq,
                    acquisition_time=response.shot.acquisition_time.ToNanoseconds() / 1e9,
                )
