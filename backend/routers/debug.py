"""Panel debugowania backendu w przeglądarce (strona: GET /debug).

Start/stop eksploracji bez aplikacji, mapa SLAM na żywo, warstwy i nakładki kamer, logi.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

from config import get_settings
from services.autonomous_exploration.manager import manager
from services.debug_log import log_buffer

BACKEND_DIR = Path(__file__).resolve().parents[1]
STATIC_DIR = BACKEND_DIR / "static"

router = APIRouter(prefix="/debug", tags=["debug"])


@router.get("")
async def debug_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "debug.html")


@router.get("/logs")
async def debug_logs(after: int = 0) -> dict:
    """Logi backendu o id > after (strona dociąga tylko nowe)."""
    return {"records": log_buffer.since(after)}


@router.get("/info")
async def debug_info() -> dict:
    """Konfiguracja i gotowość: robot, zależności wizyjne, model obiektu, wątek kamer."""
    settings = get_settings()
    worker = manager.get_camera_worker()
    model_path = BACKEND_DIR / "models" / "object_model.pkl"
    return {
        "spot_hostname": settings.spot_hostname,
        "spot_credentials_present": settings.spot_credentials_present,
        "vision_dependencies": all(importlib.util.find_spec(m) for m in ("torch", "transformers", "cv2", "sklearn")),
        "object_model_file": model_path.exists(),
        "session": manager.get_status(),
        "camera": worker.get_status() if worker is not None else None,
    }
