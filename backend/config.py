"""Konfiguracja backendu (zmienne środowiskowe / plik .env)."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Ustawienia czytane z .env / zmiennych środowiskowych.

    Dane logowania do Spota są wymagane do startu eksploracji (zawsze prawdziwy robot).
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
