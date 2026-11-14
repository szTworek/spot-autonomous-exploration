from contextlib import asynccontextmanager
import logging
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from config import get_settings
from routers import calibration, camera, connection, debug, diagnostics, experiments, exploration, manual, object_model
from services import debug_log
from services.autonomous_exploration.degraded_mode import parse_blind_cameras
from services.autonomous_exploration.manager import manager
from services.camera_mapping.calibration_log import calibration_recorder
from services.manual_control.manager import manual_manager

LOGGER = logging.getLogger("uvicorn.error")

debug_log.install()  # ostatnie logi backendu widoczne w /debug


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = get_settings()
    if cfg.is_mock:
        LOGGER.warning(
            "TRYB MOCK — backend NIE łączy się ze Spotem, odtwarza nagranie (loop=%s).",
            cfg.mock_loop,
        )
    else:
        LOGGER.info("Tryb REAL — Spot pod %s.", cfg.spot_hostname or "(brak SPOT_HOSTNAME)")
    blind = parse_blind_cameras(cfg.blind_cameras)  # literówka w .env zatrzymuje start z czytelnym błędem
    if blind:
        LOGGER.warning("TRYB AWARYJNY włączony — uszkodzone kamery: %s (BLIND_CAMERAS).", ", ".join(blind))
    yield
    # Na zamknięciu serwera zatrzymaj eksplorację (stop robota + zwolnienie lease/estop).
    manager.stop()
    manual_manager.stop()
    calibration_recorder.stop()  # domyka CSV nagrania kalibracji


app = FastAPI(title="Inzynierka backend", lifespan=lifespan)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = time.perf_counter()
    LOGGER.info("HTTP %s %s from %s", request.method, request.url.path, request.client.host if request.client else "?")
    try:
        response = await call_next(request)
    except Exception:
        elapsed_ms = (time.perf_counter() - start) * 1000
        LOGGER.exception("HTTP %s %s failed after %.1f ms", request.method, request.url.path, elapsed_ms)
        raise
    elapsed_ms = (time.perf_counter() - start) * 1000
    LOGGER.info(
        "HTTP %s %s -> %s in %.1f ms",
        request.method,
        request.url.path,
        response.status_code,
        elapsed_ms,
    )
    return response

settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

if settings.is_mock:
    # Cały mock jest w folderze backend/mock — przed routerami, żeby jego endpointy miały pierwszeństwo.
    try:
        import mock
    except ModuleNotFoundError as exc:
        raise RuntimeError("SPOT_MODE=mock, ale nie ma folderu backend/mock.") from exc
    mock.install(app, manager)

app.include_router(exploration.router)
app.include_router(camera.router)
app.include_router(object_model.router)
app.include_router(debug.router)
app.include_router(diagnostics.router)
app.include_router(connection.router)
app.include_router(manual.router)
app.include_router(experiments.router)
app.include_router(calibration.router)


@app.get("/")
def read_root():
    return RedirectResponse("/debug")
