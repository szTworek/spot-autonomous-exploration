"""Tryb manualny: start/stop sesji i sterowanie prędkością przez WebSocket.

POST /manual/start   -> łączy się ze Spotem, włącza silniki, robot wstaje (status connecting -> running).
                        {"search": true} (wymaga VISION=on i zbudowanego modelu przedmiotu): sterowanie
                        z szukaniem przedmiotu — sesja działa w silniku eksploracji (control="manual"), więc
                        mapa, P(obiekt), wykrycie obiektu i zrzut kamer idą tymi samymi endpointami co w misji
                        (/exploration/stream, /exploration/map.png, /exploration/camera/..., /exploration/capture)
POST /manual/stop    -> zatrzymuje robota, zwalnia lease (zwykłą sesję albo tę z szukaniem)
GET  /manual/status  -> stan sesji
WS   /manual/control -> aplikacja wysyła {"type": "velocity", "vx", "vy", "rot"} (każde w [-1, 1],
                        vx = przód, vy = w lewo, rot = obrót w lewo), ~10 razy/s, póki trzyma sterowanie;
                        serwer odsyła {"type": "status", ...} przy każdej zmianie i co sekundę.
Kamery: te same endpointy co w eksploracji, /exploration/camera/{source}/frame.jpg (aplikacja)
i /exploration/camera/{source}/live.mjpg (panel /debug).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, status
from starlette.concurrency import run_in_threadpool

from config import get_settings
from services.autonomous_exploration.degraded_mode import parse_blind_cameras
from services.manual_control.manager import ManualBusyError, ManualConfigError, manual_manager
from services.autonomous_exploration.params import ExplorationParams
from services.manual_control.session import ManualParams

LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/manual", tags=["manual"])

_STATUS_PERIOD_S = 1.0


@router.post("/start")
async def start_manual(params: Optional[ManualParams] = None) -> dict:
    settings = get_settings()
    effective = params or ManualParams()
    if effective.search:
        return await _start_with_search()
    blind = parse_blind_cameras(settings.blind_cameras)
    if blind and not effective.blind_cameras:
        effective = effective.model_copy(update={"blind_cameras": blind})
    try:
        manual_manager.start(
            effective,
            settings.spot_hostname,
            settings.spot_username,
            settings.spot_password,
            settings.estop_name,
            settings.estop_timeout_sec,
        )
    except ManualBusyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ManualConfigError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return manual_manager.get_status()


async def _start_with_search() -> dict:
    from routers.exploration import start_exploration  # import tu: routers/exploration importuje manual_manager

    if not get_settings().vision:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Szukanie przedmiotu wymaga backendu z VISION=on.",
        )
    if manual_manager.is_running():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Tryb manualny już działa.")
    await start_exploration(ExplorationParams(goal_strategy="belief", control="manual"))
    manual_manager.mark_search_started()
    return manual_manager.get_status()


@router.post("/stop")
async def stop_manual() -> dict:
    if not await run_in_threadpool(manual_manager.stop_any):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Tryb manualny nie działa.")
    return manual_manager.get_status()


@router.get("/status")
async def manual_status() -> dict:
    return manual_manager.get_status()


@router.websocket("/control")
async def manual_control(websocket: WebSocket) -> None:
    await websocket.accept()
    LOGGER.info("WebSocket /manual/control connected from %s", websocket.client.host if websocket.client else "?")

    async def push_status() -> None:
        last: Optional[tuple] = None
        elapsed = _STATUS_PERIOD_S
        while True:
            state = manual_manager.get_status()
            key = (state["status"], state["error"])
            if key != last or elapsed >= _STATUS_PERIOD_S:
                await websocket.send_json({"type": "status", **state})
                last = key
                elapsed = 0.0
            await asyncio.sleep(0.2)
            elapsed += 0.2

    sender = asyncio.create_task(push_status())
    try:
        while True:
            data = await websocket.receive_json()
            if not isinstance(data, dict) or data.get("type") != "velocity":
                continue
            try:
                vx, vy, rot = float(data.get("vx", 0)), float(data.get("vy", 0)), float(data.get("rot", 0))
            except (TypeError, ValueError):
                continue
            manual_manager.set_velocity(vx, vy, rot)
    except WebSocketDisconnect:
        LOGGER.info("WebSocket /manual/control disconnected.")
    except Exception:  # noqa: BLE001
        LOGGER.exception("Błąd w WebSocket trybu manualnego.")
    finally:
        sender.cancel()
        # Rozłączona aplikacja = robot staje od razu (deadman i tak zatrzymałby go za chwilę).
        manual_manager.set_velocity(0.0, 0.0, 0.0)
        try:
            await websocket.close()
        except RuntimeError:
            pass
