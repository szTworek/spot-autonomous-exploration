"""Dziennik misji do CSV: jeden wiersz na każdy przejazd (eksperyment z search_beta).

Pliki (logs/ jest w .gitignore):
- backend/logs/exploration_runs.csv — każda misja z robotem,
- backend/logs/experiments/<id>.csv — tylko przejazdy danego eksperymentu (experiment.py).
Nagłówek dopisywany przy pierwszym zapisie; kolejne misje dopisują wiersze na końcu. Plik ze starym
nagłówkiem (inne kolumny) jest odkładany obok jako *.old-<data>.csv, żeby kolumny się nie rozjechały.
Czasy liczone od chwili, gdy robot wstał i ruszyła pętla (status running), w sekundach.
"""

from __future__ import annotations

import csv
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)

LOGS_DIR = Path(__file__).resolve().parents[2] / "logs"
RUN_LOG_PATH = LOGS_DIR / "exploration_runs.csv"
EXPERIMENTS_DIR = LOGS_DIR / "experiments"

COLUMNS = (
    "started_at",  # data i godzina startu (lokalnie)
    "experiment_id",
    "run_index",
    "outcome",  # found / exhausted (koniec bez znalezienia) / timeout (limit czasu) / stopped / error
    "duration_s",  # start -> koniec szukania (bez powrotu na start)
    "t_found_s",  # start -> FOUND (puste, gdy nie znaleziono)
    "t_first_belief_s",  # start -> pierwsza mapa przeszukania z kamer (wcześniej planowanie z beta = 0)
    "search_beta",
    "goal_strategy",
    "control",
    "v_max",
    "search_time_limit_s",
    "found_x",  # środek znalezionego obiektu w odom [m] — do odrzucenia fałszywych FOUND
    "found_y",
    "found_p",
    "path_length_m",  # długość trasy szukania (bez powrotu)
    "verify_targets",  # ile razy robot dostał nowy cel weryfikacji (podejrzane skupiska)
    "iterations",
    "returned_home",  # True = robot wrócił na start (eksperyment), False = powrót się nie udał, puste = bez powrotu
    "return_s",  # czas powrotu na start
    "home_error_m",  # odległość od punktu startu po powrocie
    "home_yaw_error_deg",
    "start_x",  # pozycja startu w ramce vision — punkt powrotu dla kolejnych przejazdów
    "start_y",
    "start_yaw",
    "dry_run",
    "error",
)

_lock = threading.Lock()


def experiment_csv_path(experiment_id: str) -> Path:
    return EXPERIMENTS_DIR / f"{experiment_id}.csv"


def experiment_meta_path(experiment_id: str) -> Path:
    """Tytuł, typ (beta / speed) i ustawienia eksperymentu (experiment.py)."""
    return EXPERIMENTS_DIR / f"{experiment_id}.json"


# Mapy przejazdu z końca szukania (przed powrotem na start): logs/experiments/<id>/run-01-map.png itd.
RUN_FILES = {"map": "map.png", "belief": "belief.png", "data": "data.npz"}


def experiment_run_file(experiment_id: str, run_index: int, kind: str) -> Path:
    """kind: map (mapa zajętości), belief (mapa prawdopodobieństwa = mapa przeszukania L(c)),
    data (npz: cells, search_log_odds, probability, trajectory... — do własnych rysunków)."""
    return EXPERIMENTS_DIR / experiment_id / f"run-{run_index:02d}-{RUN_FILES[kind]}"


def _header_matches(path: Path) -> bool:
    with path.open(newline="", encoding="utf-8") as handle:
        return next(csv.reader(handle), None) == list(COLUMNS)


def append_run(row: dict[str, Any], path: Path = RUN_LOG_PATH) -> None:
    """Dopisuje wiersz; brakujące kolumny zostają puste, błąd zapisu tylko loguje (nie psuje misji)."""
    try:
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 0 and not _header_matches(path):
                old = path.with_name(f"{path.stem}.old-{datetime.now():%Y%m%d-%H%M%S}{path.suffix}")
                path.rename(old)
                LOGGER.warning("Inne kolumny w %s — stary plik przeniesiony do %s.", path.name, old.name)
            new_file = not path.exists() or path.stat().st_size == 0
            with path.open("a", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=COLUMNS, extrasaction="ignore")
                if new_file:
                    writer.writeheader()
                writer.writerow({key: "" if row.get(key) is None else row[key] for key in COLUMNS})
        LOGGER.info("Zapisano przejazd do %s: %s", path, {k: row.get(k) for k in ("outcome", "duration_s", "search_beta")})
    except Exception:  # noqa: BLE001 - dziennik nie może zepsuć zakończenia misji
        LOGGER.warning("Nie udało się zapisać przejazdu do %s.", path, exc_info=True)
