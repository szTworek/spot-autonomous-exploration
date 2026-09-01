"""Endpointy sterowania eksploracją i strumień live mapy (WebSocket)."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, status
from starlette.concurrency import run_in_threadpool

from config import get_settings
from services.autonomous_exploration.manager import (
    ExplorationAlreadyRunningError,
    ExplorationConfigError,
    manager,
)
from services.autonomous_exploration.params import ExplorationParams

LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/exploration", tags=["exploration"])

# Statusy końcowe sesji (po nich strumień WS może się domknąć).
_TERMINAL_STATUSES = {"finished", "stopped", "error"}


@router.post("/start")
async def start_exploration(params: Optional[ExplorationParams] = None) -> dict:
    settings = get_settings()
    effective = params or ExplorationParams()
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
    return manager.get_status()


@router.post("/stop")
async def stop_exploration() -> dict:
    was_active = await run_in_threadpool(manager.stop)
    if not was_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Brak aktywnej sesji eksploracji."
        )
    return manager.get_status()


@router.get("/status")
async def get_exploration_status() -> dict:
    return manager.get_status()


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
        await websocket.send_json({"type": "status", **manager.get_status()})

        while True:
            state = manager.get_status()
            current_status = state["status"]

            if current_status != last_status:
                await websocket.send_json({"type": "status", **state})
                last_status = current_status

            snapshot = manager.get_latest_snapshot()
            if snapshot is not None and snapshot.iteration != last_iteration:
                await websocket.send_json(snapshot.to_message())
                last_iteration = snapshot.iteration

            if current_status in _TERMINAL_STATUSES:
                # Po zakończonej sesji wyślij ostatni stan i zamknij strumień.
                await websocket.send_json({"type": "status", **state})
                break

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
