"""Endpointy sterowania eksploracją i strumień live mapy (WebSocket)."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from pydantic import BaseModel, Field
from fastapi import APIRouter, HTTPException, Query, Response, WebSocket, WebSocketDisconnect, status
from starlette.concurrency import run_in_threadpool

from config import get_settings
from services.autonomous_exploration.manager import (
    ExplorationAlreadyRunningError,
    ExplorationConfigError,
    manager,
)
from services.autonomous_exploration.cell_constants import UNKNOWN
from services.autonomous_exploration.degraded_mode import parse_blind_cameras
from services.autonomous_exploration.params import SPEED_MAX, SPEED_MIN, ExplorationParams, rot_for_speed
from services.camera_mapping.projection import GridSpec
from services.manual_control.manager import manual_manager
from services.camera_mapping.render import (
    belief_layer_overlay,
    colour_layer_overlay,
    probability_layer_overlay,
    to_png,
    topdown_image,
)

LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/exploration", tags=["exploration"])


def _status_payload() -> dict:
    """Status sesji wzbogacony o tryb pracy backendu (real/mock) — frontend to pokazuje."""
    settings = get_settings()
    return {
        **manager.get_status(),
        "mode": "mock" if settings.is_mock else "real",
        "vision": "on" if settings.vision else "off",
        "blind_cameras": parse_blind_cameras(settings.blind_cameras),
    }


@router.post("/start")
async def start_exploration(params: Optional[ExplorationParams] = None) -> dict:
    settings = get_settings()
    if manual_manager.is_running():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Działa tryb manualny — zakończ go przed misją poszukiwania.",
        )
    effective = params or ExplorationParams()
    if "v_max" in effective.model_fields_set:
        if not SPEED_MIN <= effective.v_max <= SPEED_MAX:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Prędkość poza zakresem {SPEED_MIN:.2f}–{SPEED_MAX:.2f} m/s.",
            )
        if "v_rot_max" not in effective.model_fields_set:
            effective = effective.model_copy(update={"v_rot_max": rot_for_speed(effective.v_max)})
    if not settings.vision:
        # Bez vision nie liczymy P(obiekt) — wątek kamer mapuje tylko kolory.
        effective = effective.model_copy(update={"object_probability": False})
    blind = parse_blind_cameras(settings.blind_cameras)
    if blind and not effective.blind_cameras:
        # Tryb awaryjny włączony w .env (BLIND_CAMERAS) — obowiązuje każdą misję.
        effective = effective.model_copy(update={"blind_cameras": blind})
    try:
        manager.start(
            params=effective,
            hostname=settings.spot_hostname,
            username=settings.spot_username,
            password=settings.spot_password,
            estop_name=settings.estop_name,
            estop_timeout_sec=settings.estop_timeout_sec,
        )
    except ExplorationAlreadyRunningError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ExplorationConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    return _status_payload()


@router.post("/stop")
async def stop_exploration() -> dict:
    was_active = await run_in_threadpool(manager.stop)
    if not was_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Brak aktywnej sesji eksploracji."
        )
    return _status_payload()


class SpeedRequest(BaseModel):
    v_max: float = Field(ge=SPEED_MIN, le=SPEED_MAX, description="Max prędkość liniowa misji [m/s].")


@router.post("/speed")
async def set_exploration_speed(req: SpeedRequest) -> dict:
    """Suwak prędkości w aplikacji: działa w trakcie misji, od następnej komendy ruchu."""
    if not manager.set_speed(req.v_max):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Brak aktywnej sesji eksploracji.")
    return _status_payload()


@router.get("/status")
async def get_exploration_status() -> dict:
    return _status_payload()


@router.get("/capture")
async def mission_capture() -> dict:
    """Zrzut wszystkich kamer z końca misji (ekran wyniku): przy znalezieniu obiektu kamera, która go
    widzi, ma zaznaczony obiekt (object_camera). available=false, gdy zrzutu nie ma."""
    capture = manager.get_capture()
    if capture is None:
        return {
            "available": False,
            "found": False,
            "taken_at": None,
            "object_camera": None,
            "target": None,
            "cameras": [],
            "probability_cameras": [],
        }
    return capture.to_dict()


@router.get("/capture/{source}.jpg")
async def mission_capture_image(source: str, layer: str = Query("photo", pattern="^(photo|probability)$")) -> Response:
    """layer=photo: zdjęcie; layer=probability: to samo ujęcie z mapą cieplną P(obiekt) (VISION=on)."""
    capture = manager.get_capture()
    frames = None
    if capture is not None:
        frames = capture.probability_frames if layer == "probability" else capture.frames
    jpeg = frames.get(source) if frames is not None else None
    if jpeg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Brak zrzutu kamery '{source}'.")
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/map.png")
async def exploration_map(
    layer: str = Query("occupancy", pattern="^(occupancy|colour|probability|belief)$"),
    crop: bool = True,
    mark_row: Optional[int] = None,
    mark_col: Optional[int] = None,
) -> Response:
    """Mapa SLAM (siatka zajętości z Local Grid) z robotem, trajektorią, ścieżką A* i celem —
    to samo co rysuje aplikacja, ale jako PNG do przeglądarki. layer=colour / probability / belief
    dokłada warstwę z wątku kamer (gdy ma dane; belief = mapa przeszukania L(c)). Paleta i orientacja (+y w górę) jak w aplikacji."""
    snapshot = manager.get_latest_snapshot()
    if snapshot is None or snapshot.cells is None or snapshot.origin_xy is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Brak mapy — uruchom eksplorację i poczekaj na pierwszą iterację.",
        )
    grid = GridSpec(snapshot.origin_xy[0], snapshot.origin_xy[1], snapshot.half_extent, snapshot.resolution)

    worker = manager.get_camera_worker()
    camera_state = worker.get_state() if worker is not None else None
    overlay = weight = None
    cameras = {}
    # Kadr wspólny dla wszystkich warstw (znane komórki siatki + widziane przez kamery), żeby
    # mapy wyświetlane obok siebie miały identyczny kadr i skalę.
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

    def render() -> bytes:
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
            mark=(mark_row, mark_col) if mark_row is not None and mark_col is not None else None,
        )
        return to_png(image)

    return Response(await run_in_threadpool(render), media_type="image/png", headers={"Cache-Control": "no-store"})


@router.websocket("/stream")
async def stream_exploration(websocket: WebSocket) -> None:
    await websocket.accept()
    LOGGER.info("WebSocket /exploration/stream connected from %s", websocket.client.host if websocket.client else "?")
    settings = get_settings()
    interval = 1.0 / max(0.5, settings.stream_rate_hz)

    last_iteration = -1
    last_status: Optional[str] = None

    try:
        # Status początkowy, by frontend od razu wiedział, w jakim stanie jest backend.
        initial = _status_payload()
        await websocket.send_json({"type": "status", **initial})
        last_status = initial["status"]

        while True:
            state = _status_payload()
            current_status = state["status"]

            if current_status != last_status:
                await websocket.send_json({"type": "status", **state})
                last_status = current_status

            snapshot = manager.get_latest_snapshot()
            if snapshot is not None and snapshot.iteration != last_iteration:
                # Snapshot niesie status zamrożony w chwili publikacji przez silnik, więc
                # bywa nieaktualny — np. po Stopie ostatnia opublikowana klatka wciąż mówi
                # "running". Stemplujemy ją stanem autorytatywnym, inaczej frontend cofa
                # się do "running" i blokuje przycisk Start (także po reconnectcie, bo ten
                # sam stary snapshot jest odtwarzany każdemu nowemu klientowi).
                message = snapshot.to_message()
                message["status"] = current_status
                await websocket.send_json(message)
                last_iteration = snapshot.iteration

            # Uwaga: po zakończeniu sesji NIE zamykamy strumienia. Zamknięcie powodowało
            # pętlę reconnectów po stronie aplikacji (hook łączy się ponownie po każdym
            # close, a licznik backoffu zeruje się po udanym onopen). Status końcowy
            # poleciał już wyżej przy zmianie stanu; socket zostaje gotowy na kolejny start.
            await asyncio.sleep(interval)
    except WebSocketDisconnect:
        LOGGER.info("WebSocket /exploration/stream disconnected.")
    except Exception:  # noqa: BLE001
        LOGGER.exception("Błąd w strumieniu WebSocket eksploracji.")
    finally:
        try:
            await websocket.close()
        except RuntimeError:
            pass
