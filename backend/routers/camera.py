"""Endpointy debugowe mapowania kamer: piksel <-> komórka siatki i obrazy PNG do przeglądarki.

Wszystkie obrazy są w pionie, tak jak widzi je model P(obiekt) (przednie kamery Spota są zamontowane bokiem,
prawa do góry nogami — services/camera_mapping/upright.py). Współrzędne pikseli (u, v) w API też dotyczą obrazu
w pionie; wewnątrz (projekcja, głębia, kalibracja) obraz jest surowy, więc przeliczamy je na brzegu.
Podgląd w przeglądarce: panel GET /debug
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Response, WebSocket, WebSocketDisconnect, status
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from services.autonomous_exploration.manager import manager
from services.manual_control.manager import manual_manager
from services.camera_mapping.preview import CameraPreview
from services.camera_mapping.projection import ViewProjection
from services.camera_mapping.render import (
    colour_layer_overlay,
    overlay_image,
    probability_layer_overlay,
    to_jpeg,
    to_png,
    topdown_image,
    view_jpeg,
)
from services.camera_mapping.upright import point_from_upright, point_to_upright, upright_jpeg, upright_pil
from services.camera_mapping.worker import CameraMappingState, CameraMappingWorker

LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/exploration/camera", tags=["camera"])

_NO_CACHE = {"Cache-Control": "no-store"}


class PixelRequest(BaseModel):
    u: int = Field(ge=0, description="Kolumna piksela w obrazie w pionie (jak z podglądu /stream / image.jpg).")
    v: int = Field(ge=0, description="Wiersz piksela.")


def _worker() -> CameraMappingWorker:
    worker = manager.get_camera_worker()
    if worker is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Mapowanie kamer nie działa — uruchom eksplorację z camera_mapping=true.",
        )
    return worker


def _state(worker: CameraMappingWorker) -> CameraMappingState:
    state = worker.get_state()
    if state is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Brak jeszcze danych z kamer — poczekaj na pierwszy cykl.",
        )
    return state


def _projection(state: CameraMappingState, source: str) -> ViewProjection:
    projection = state.projections.get(source)
    if projection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Brak obrazu z kamery '{source}'. Dostępne: {sorted(state.projections)}.",
        )
    return projection

def _mjpeg_part(jpeg: bytes) -> bytes:
    """Jedna klatka strumienia multipart/x-mixed-replace (MJPEG)."""
    header = b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
    return header + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n"


def _mark(row: Optional[int], col: Optional[int]) -> Optional[tuple[int, int]]:
    return (row, col) if row is not None and col is not None else None


@router.get("/status")
async def camera_status() -> dict:
    return _worker().get_status()


@router.get("/topdown.png")
async def camera_topdown(
    layer: str = Query("colour", pattern="^(colour|probability)$"),
    mark_row: Optional[int] = None,
    mark_col: Optional[int] = None,
    crop: bool = True,
) -> Response:
    """Siatka zajętości (paleta aplikacji, +y w górę) z warstwą z kamer, robotem i osiami kamer.

    layer=colour: kolory zdjęć; layer=probability: P(obiekt) komórek (niebieski 0 -> czerwony 1).
    """
    worker = _worker()
    state = _state(worker)
    if layer == "probability":
        if state.probability is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Brak warstwy P(obiekt) — sprawdź object_probability w /exploration/camera/status.",
            )
        overlay, weight = probability_layer_overlay(state.probability, state.probability_observed)
    else:
        overlay, weight = colour_layer_overlay(state.colour, state.observed)

    def render() -> bytes:
        cameras = {name: p.view.odom_T_cam for name, p in state.projections.items()}
        image = topdown_image(
            state.grid,
            worker.latest_cell_map(),
            overlay,
            weight,
            cameras,
            state.robot_xy,
            _mark(mark_row, mark_col),
            crop=crop,
        )
        return to_png(image)

    return Response(await run_in_threadpool(render), media_type="image/png", headers=_NO_CACHE)


@router.get("/{source}/image.jpg")
async def camera_image(source: str) -> Response:
    projection = _projection(_state(_worker()), source)
    jpeg = await run_in_threadpool(upright_jpeg, view_jpeg(projection.view), source)
    return Response(jpeg, media_type="image/jpeg", headers=_NO_CACHE)


@router.get("/{source}/overlay.png")
async def camera_overlay(
    source: str,
    mode: str = Query("occupancy", pattern="^(occupancy|grid|probability)$"),
    mark_row: Optional[int] = None,
    mark_col: Optional[int] = None,
    u: Optional[int] = None,
    v: Optional[int] = None,
) -> Response:
    """Zdjęcie z nakładką: occupancy = stan komórki piksela, grid = siatka w obrazie,
    probability = mapa P(obiekt) z modelu."""
    worker = _worker()
    state = _state(worker)
    projection = _projection(state, source)
    probability = state.probabilities.get(source)
    if mode == "probability" and probability is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Brak mapy P(obiekt) — sprawdź object_probability w /exploration/camera/status.",
        )

    mark_pixel = None
    if u is not None and v is not None:
        height, width = projection.view.shape
        raw_u, raw_v = point_from_upright(u, v, width, height, source)  # (u, v) w obrazie w pionie
        mark_pixel = (int(raw_u), int(raw_v))

    def render() -> bytes:
        image = overlay_image(
            projection,
            state.grid,
            worker.latest_cell_map(),
            mode=mode,
            mark_cell=_mark(mark_row, mark_col),
            mark_pixel=mark_pixel,
            probability=probability,
        )
        return to_jpeg(upright_pil(image, source))

    return Response(await run_in_threadpool(render), media_type="image/jpeg", headers=_NO_CACHE)


@router.get("/{source}/live.mjpg")
async def camera_live(source: str) -> StreamingResponse:
    """Podgląd na żywo (MJPEG: przeglądarka pokazuje go w <img> jak wideo) z wątku podglądu —
    JPEG-i z robota w pionie, kilka klatek/s, niezależnie od wolniejszego cyklu mapowania."""
    preview = _live_preview(source)
    if preview is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Brak podglądu tej kamery — uruchom eksplorację lub tryb manualny (camera_preview_hz > 0).",
        )

    async def frames():
        current, last_seq, lost_at = preview, -1, None
        while True:
            frame = current.latest(source)
            if frame is not None and frame.seq != last_seq:
                last_seq = frame.seq
                yield _mjpeg_part(frame.jpeg)
            if not current.is_alive():
                # Sesja się skończyła: przejmujemy podgląd następnej, a gdy żadnej nie ma przez
                # _PREVIEW_HANDOFF_S, kończymy strumień (aplikacja i tak chowa wtedy obraz).
                following = _live_preview(source)
                if following is None:
                    lost_at = lost_at if lost_at is not None else time.monotonic()
                    if time.monotonic() - lost_at > _PREVIEW_HANDOFF_S:
                        return
                    await asyncio.sleep(0.2)
                    continue
                current, last_seq, lost_at = following, -1, None
            await asyncio.sleep(0.03)

    return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame", headers=_NO_CACHE)


@router.websocket("/stream")
async def camera_stream(websocket: WebSocket) -> None:
    """Podgląd na żywo dla aplikacji: klatki wszystkich subskrybowanych kamer jednym WebSocketem.

    Klient -> serwer (tekst): {"type": "subscribe", "sources": ["frontleft", ...]} — pełna lista,
    wysyłana przy każdej zmianie (pusta = nic).
    Serwer -> klient:
      binarnie: [1 bajt n][n bajtów nazwy kamery (ASCII)][JPEG w pionie] — nowa klatka, wysyłana
                zaraz po tym, jak wątek podglądu ją pobierze z robota;
      tekst:    {"type": "lost", "source": ...} — kamera, która dawała obraz, nie ma już działającego
                podglądu (koniec sesji); aplikacja pokazuje placeholder do kolejnej klatki.

    Jedno połączenie zamiast odpytywania frame.jpg na kamerę: klatka nie czeka na kolejne zapytanie
    (odpytywanie co 150 ms przy klatkach co 100-200 ms dawało nierówne odstępy) i nie zajmuje żadnego
    z 6 połączeń HTTP/1.1 przeglądarki, więc obrazy P(obiekt) i mapa nie stoją w kolejce. Wolny klient
    nie dostaje zaległości: send czeka, a pętla zawsze wysyła tylko najnowszą klatkę kamery.
    Przy zmianie sesji (manual <-> eksploracja) podgląd jest szukany od nowa w każdym obiegu.
    """
    await websocket.accept()
    subscribed: set[str] = set()

    async def receive() -> None:
        while True:
            try:
                message = json.loads(await websocket.receive_text())
            except (ValueError, TypeError):
                continue  # uszkodzona wiadomość — zostaje poprzednia subskrypcja
            if isinstance(message, dict) and message.get("type") == "subscribe":
                sources = message.get("sources")
                if isinstance(sources, list):
                    subscribed.clear()
                    subscribed.update(s for s in sources if isinstance(s, str) and 0 < len(s.encode()) < 256)

    receiver = asyncio.create_task(receive())
    sent: dict[str, tuple[CameraPreview, int]] = {}  # kamera -> (podgląd, numer) ostatnio wysłanej klatki
    try:
        while not receiver.done():
            for source in list(subscribed):
                preview = _live_preview(source)
                frame = preview.latest(source) if preview is not None else None
                if frame is None:
                    if sent.pop(source, None) is not None:
                        await websocket.send_text(json.dumps({"type": "lost", "source": source}))
                    continue
                last = sent.get(source)
                if last is not None and last[0] is preview and last[1] == frame.seq:
                    continue
                sent[source] = (preview, frame.seq)
                name = source.encode()
                await websocket.send_bytes(bytes([len(name)]) + name + frame.jpeg)
            for source in [s for s in sent if s not in subscribed]:
                del sent[source]
            await asyncio.sleep(_STREAM_POLL_S)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 - zerwane połączenie w trakcie wysyłania
        LOGGER.debug("WebSocket podglądu kamer zamknięty z błędem.", exc_info=True)
    finally:
        receiver.cancel()
        with contextlib.suppress(BaseException):
            await receiver
        with contextlib.suppress(RuntimeError):
            await websocket.close()


# Co ile strumień sprawdza, czy wątek podglądu ma nowe klatki [s] — tyle najwyżej czeka klatka.
_STREAM_POLL_S = 0.02


# Ile strumień MJPEG czeka na podgląd kolejnej sesji, zanim się zamknie [s].
_PREVIEW_HANDOFF_S = 10.0


def _live_preview(source: str) -> Optional[CameraPreview]:
    """Działający podgląd z tą kamerą: trybu manualnego albo eksploracji (wykluczają się).

    Managery trzymają też ostatnią, zakończoną sesję. Jej zatrzymanego podglądu nie wolno
    podawać: strumień wysłałby jedną starą klatkę i zamknął się bez błędu, więc <img> w aplikacji
    zostałby z zamrożonym obrazem i nie spróbowałby ponownie (np. start nowej sesji, zanim jej
    podgląd ruszy — łączenie z robotem). 404 każe aplikacji ponowić za kilka sekund.
    """
    for candidate in (manual_manager.get_camera_preview(), manager.get_camera_preview()):
        if candidate is not None and candidate.is_alive() and source in candidate.sources:
            return candidate
    return None


@router.post("/{source}/project")
async def camera_project(source: str, pixel: PixelRequest) -> dict:
    """Piksel (u, v) obrazu w pionie -> punkt w odom -> komórka siatki (głębia, a bez niej ray cast)."""
    worker = _worker()
    height, width = _projection(_state(worker), source).view.shape
    raw_u, raw_v = point_from_upright(pixel.u, pixel.v, width, height, source)
    try:
        result = await run_in_threadpool(worker.project, source, int(raw_u), int(raw_v))
        result["pixel"] = [pixel.u, pixel.v]
        return result
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Brak kamery {exc}.") from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


@router.get("/cell/{row}/{col}")
async def camera_cell(row: int, col: int) -> dict:
    """Komórka -> piksele najnowszych zdjęć (w pionie), które w nią trafiają."""
    worker = _worker()
    try:
        result = await run_in_threadpool(worker.cell_pixels, row, col)
        state = worker.get_state()
        for source, info in result["cameras"].items():
            projection = state.projections.get(source) if state is not None else None
            if projection is None:
                continue
            height, width = projection.view.shape
            u0, v0, u1, v1 = info["bbox_uv"]
            corners = [point_to_upright(u, v, width, height, source) for u, v in ((u0, v0), (u1, v1))]
            xs, ys = [c[0] for c in corners], [c[1] for c in corners]
            info["bbox_uv"] = [int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))]
            cx, cy = point_to_upright(*info["centroid_uv"], width, height, source)
            info["centroid_uv"] = [round(float(cx), 1), round(float(cy), 1)]
        return result
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


@router.get("/view")
async def camera_view() -> RedirectResponse:
    """Dawna strona podglądu — teraz część panelu /debug."""
    return RedirectResponse("/debug")
