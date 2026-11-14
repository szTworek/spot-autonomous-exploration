"""Eksperymenty na robocie: seria misji z jednego punktu startu, po każdej powrót na start.

Dwa typy (ExperimentConfig.kind):
- beta  — zmienia się search_beta (values), prędkość stała (v_max),
- speed — zmienia się prędkość misji v_max (values), beta stała (beta).

Przejazd k: misja goal_strategy=belief z parametrami przejazdu, limitem czasu szukania i
return_home=True. Silnik po końcu szukania (FOUND / brak celów / limit czasu) zapisuje mapy
przejazdu, wraca na punkt startu i dopisuje wiersz do logs/experiments/<id>.csv (run_log.py).
Punkt startu to pozycja robota na początku pierwszego przejazdu w ramce vision; kolejne przejazdy
wracają właśnie tam. Model obiektu jest ten sam dla wszystkich przejazdów (zbudowany z obecnych
masek przed startem). Tytuł, typ i ustawienia: logs/experiments/<id>.json.

Eksperyment staje, gdy przejazd skończy się błędem, zatrzymaniem albo robot nie wróci na start —
kolejny przejazd nie wystartowałby wtedy z tego samego miejsca.
"""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from datetime import datetime
from typing import Callable, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from .manager import manager
from .params import SPEED_MAX, SPEED_MIN, ExplorationParams
from .run_log import experiment_csv_path, experiment_meta_path, experiment_run_file

LOGGER = logging.getLogger(__name__)

# 5 wartości mniej więcej równo w [0.5, 0.95] (np.linspace(0.5, 0.95, 5) zaokrąglone do 0.01).
DEFAULT_BETAS = (0.5, 0.61, 0.73, 0.84, 0.95)
DEFAULT_SPEEDS = (0.2, 0.3, 0.4, 0.5)
MAX_VALUES = 20

# Kolumny wyniku przejazdu pokazywane w aplikacji (pełny wiersz jest w CSV).
_RESULT_KEYS = (
    "outcome",
    "t_found_s",
    "duration_s",
    "path_length_m",
    "verify_targets",
    "found_x",
    "found_y",
    "found_p",
    "returned_home",
    "return_s",
    "home_error_m",
    "home_yaw_error_deg",
    "error",
)


class ExperimentConfig(BaseModel):
    title: str = Field(default="", max_length=120, description="Tytuł eksperymentu (do listy wyników i pliku .json).")
    kind: Literal["beta", "speed"] = Field(default="beta", description="Która wielkość się zmienia między przejazdami.")
    values: list[float] = Field(
        default_factory=lambda: list(DEFAULT_BETAS),
        min_length=1,
        max_length=MAX_VALUES,
        description="Wartości zmienianej wielkości: beta (0–1) albo prędkość [m/s].",
    )
    beta: float = Field(default=0.84, ge=0.0, le=1.0, description="Stała beta (eksperyment prędkości).")
    v_max: Optional[float] = Field(default=None, gt=0.0, description="Stała prędkość [m/s] (eksperyment beta); None = domyślna.")
    repeats: int = Field(default=1, ge=1, le=10, description="Ile razy powtórzyć całą listę wartości.")
    shuffle: bool = Field(default=False, description="Losowa kolejność przejazdów (w każdym powtórzeniu osobno).")
    time_limit_s: float = Field(default=600.0, gt=0.0, le=3600.0, description="Limit czasu szukania [s].")
    pause_s: float = Field(default=3.0, ge=0.0, le=120.0, description="Postój na starcie między przejazdami [s].")

    @model_validator(mode="after")
    def _values_in_range(self) -> "ExperimentConfig":
        if self.kind == "beta" and any(not 0.0 <= v <= 1.0 for v in self.values):
            raise ValueError("beta musi być w zakresie 0–1.")
        if self.kind == "speed" and any(not SPEED_MIN <= v <= SPEED_MAX for v in self.values):
            raise ValueError(f"Prędkość musi być w zakresie {SPEED_MIN:.2f}–{SPEED_MAX:.2f} m/s.")
        if self.v_max is not None and not SPEED_MIN <= self.v_max <= SPEED_MAX:
            raise ValueError(f"Prędkość musi być w zakresie {SPEED_MIN:.2f}–{SPEED_MAX:.2f} m/s.")
        self.title = self.title.strip()
        return self

    def run_params(self, value: float) -> tuple[float, Optional[float]]:
        """(search_beta, v_max) przejazdu z daną wartością zmienianej wielkości."""
        if self.kind == "speed":
            return self.beta, value
        return value, self.v_max


def build_plan(config: ExperimentConfig, seed: int) -> list[float]:
    rng = random.Random(seed)
    plan: list[float] = []
    for _ in range(config.repeats):
        block = list(config.values)
        if config.shuffle:
            rng.shuffle(block)
        plan.extend(block)
    return plan


class ExperimentAlreadyRunningError(RuntimeError):
    """Próba startu, gdy eksperyment już trwa."""


class ExperimentRunner:
    """Jeden eksperyment naraz; pętla przejazdów w osobnym wątku, API tylko czyta stan."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._state: dict = {"id": None, "status": "idle", "error": None, "runs": [], "current": None}

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def get_state(self) -> dict:
        with self._lock:
            state = dict(self._state)
            state["runs"] = [dict(run) for run in self._state["runs"]]
            return state

    def start(self, config: ExperimentConfig, launch: Callable[[ExplorationParams], None]) -> dict:
        """launch = routers.exploration.launch_mission (ustawienia backendu, dane logowania)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise ExperimentAlreadyRunningError("Eksperyment już trwa.")
            experiment_id = datetime.now().strftime("%Y%m%d-%H%M%S")
            seed = int(time.time())
            plan = build_plan(config, seed)
            started_at = datetime.now().isoformat(timespec="seconds")
            runs = []
            for k, value in enumerate(plan):
                beta, v_max = config.run_params(value)
                runs.append({"index": k + 1, "value": value, "beta": beta, "v_max": v_max, "status": "pending", "started_at": None})
            self._stop.clear()
            self._state = {
                "id": experiment_id,
                "title": config.title,
                "kind": config.kind,
                "status": "running",
                "error": None,
                "config": config.model_dump(),
                "seed": seed,
                "started_at": started_at,
                "finished_at": None,
                "csv": experiment_csv_path(experiment_id).name,
                "current": None,
                "home": None,
                "runs": runs,
            }
            self._thread = threading.Thread(
                target=self._run, args=(experiment_id, plan, config, launch), name="experiment", daemon=True
            )
        self._write_meta(experiment_id, config, seed, started_at, plan)
        with self._lock:
            self._thread.start()
        LOGGER.info("Eksperyment %s (%s, %s): %d przejazdów, wartości = %s.", experiment_id, config.kind, config.title or "bez tytułu", len(plan), plan)
        return self.get_state()

    def stop(self) -> bool:
        """Zatrzymuje eksperyment razem z bieżącą misją; False, gdy nic nie trwa."""
        if not self.is_running():
            return False
        self._stop.set()
        manager.stop()
        return True

    @staticmethod
    def _write_meta(experiment_id: str, config: ExperimentConfig, seed: int, started_at: str, plan: list[float]) -> None:
        path = experiment_meta_path(experiment_id)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            meta = {"id": experiment_id, "started_at": started_at, "seed": seed, "plan": plan, **config.model_dump()}
            path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001 - brak metadanych nie zatrzymuje eksperymentu
            LOGGER.warning("Nie udało się zapisać %s.", path, exc_info=True)

    # --- wątek eksperymentu ---

    def _set(self, **fields) -> None:
        with self._lock:
            self._state.update(fields)

    def _set_run(self, k: int, **fields) -> None:
        with self._lock:
            self._state["runs"][k].update(fields)

    def _finish(self, status: str, error: Optional[str] = None) -> None:
        with self._lock:
            self._state.update(status=status, error=error, current=None, finished_at=datetime.now().isoformat(timespec="seconds"))
            for run in self._state["runs"]:
                if run["status"] in ("pending", "running"):
                    run["status"] = "skipped" if run["status"] == "pending" else "done"
        if error:
            LOGGER.error("Eksperyment zatrzymany: %s", error)
        else:
            LOGGER.info("Eksperyment zakończony (%s).", status)

    def _run(
        self,
        experiment_id: str,
        plan: list[float],
        config: ExperimentConfig,
        launch: Callable[[ExplorationParams], None],
    ) -> None:
        home: Optional[tuple[float, float, float]] = None
        label = "v" if config.kind == "speed" else "beta"
        try:
            for k, value in enumerate(plan):
                if self._stop.is_set():
                    self._finish("stopped")
                    return
                beta, v_max = config.run_params(value)
                self._set(current=k)
                self._set_run(k, status="running", started_at=datetime.now().isoformat(timespec="seconds"))
                LOGGER.info(
                    "Eksperyment %s: przejazd %d/%d, %s = %.2f (beta = %.2f, v_max = %s).",
                    experiment_id, k + 1, len(plan), label, value, beta, v_max,
                )
                extra = {"v_max": v_max} if v_max is not None else {}
                launch(
                    ExplorationParams(
                        goal_strategy="belief",
                        search_beta=beta,
                        search_time_limit=config.time_limit_s,
                        return_home=True,
                        home_vision_pose=home,
                        experiment_id=experiment_id,
                        run_index=k + 1,
                        **extra,
                    )
                )
                while not manager.wait(timeout=0.5):
                    pass  # stop() zatrzymuje też misję, więc pętla kończy się sama
                result = manager.last_run_result()
                if result is None:
                    self._set_run(k, status="done", outcome="error", error="Brak wyniku przejazdu.")
                    self._finish("error", f"Przejazd {k + 1}: brak wyniku (robot nie ruszył albo backend w trybie mock).")
                    return
                has_maps = experiment_run_file(experiment_id, k + 1, "map").exists()
                self._set_run(k, status="done", has_maps=has_maps, **{key: result.get(key) for key in _RESULT_KEYS})
                if home is None and result.get("start_x") is not None:
                    home = (float(result["start_x"]), float(result["start_y"]), float(result["start_yaw"]))
                    self._set(home=list(home))
                outcome = result.get("outcome")
                if self._stop.is_set() or outcome == "stopped":
                    self._finish("stopped")
                    return
                if outcome == "error" or result.get("returned_home") is not True:
                    reason = result.get("error") or "robot nie wrócił na start"
                    self._finish("error", f"Przejazd {k + 1} ({label} = {value:.2f}): {reason}")
                    return
                if k + 1 < len(plan) and self._stop.wait(config.pause_s):
                    self._finish("stopped")
                    return
            self._finish("finished")
        except Exception as exc:  # noqa: BLE001 - błąd startu misji kończy eksperyment z komunikatem
            LOGGER.exception("Eksperyment %s przerwany błędem.", experiment_id)
            self._finish("error", str(exc))


# Singleton współdzielony przez routery.
experiment_runner = ExperimentRunner()
