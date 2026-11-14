"""Warsztat modelu obiektu w przeglądarce (sekcja "Reference photos" panelu /debug).

Zdjęcia referencyjne (wgrane albo zrobione kamerą Spota) -> automatyczne propozycje masek ->
poprawki kliknięciami (SAM) -> budowa modelu -> podmiana modelu w działającym wątku kamer.
Odpowiednik prob_map_poc/app.py; logika jest w services/object_probability/workbench.py.
"""

from __future__ import annotations

import io
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, RedirectResponse
import numpy as np
from PIL import Image
from pydantic import BaseModel

from services.autonomous_exploration.manager import manager
from services.camera_mapping.upright import to_upright
from services.object_probability.workbench import ObjectModelWorkbench, Point, WorkbenchBusyError

BACKEND_DIR = Path(__file__).resolve().parents[1]

# Ten sam plik modelu, którego domyślnie używa wątek kamer (ExplorationParams.object_model_path).
workbench = ObjectModelWorkbench(BACKEND_DIR / "object_references", BACKEND_DIR / "models" / "object_model.pkl")

router = APIRouter(prefix="/object-model", tags=["object-model"])

_NO_CACHE = {"Cache-Control": "no-store"}


class ProposeRequest(BaseModel):
    redo: bool = False  # też ponownie dla wcześniej zaproponowanych (ręcznie poprawionych nigdy)


class MaskRequest(BaseModel):
    name: str
    points: list[Point] = []
    empty: bool = False  # "na tym zdjęciu nie ma obiektu"


class CaptureRequest(BaseModel):
    source: str  # kamera, np. "frontleft"


def _image_path(name: str) -> Path:
    try:
        return workbench.store.image_path(name)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Nieznane zdjęcie {name}") from exc


def _run_job(job, *args):
    """Wywołuje zadanie warsztatu i tłumaczy jego błędy na kody HTTP."""
    try:
        return job(*args)
    except WorkbenchBusyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Nieznane zdjęcie {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ImportError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Brak zależności wizyjnych (pip install -r requirements-vision.txt): {exc}",
        ) from exc


def _mask_png(mask) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(mask.astype("uint8") * 255).save(buffer, format="PNG")
    return buffer.getvalue()


@router.get("")
async def object_model_page() -> RedirectResponse:
    """UI jest sekcją panelu /debug (static/object_model.js)."""
    return RedirectResponse("/debug#object-model")


@router.get("/api/state")
async def object_model_state() -> dict:
    worker = manager.get_camera_worker()
    camera_state = worker.get_state() if worker is not None else None
    return {
        **workbench.state(),
        "spot_cameras": sorted(camera_state.projections) if camera_state is not None else [],
        "camera_model": worker.get_status()["object_probability"] if worker is not None else None,
    }


@router.post("/api/upload")
async def upload_reference(request: Request, name: str = "image.jpg") -> dict:
    try:
        saved, duplicate = workbench.store.add_bytes(await request.body(), name)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"name": saved, "duplicate": duplicate}


@router.post("/api/capture")
async def capture_reference(req: CaptureRequest) -> dict:
    """Zapisuje najnowsze zdjęcie z kamery Spota jako referencję — klatkę z podglądu na żywo
    (to, co widać na stronie), a bez podglądu ostatnią klatkę wątku mapowania.

    Zapisywany jest obraz obrócony do pionu — w tej orientacji model widzi obraz na żywo
    (services/camera_mapping/upright.py), tak jak zdjęcia przedmiotu z telefonu.
    """
    name = f"spot_{req.source}_{time.strftime('%Y%m%d_%H%M%S')}"
    preview = manager.get_camera_preview()
    frame = preview.latest(req.source) if preview is not None else None
    if frame is not None:
        rgb = np.asarray(Image.open(io.BytesIO(frame.jpeg)).convert("RGB"))
        saved, duplicate = workbench.store.add(Image.fromarray(to_upright(rgb, req.source)), name)
        return {"name": saved, "duplicate": duplicate}

    worker = manager.get_camera_worker()
    camera_state = worker.get_state() if worker is not None else None
    if camera_state is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Brak obrazów z kamer — uruchom eksplorację (np. dry run).",
        )
    projection = camera_state.projections.get(req.source)
    if projection is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Brak kamery {req.source}.")
    saved, duplicate = workbench.store.add(Image.fromarray(to_upright(projection.view.rgb, req.source)), name)
    return {"name": saved, "duplicate": duplicate}


@router.post("/api/propose")
def propose_masks(req: ProposeRequest) -> dict:
    return {"proposed": _run_job(workbench.propose, req.redo)}


@router.get("/references/{name}")
async def reference_image(name: str) -> FileResponse:
    return FileResponse(_image_path(name))


@router.get("/masks/{name}")
async def reference_mask(name: str) -> FileResponse:
    _image_path(name)
    path = workbench.store.mask_path(name)
    if not path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Brak maski.")
    return FileResponse(path, headers=_NO_CACHE)


@router.post("/api/segment")
def segment_mask(req: MaskRequest) -> Response:
    """Podgląd maski z kliknięć (nic nie zapisuje)."""
    mask = _run_job(workbench.segment, req.name, req.points)
    return Response(_mask_png(mask), media_type="image/png")


@router.post("/api/save")
def save_mask(req: MaskRequest) -> dict:
    _run_job(workbench.save, req.name, req.points, req.empty)
    return {"ok": True}


@router.delete("/api/images/{name}")
async def delete_reference(name: str) -> dict:
    _image_path(name)
    workbench.store.delete(name)
    return {"ok": True}


@router.post("/api/build")
def build_model() -> dict:
    """Buduje model i — jeśli trwa sesja z wątkiem kamer — podmienia go przed kolejnym cyklem."""
    result = _run_job(workbench.build)
    worker = manager.get_camera_worker()
    reloaded = worker is not None and worker.is_alive()
    if reloaded:
        worker.reload_probability_model()
    return {**result, "reloaded_live": reloaded}
