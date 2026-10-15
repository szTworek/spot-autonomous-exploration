"""Logi backendu: bufor do podglądu w przeglądarce (/debug), konsola i plik logs/backend.log.

Handlery są podpięte do root loggera, więc łapią logi modułów backendu i bosdyn (eksploracja,
wątek kamer, model P(obiekt)). Logi żądań HTTP idą przez logger uvicorn, który nie propaguje
do root — dzięki temu odpytywanie strony co 2 s nie zalewa bufora ani pliku.

Konsola jest dodawana tutaj, bo bosdyn.client.util.setup_logging() (wołane przez silnik)
dokłada swój handler konsoli tylko wtedy, gdy root nie ma żadnego handlera.
"""

from __future__ import annotations

import logging
import logging.handlers
import threading
from collections import deque
from datetime import datetime
from pathlib import Path

_CAPACITY = 500
_FORMAT = "%(asctime)s - %(levelname)s - %(message)s"  # jak w bosdyn.client.util.setup_logging
LOG_FILE = Path(__file__).resolve().parents[1] / "logs" / "backend.log"


class RingBufferHandler(logging.Handler):
    def __init__(self, capacity: int = _CAPACITY) -> None:
        super().__init__(level=logging.INFO)
        self._records: deque[dict] = deque(maxlen=capacity)
        self._next_id = 1
        self._buffer_lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            if record.exc_info:
                message += "\n" + logging.Formatter().formatException(record.exc_info)
        except Exception:  # noqa: BLE001 - logowanie nie może wysypać wywołującego
            message = str(record.msg)
        with self._buffer_lock:
            self._records.append(
                {
                    "id": self._next_id,
                    "time": datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": message,
                }
            )
            self._next_id += 1

    def since(self, after_id: int = 0) -> list[dict]:
        with self._buffer_lock:
            return [r for r in self._records if r["id"] > after_id]


log_buffer = RingBufferHandler()


def install() -> None:
    """Podpina bufor, konsolę i plik do root loggera (idempotentnie), poziom INFO."""
    root = logging.getLogger()
    if log_buffer not in root.handlers:
        root.addHandler(log_buffer)
    if not any(type(h) is logging.StreamHandler for h in root.handlers):
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(console)
    if not any(isinstance(h, logging.handlers.RotatingFileHandler) for h in root.handlers):
        LOG_FILE.parent.mkdir(exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            LOG_FILE, maxBytes=2_000_000, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(file_handler)
    if root.level > logging.INFO or root.level == logging.NOTSET:
        root.setLevel(logging.INFO)
