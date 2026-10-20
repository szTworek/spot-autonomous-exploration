"""Konfiguracja backendu (zmienne środowiskowe / plik .env)."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Ustawienia czytane z .env / zmiennych środowiskowych.

    Dane logowania do Spota są wymagane do startu eksploracji w trybie `real`.
    W trybie `mock` backend nie łączy się z robotem — odtwarza nagraną sesję.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Tryb pracy: "real" (prawdziwy Spot) albo "mock" (nagranie z JSON) ---
    spot_mode: str = "real"
    mock_loop: bool = False

    # --- Vision: warstwa P(obiekt) z modelu (wymaga requirements-vision.txt i GPU) ---
    # off = kamery mapują tylko kolory, obiekt nie jest wykrywany.
    vision: bool = False

    # --- Tryb awaryjny: uszkodzone kamery, np. "frontright" (lista po przecinku) ---
    # Puste = normalna praca. Włączać świadomie, tylko gdy kamera Spota nie działa.
    blind_cameras: str = ""

    # --- Połączenie z robotem Spot ---
    spot_hostname: str = ""
    spot_username: str = ""
    spot_password: str = ""

    # --- E-Stop ---
    estop_timeout_sec: float = 5.0
    estop_name: str = "InzynierkaBackendEstop"

    # --- Streaming live mapy (WebSocket) ---
    stream_rate_hz: float = 5.0

    # --- CORS (frontend mobile) ---
    cors_origins: str = "*"

    @property
    def cors_origin_list(self) -> list[str]:
        stripped = self.cors_origins.strip()
        if not stripped:
            return ["*"]
        return [origin.strip() for origin in stripped.split(",") if origin.strip()]

    @property
    def spot_credentials_present(self) -> bool:
        return bool(self.spot_hostname and self.spot_username and self.spot_password)

    @property
    def is_mock(self) -> bool:
        return self.spot_mode.strip().lower() == "mock"


@lru_cache
def get_settings() -> Settings:
    return Settings()
