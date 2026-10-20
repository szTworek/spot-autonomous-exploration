"""Endpointy mocka ze stałymi odpowiedziami (zastępują te z routers/ o tej samej ścieżce)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse

LAYERS_DIR = Path(__file__).resolve().parent / "data" / "layers"

router = APIRouter(tags=["mock"])


@router.get("/exploration/map.png")
async def exploration_map(
    layer: str = Query("occupancy", pattern="^(occupancy|colour|probability|belief)$"),
) -> FileResponse:
    return FileResponse(
        LAYERS_DIR / f"{layer}.png", media_type="image/png", headers={"Cache-Control": "no-store"}
    )


@router.post("/diagnostics/hello-spot")
async def hello_spot() -> dict:
    await asyncio.sleep(0.5)
    return {"ok": True, "message": "Mock: Hello Spot wykonany (bez robota)."}
