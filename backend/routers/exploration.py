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


def _status_payload() -> dict:
    """Status sesji wzbogacony o tryb pracy backendu (real/mock) — frontend to pokazuje."""
    settings = get_settings()
    return {**manager.get_status(), "mode": "mock" if settings.is_mock else "real"}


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
            mock=settings.is_mock,
            mock_loop=settings.mock_loop,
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


@router.get("/status")
async def get_exploration_status() -> dict:
    return _status_payload()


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
