"""Endpointy debugowe mapowania kamer: piksel <-> komórka siatki i obrazy PNG do przeglądarki.

Współrzędne pikseli (u, v) dotyczą oryginalnego, NIEOBRÓCONEGO obrazu z kamery (przednie kamery
Spota są zamontowane bokiem, więc ich obraz jest obrócony o ~90°).
Podgląd w przeglądarce: panel GET /debug
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from services.autonomous_exploration.manager import manager
from services.camera_mapping.projection import ViewProjection
from services.camera_mapping.render import (
    colour_layer_overlay,
    overlay_image,
    probability_layer_overlay,
    to_png,
    topdown_image,
    view_jpeg,
)
from services.camera_mapping.worker import CameraMappingState, CameraMappingWorker

router = APIRouter(prefix="/exploration/camera", tags=["camera"])

_NO_CACHE = {"Cache-Control": "no-store"}


class PixelRequest(BaseModel):
    u: int = Field(ge=0, description="Kolumna piksela w oryginalnym (nieobróconym) obrazie.")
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
    return Response(view_jpeg(projection.view), media_type="image/jpeg", headers=_NO_CACHE)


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

    def render() -> bytes:
        image = overlay_image(
            projection,
            state.grid,
            worker.latest_cell_map(),
            mode=mode,
            mark_cell=_mark(mark_row, mark_col),
            mark_pixel=(u, v) if u is not None and v is not None else None,
            probability=probability,
        )
        return to_png(image)

    return Response(await run_in_threadpool(render), media_type="image/png", headers=_NO_CACHE)


@router.post("/{source}/project")
async def camera_project(source: str, pixel: PixelRequest) -> dict:
    """Piksel -> punkt w odom -> komórka siatki (głębia, a bez niej ray cast)."""
    worker = _worker()
    try:
        return await run_in_threadpool(worker.project, source, pixel.u, pixel.v)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Brak kamery {exc}.") from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


@router.get("/cell/{row}/{col}")
async def camera_cell(row: int, col: int) -> dict:
    """Komórka -> piksele najnowszych zdjęć, które w nią trafiają."""
    worker = _worker()
    try:
        return await run_in_threadpool(worker.cell_pixels, row, col)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


@router.get("/view")
async def camera_view() -> RedirectResponse:
    """Dawna strona podglądu — teraz część panelu /debug."""
    return RedirectResponse("/debug")
