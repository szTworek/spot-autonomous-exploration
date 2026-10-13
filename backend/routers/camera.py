"""Endpointy debugowe mapowania kamer: piksel <-> komórka siatki i obrazy PNG do przeglądarki.

Współrzędne pikseli (u, v) dotyczą oryginalnego, NIEOBRÓCONEGO obrazu z kamery (przednie kamery
Spota są zamontowane bokiem, więc ich obraz jest obrócony o ~90°).
Podgląd w przeglądarce: GET /exploration/camera/view
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import HTMLResponse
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


@router.get("/view", response_class=HTMLResponse)
async def camera_view() -> str:
    """Strona debugowa: widok z góry + nakładki wszystkich kamer, klik = rzutowanie piksela."""
    return _VIEW_HTML


_VIEW_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Camera mapping</title>
<style>
body{font-family:system-ui,sans-serif;background:#18181b;color:#e4e4e7;margin:16px}
img{border:1px solid #3f3f46;max-width:100%;display:block}
.row{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-start}
.cam{flex:0 1 640px} .cam img{cursor:crosshair}
pre{background:#27272a;padding:8px;white-space:pre-wrap;margin:0 0 8px}
</style></head><body>
<h2>Camera mapping (PoC)</h2>
<p>Map layer <select id="layer">
<option value="colour">camera colours</option>
<option value="probability">P(object): blue 0 &rarr; red 1</option>
</select> Camera mode <select id="mode">
<option value="occupancy">occupancy: green FREE, red OCCUPIED, blue UNKNOWN</option>
<option value="grid">grid: map cells + 1 m lines drawn into the image</option>
<option value="probability">P(object) heatmap</option>
</select> <label><input type="checkbox" id="auto" checked> auto refresh</label>
&mdash; click a camera image to project that pixel onto the grid (magenta = that cell).</p>
<div class="row"><img id="topdown" alt="no data yet">
<div style="flex:1;min-width:320px"><pre id="status">loading...</pre><pre id="result">click result</pre></div></div>
<div class="row" id="cams" style="margin-top:16px"></div>
<script>
const base = location.pathname.replace(/\\/view$/, '');
const query = new URLSearchParams(location.search);  // np. ?layer=probability&mode=probability
for (const id of ['layer', 'mode']) { if (query.get(id)) document.getElementById(id).value = query.get(id); }
let mark = null, clicked = {};
async function refresh() {
  const t = Date.now();
  const st = await fetch(base + '/status').then(r => r.ok ? r.json() : null).catch(() => null);
  document.getElementById('status').textContent = st ? JSON.stringify({
    cycle: st.cycle, rate_hz: st.rate_hz, last_cycle: st.last_cycle, observed_cells: st.observed_cells,
    match_last: st.match_last, match_running: st.match_running, object_probability: st.object_probability,
    errors_total: st.errors_total, last_error: st.last_error}, null, 1) : 'Camera mapping not running - start exploration.';
  if (!st || !st.cycle) return;
  const m = mark ? `&mark_row=${mark.row}&mark_col=${mark.col}` : '';
  const layer = document.getElementById('layer').value;
  document.getElementById('topdown').src = `${base}/topdown.png?layer=${layer}&t=${t}${m}`;
  const mode = document.getElementById('mode').value;
  for (const name of st.last_cycle.cameras_ok) {
    let img = document.getElementById('cam-' + name);
    if (!img) {
      const div = document.createElement('div');
      div.className = 'cam';
      div.textContent = name;
      img = document.createElement('img');
      img.id = 'cam-' + name;
      img.addEventListener('click', (e) => project(name, img, e));
      div.appendChild(img);
      document.getElementById('cams').appendChild(div);
    }
    const p = clicked[name] ? `&u=${clicked[name][0]}&v=${clicked[name][1]}` : '';
    img.src = `${base}/${name}/overlay.png?mode=${mode}&t=${t}${m}${p}`;
  }
}
async function project(name, img, e) {
  const u = Math.round(e.offsetX * img.naturalWidth / img.clientWidth);
  const v = Math.round(e.offsetY * img.naturalHeight / img.clientHeight);
  const r = await fetch(`${base}/${name}/project`, {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify({u, v})});
  const data = await r.json();
  document.getElementById('result').textContent = JSON.stringify(data, null, 1);
  clicked = {[name]: [u, v]};
  mark = data.grid_cell || null;
  refresh();
}
document.getElementById('mode').onchange = refresh;
document.getElementById('layer').onchange = refresh;
setInterval(() => { if (document.getElementById('auto').checked) refresh(); }, 2000);
refresh();
</script></body></html>
"""
