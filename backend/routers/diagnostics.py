"""Endpointy diagnostyczne: ping backendu i uruchomienie Hello Spot."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from starlette.concurrency import run_in_threadpool

from config import get_settings
from services.autonomous_exploration.manager import manager
from services.manual_control.manager import manual_manager
from services.hello_spot import HelloSpotAlreadyRunningError, run_hello_spot

router = APIRouter(prefix="/diagnostics", tags=["diagnostics"])


@router.get("/ping")
async def ping() -> dict:
    mode = "mock" if get_settings().is_mock else "real"
    return {"ok": True, "message": f"pong ({mode})", "mode": mode}


@router.post("/hello-spot")
async def hello_spot() -> dict:
    if manager.is_running() or manual_manager.is_running():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Nie można uruchomić Hello Spot podczas eksploracji ani trybu manualnego.",
        )

    settings = get_settings()
    try:
        return await run_in_threadpool(
            run_hello_spot,
            settings.spot_hostname,
            settings.spot_username,
            settings.spot_password,
            settings.estop_name,
            settings.estop_timeout_sec,
        )
    except HelloSpotAlreadyRunningError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Hello Spot nie powiódł się: {exc}",
        ) from exc
