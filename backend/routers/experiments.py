"""Eksperymenty (beta / prędkość): start / stop / stan serii przejazdów, wyniki CSV i mapy przejazdów."""

from __future__ import annotations

import csv
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from config import get_settings
from routers.exploration import launch_mission
from services.autonomous_exploration.engine import BACKEND_DIR
from services.autonomous_exploration.experiment import (
    ExperimentAlreadyRunningError,
    ExperimentConfig,
    experiment_runner,
)
from services.autonomous_exploration.manager import manager
from services.autonomous_exploration.params import ExplorationParams
from services.autonomous_exploration.run_log import (
    EXPERIMENTS_DIR,
    RUN_FILES,
    experiment_csv_path,
    experiment_meta_path,
    experiment_run_file,
)
from services.manual_control.manager import manual_manager

router = APIRouter(prefix="/experiments", tags=["experiments"])

_ID = re.compile(r"^[0-9A-Za-z_-]{1,64}$")


def _object_model_path() -> Path:
    path = Path(ExplorationParams().object_model_path)
    return path if path.is_absolute() else BACKEND_DIR / path


@router.get("/state")
async def experiment_state() -> dict:
    return experiment_runner.get_state()


@router.post("/start")
async def start_experiment(config: ExperimentConfig) -> dict:
    if not get_settings().vision:
        raise HTTPException(status.HTTP_409_CONFLICT, "Eksperyment wymaga backendu z VISION=on (szukanie obiektu).")
    if not _object_model_path().exists():
        raise HTTPException(status.HTTP_409_CONFLICT, "Brak modelu obiektu — zbuduj go ze zdjęć i masek.")
    if manual_manager.is_running():
        raise HTTPException(status.HTTP_409_CONFLICT, "Działa tryb manualny — zakończ go przed eksperymentem.")
    if manager.is_running():
        raise HTTPException(status.HTTP_409_CONFLICT, "Trwa misja — zakończ ją przed eksperymentem.")
    try:
        return experiment_runner.start(config, launch_mission)
    except ExperimentAlreadyRunningError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post("/stop")
async def stop_experiment() -> dict:
    if not await run_in_threadpool(experiment_runner.stop):
        raise HTTPException(status.HTTP_409_CONFLICT, "Żaden eksperyment nie trwa.")
    return experiment_runner.get_state()


@router.get("/files")
async def experiment_files() -> list[dict]:
    """Zapisane eksperymenty (logs/experiments/*.csv), najnowsze pierwsze."""
    if not EXPERIMENTS_DIR.exists():
        return []
    out = []
    for path in sorted(EXPERIMENTS_DIR.glob("*.csv"), reverse=True):
        with path.open(newline="", encoding="utf-8") as handle:
            rows = max(0, sum(1 for _ in csv.reader(handle)) - 1)
        meta = _meta(path.stem)
        out.append(
            {
                "id": path.stem,
                "title": meta.get("title") or "",
                "kind": meta.get("kind") or "beta",
                "rows": rows,
                "modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
            }
        )
    return out


def _meta(experiment_id: str) -> dict:
    """Tytuł i typ z <id>.json; eksperymenty sprzed typów (bez pliku) to eksperymenty beta bez tytułu."""
    path = experiment_meta_path(experiment_id)
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}


def _number(value: str) -> Optional[float]:
    try:
        return float(value) if value not in ("", None) else None
    except ValueError:
        return None


@router.get("/{experiment_id}/runs")
async def experiment_runs(experiment_id: str) -> dict:
    """Zapisany eksperyment: tytuł, typ i przejazdy (z CSV) w formacie jak runs w /experiments/state + czy są mapy."""
    path = _csv_or_404(experiment_id)
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    kind = _meta(experiment_id).get("kind") or "beta"
    out = []
    for row in rows:
        index = int(_number(row.get("run_index", "")) or 0)
        beta, v_max = _number(row.get("search_beta", "")), _number(row.get("v_max", ""))
        out.append(
            {
                "index": index,
                "value": v_max if kind == "speed" else beta,
                "beta": beta,
                "v_max": v_max,
                "status": "done",
                "outcome": row.get("outcome") or None,
                "t_found_s": _number(row.get("t_found_s", "")),
                "duration_s": _number(row.get("duration_s", "")),
                "path_length_m": _number(row.get("path_length_m", "")),
                "verify_targets": _number(row.get("verify_targets", "")),
                "returned_home": {"True": True, "False": False}.get(row.get("returned_home", "")),
                "return_s": _number(row.get("return_s", "")),
                "home_error_m": _number(row.get("home_error_m", "")),
                "error": row.get("error") or None,
                "has_maps": index > 0 and experiment_run_file(experiment_id, index, "map").exists(),
            }
        )
    meta = _meta(experiment_id)
    return {"id": experiment_id, "title": meta.get("title") or "", "kind": kind, "runs": out}


@router.get("/{experiment_id}/runs/{run_index}/{kind}")
async def experiment_run_file_endpoint(experiment_id: str, run_index: int, kind: str) -> FileResponse:
    """kind: map.png (mapa), belief.png (mapa prawdopodobieństwa), data.npz (surowe tablice)."""
    _check_id(experiment_id)
    by_name = {name: key for key, name in RUN_FILES.items()}
    if kind not in by_name or not 1 <= run_index <= 999:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nieznany plik przejazdu.")
    path = experiment_run_file(experiment_id, run_index, by_name[kind])
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Brak map tego przejazdu.")
    media = "image/png" if kind.endswith(".png") else "application/octet-stream"
    return FileResponse(path, media_type=media, filename=f"eksperyment-{experiment_id}-{path.name}")


def _check_id(experiment_id: str) -> None:
    if not _ID.match(experiment_id):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Niepoprawne id eksperymentu.")


def _csv_or_404(experiment_id: str) -> Path:
    _check_id(experiment_id)
    path = experiment_csv_path(experiment_id)
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Brak wyników tego eksperymentu (jeszcze żaden przejazd?).")
    return path


@router.get("/{experiment_id}.csv")
async def experiment_csv(experiment_id: str) -> FileResponse:
    path = _csv_or_404(experiment_id)
    return FileResponse(path, media_type="text/csv", filename=f"eksperyment-{experiment_id}.csv")
