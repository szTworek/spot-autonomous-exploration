"""Tryb manualny w mocku: bez robota. Sesja udaje łączenie i wstawanie, a komendy tylko loguje.
Kamer nie udaje — aplikacja pokazuje placeholdery (endpoint live.mjpg odpowiada 404)."""

from __future__ import annotations

import logging
import time

from services.manual_control.session import (
    STATUS_CONNECTING,
    STATUS_RUNNING,
    STATUS_STOPPED,
    ManualCommand,
    ManualParams,
    ManualSessionBase,
)

LOGGER = logging.getLogger(__name__)

_CONNECT_DELAY_S = 1.5  # logowanie, silniki, wstawanie


class MockManualSession(ManualSessionBase):
    def __init__(self, params: ManualParams) -> None:
        super().__init__(params)

    def _run_inner(self) -> None:
        self._set_status(STATUS_CONNECTING)
        if self._stop_event.wait(_CONNECT_DELAY_S):
            self._set_status(STATUS_STOPPED)
            return
        self._set_status(STATUS_RUNNING)
        last_logged = 0.0
        while not self._stop_event.wait(1.0 / self.params.rate_hz):
            vel = self.get_velocity()
            if ManualCommand.is_moving(vel) and time.monotonic() - last_logged > 1.0:
                LOGGER.info("Mock manual: vx=%.2f vy=%.2f rot=%.2f", vel["vx"], vel["vy"], vel["rot"])
                last_logged = time.monotonic()
        self._set_status(STATUS_STOPPED)
