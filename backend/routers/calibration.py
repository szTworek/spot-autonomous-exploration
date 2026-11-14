"""Kalibracja detektora: nagrywanie danych do estymacji P_fa i P_d (services/camera_mapping/calibration_log.py).

POST /calibration/start  -> włącza nagrywanie; dane płyną, gdy działa sesja z wykrywaniem obiektu
                            (tryb manualny z szukaniem albo misja) — aplikacja sama uruchamia sterowanie
POST /calibration/stop   -> zamyka plik
GET  /calibration/state  -> stan + pokrycie (odległość x kąt) bieżącego nagrania
GET  /calibration/files  -> zapisane nagrania (logs/calibration/*.csv), najnowsze pierwsze
GET  /calibration/{id}.csv, /calibration/{id}.json, /calibration/{id}/object.csv (scenariusz z obiektem)
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse

from config import get_settings
from services.autonomous_exploration.engine import BACKEND_DIR
from services.autonomous_exploration.params import ExplorationParams
from services.camera_mapping.calibration_log import CALIBRATION_DIR, CalibrationConfig, calibration_recorder

router = APIRouter(prefix="/calibration", tags=["calibration"])

_ID = re.compile(r"^[0-9A-Za-z_-]{1,64}$")


def _object_model_path() -> Path:
    path = Path(ExplorationParams().object_model_path)
    return path if path.is_absolute() else BACKEND_DIR / path


@router.get("/state")
async def calibration_state() -> dict:
    return calibration_recorder.get_state()


@router.post("/start")
async def start_calibration(config: CalibrationConfig) -> dict:
    if not get_settings().vision:
        raise HTTPException(status.HTTP_409_CONFLICT, "Nagrywanie wymaga backendu z VISION=on (wynik detektora p).")
    model_path = _object_model_path()
    if not model_path.exists():
        raise HTTPException(status.HTTP_409_CONFLICT, "Brak modelu obiektu — zbuduj go ze zdjęć i masek.")
    meta = {
        "object_model": {
            "path": str(model_path),
            "modified": datetime.fromtimestamp(model_path.stat().st_mtime).isoformat(timespec="seconds"),
        },
    }
    try:
        return calibration_recorder.start(config, meta)
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post("/stop")
async def stop_calibration() -> dict:
    state = calibration_recorder.stop()
    if state is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Nagrywanie nie trwa.")
    return state


@router.get("/files")
async def calibration_files() -> list[dict]:
    if not CALIBRATION_DIR.exists():
        return []
    out = []
    for path in sorted(CALIBRATION_DIR.glob("*.csv"), reverse=True):
        if path.stem.endswith("-object"):
            continue
        meta = _meta(path.stem)
        stats = meta.get("stats") or {}
        out.append(
            {
                "id": path.stem,
                "title": meta.get("title") or "",
                "scenario": meta.get("scenario") or "no_object",
                "rows": stats.get("rows"),  # None = nagranie trwa albo zostało przerwane
                "cycles": stats.get("cycles"),
                "hits": stats.get("hits"),
                "object": stats.get("object"),
                "object_position": meta.get("object_position"),
                "has_object_csv": (CALIBRATION_DIR / f"{path.stem}-object.csv").exists(),
                "size_kb": path.stat().st_size // 1024,
                "modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
            }
        )
    return out


def _meta(recording_id: str) -> dict:
    path = CALIBRATION_DIR / f"{recording_id}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}


def _file(recording_id: str, suffix: str) -> Path:
    if not _ID.match(recording_id):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Niepoprawne id nagrania.")
    path = CALIBRATION_DIR / f"{recording_id}{suffix}"
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Brak tego nagrania.")
    return path


@router.get("/{recording_id}.csv")
async def calibration_csv(recording_id: str) -> FileResponse:
    path = _file(recording_id, ".csv")
    return FileResponse(path, media_type="text/csv", filename=f"kalibracja-{recording_id}.csv")


@router.get("/{recording_id}.json")
async def calibration_json(recording_id: str) -> FileResponse:
    path = _file(recording_id, ".json")
    return FileResponse(path, media_type="application/json", filename=f"kalibracja-{recording_id}.json")


@router.get("/{recording_id}/object.csv")
async def calibration_object_csv(recording_id: str) -> FileResponse:
    path = _file(recording_id, "-object.csv")
    return FileResponse(path, media_type="text/csv", filename=f"kalibracja-{recording_id}-obiekt.csv")
