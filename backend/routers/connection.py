"""Dane połączenia ze Spotem ustawiane z aplikacji (ekran „Połączenie ze Spotem” w web/).

GET  /connection -> adres i użytkownik z konfiguracji (.env), bez hasła.
POST /connection -> sprawdza logowanie do robota (bez ruszania nim: tylko authenticate + time sync)
                    i dopiero po udanym logowaniu podmienia dane w ustawieniach procesu.
Kolejne misje (/exploration/start, /diagnostics/hello-spot) biorą dane z get_settings(), więc od razu
używają nowych. Zmiana żyje do restartu backendu; plik .env zostaje bez zmian.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from config import get_settings
from services.autonomous_exploration.manager import manager
from services.manual_control.manager import manual_manager

LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/connection", tags=["connection"])


class ConnectionRequest(BaseModel):
    hostname: str
    username: str
    password: str = ""  # puste = zostaw hasło, które backend już ma


def _payload() -> dict:
    settings = get_settings()
    return {
        "hostname": settings.spot_hostname,
        "username": settings.spot_username,
        "has_password": bool(settings.spot_password),
        "mode": "mock" if settings.is_mock else "real",
    }


@router.get("")
async def get_connection() -> dict:
    return _payload()


def _check_login(hostname: str, username: str, password: str) -> None:
    from services.autonomous_exploration.spot_client import connect_robot

    connect_robot(hostname, username, password)


@router.post("")
async def set_connection(req: ConnectionRequest) -> dict:
    settings = get_settings()
    hostname = req.hostname.strip()
    username = req.username.strip()
    password = req.password or settings.spot_password
    if not (hostname and username and password):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Podaj adres robota, użytkownika i hasło.")
    if manager.is_running() or manual_manager.is_running():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Nie można zmienić połączenia w trakcie misji.")

    if not settings.is_mock:  # w trybie mock backend nie łączy się z robotem
        try:
            await run_in_threadpool(_check_login, hostname, username, password)
        except Exception as exc:  # noqa: BLE001 - każdy błąd SDK to „nie udało się połączyć”
            LOGGER.warning("Logowanie do Spota %s nie powiodło się: %r", hostname, exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Nie udało się połączyć ze Spotem pod {hostname}: {exc}",
            ) from exc

    settings.spot_hostname = hostname
    settings.spot_username = username
    settings.spot_password = password
    LOGGER.info("Połączenie ze Spotem ustawione z aplikacji: %s (użytkownik %s).", hostname, username)
    return _payload()
