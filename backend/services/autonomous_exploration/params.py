"""Parametry sesji eksploracji (zastępują argparse / SimpleNamespace z CLI)."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# Zakres prędkości misji ustawianej suwakiem w aplikacji [m/s] (POST /exploration/speed).
SPEED_MIN = 0.10
SPEED_MAX = 0.50


class ExplorationParams(BaseModel):
    """Parametry pętli eksploracji.

    Wartości domyślne odpowiadają CLI run_exploration.py.
    Połączenie z robotem (hostname/login) nie jest tutaj — bierze się z konfiguracji backendu.
    """

    period: float = Field(default=0.25, gt=0.0, description="Okres pętli sterującej [s].")
    max_iter: int = Field(default=10_000, ge=1, description="Maks. liczba iteracji pętli.")
    resolution: float = Field(default=0.1, gt=0.0, description="Rozmiar komórki [m].")
    half_extent: float = Field(default=20.0, gt=0.0, description="Połowa rozmiaru mapy wokół startu [m].")
    occupied_max_dist: float = Field(
        default=0.20, gt=0.0, description="Próg zajętości obstacle_distance [m]."
    )
    robot_radius: float = Field(default=0.0, ge=0.0, description="Inflacja przeszkód [m].")
    explore_w_unknown: float = Field(default=2.0, description="Waga sąsiadów UNKNOWN w rankingu frontierów.")
    explore_w_size: float = Field(default=0.5, description="Waga rozmiaru klastra frontier.")
    explore_w_dist: float = Field(default=0.35, description="Waga kary dystansu od robota.")
    recent_goals_max: int = Field(default=40, ge=1, description="Ile ostatnich celów pamiętać.")
    recent_block_radius_cells: int = Field(
        default=12, ge=0, description="Promień Chebysheva blokowania ostatnich celów (0=wyłączone)."
    )
    v_max: float = Field(default=0.35, gt=0.0, description="Max |prędkość liniowa| [m/s].")
    k_rot: float = Field(default=1.2, description="Wzmocnienie P dla yaw.")
    v_rot_max: float = Field(default=0.65, gt=0.0, description="Max |prędkość kątowa| [rad/s].")
    lookahead: float = Field(default=0.4, gt=0.0, description="Min. dystans do podcelu na ścieżce [m].")
    arrival_threshold: float = Field(
        default=0.35, gt=0.0, description="Dystans do celu frontier wyzwalający replan [m]."
    )
    stand_timeout: float = Field(default=10.0, gt=0.0, description="Timeout blocking_stand [s].")
    dry_run: bool = Field(
        default=False,
        description="Bez power/stand/wysyłania prędkości — tylko mapa i logika (nadal lease + sieć).",
    )
    verbose: bool = Field(default=False, description="Szczegółowe logowanie SDK / pętli.")

    # --- Mapowanie kamer (osobny wątek: kolor + głębia -> komórki tej samej siatki) ---
    camera_mapping: bool = Field(default=True, description="Uruchom wątek mapowania kamer.")
    camera_period: float = Field(default=1.0, gt=0.0, description="Okres cyklu kamer [s].")
    camera_preview_hz: float = Field(
        default=10.0,
        ge=0.0,
        description="Podgląd kamer na żywo (same JPEG-i, bez głębi, ~1.3 MB/s przy 10) [kl./s]; 0 = wyłączony.",
    )
    camera_sources: list[str] = Field(
        default_factory=lambda: ["frontleft", "frontright", "left", "right", "back"],
        description="Kamery (źródła <kamera>_fisheye_image + <kamera>_depth_in_visual_frame).",
    )
    blind_cameras: list[Literal["frontleft", "frontright", "left", "right", "back"]] = Field(
        default_factory=list,
        description="Tryb awaryjny: uszkodzone kamery. Robot nie idzie w ich ślepy sektor "
        "(najpierw się obraca), a wątek kamer ich nie odpytuje. Puste = normalna praca.",
    )
    camera_min_depth: float = Field(default=0.3, gt=0.0, description="Min. głębia punktu [m].")
    camera_max_depth: float = Field(
        default=3.5, gt=0.0, description="Max. głębia punktu [m] (zasięg stereo ~4 m)."
    )
    object_probability: bool = Field(
        default=True,
        description="P(obiekt) z modelu prob_map_poc dla każdego piksela -> warstwa siatki "
        "(wymaga requirements-vision.txt; bez nich wątek kamer działa tylko z kolorem).",
    )
    object_model_path: str = Field(
        default="models/object_model.pkl",
        description="Plik object_model.pkl (ścieżka względna liczona od katalogu backend/).",
    )

    # --- Sterowanie: auto = silnik planuje i jedzie sam; manual = robot jedzie według komend z aplikacji
    # (tryb manualny z szukaniem przedmiotu), a silnik tylko mapuje, liczy P(obiekt) i wykrywa obiekt. ---
    control: Literal["auto", "manual"] = Field(default="auto", description="auto = eksploracja, manual = joystick.")
    manual_sender_hz: float = Field(
        default=10.0, ge=0.0, description="control=manual: komendy ruchu z osobnego wątku [Hz]; 0 = co iterację pętli."
    )

    # --- Wybór celu sterowany mapą przeszukania (search_goals.py, PROBABILITY_SEARCH_PLAN.md) ---
    goal_strategy: Literal["frontier", "belief"] = Field(
        default="frontier",
        description="frontier = dotychczasowy ranking frontierów; belief = punkty widokowe oceniane "
        "szansą wykrycia obiektu na sekundę (mapa przeszukania z kamer).",
    )
    search_beta: float = Field(
        default=1.0, ge=0.0, le=1.0, description="0 = zysk geometryczny (nieznane komórki), 1 = zysk z mapy przeszukania."
    )
    search_replan_period: float = Field(default=5.0, gt=0.0, description="Okresowy replan w trybie belief [s].")
    search_hysteresis: float = Field(
        default=0.8, gt=0.0, le=1.0, description="Obecny cel zostaje, dopóki jest wart >= tyle x najlepszy."
    )
    search_t_look: float = Field(default=2.0, gt=0.0, description="Stała czasu w mianowniku użyteczności [s].")
    detector_p_d_max: float = Field(
        default=0.7, gt=0.0, le=1.0, description="Szansa trafienia detektora z bliska (do kalibracji, faza 1)."
    )
    detector_r_good: float = Field(default=1.8, gt=0.0, description="Do tej odległości pełna skuteczność [m].")
    detector_r_max: float = Field(default=3.5, gt=0.0, description="Od tej odległości detektor nic nie widzi [m].")
    detector_p_fa: float = Field(
        default=0.02, gt=0.0, lt=1.0, description="Fałszywy alarm na komórkę i spojrzenie (do kalibracji)."
    )
    belief_p0: float = Field(default=0.01, gt=0.0, lt=1.0, description="Prior 'obiekt w komórce' dla P_cell.")

    # --- Eksperymenty (experiment.py): limit czasu, powrót na start, oznaczenie przejazdu w CSV ---
    search_time_limit: Optional[float] = Field(
        default=None, gt=0.0, description="Limit czasu szukania [s]; po nim misja kończy się bez znalezienia."
    )
    return_home: bool = Field(
        default=False, description="Po końcu szukania (znaleziony / brak celów / limit czasu) wróć na punkt startu."
    )
    home_vision_pose: Optional[tuple[float, float, float]] = Field(
        default=None,
        description="Punkt powrotu (x, y, yaw) w ramce vision; None = miejsce startu tej misji. "
        "Ramka vision (odometria wizualna) dryfuje mniej niż odom między kolejnymi misjami.",
    )
    home_tolerance: float = Field(default=0.15, gt=0.0, description="Powrót: dopuszczalna odległość od startu [m].")
    home_yaw_tolerance_deg: float = Field(
        default=5.0, gt=0.0, description="Powrót: dopuszczalny błąd orientacji względem startu [deg]."
    )
    return_home_timeout: float = Field(default=300.0, gt=0.0, description="Powrót: limit czasu [s].")
    experiment_id: Optional[str] = Field(default=None, description="Id eksperymentu (kolumna w CSV).")
    run_index: Optional[int] = Field(default=None, ge=1, description="Numer przejazdu w eksperymencie.")


def rot_for_speed(v_max: float) -> float:
    """Max prędkość obrotu dla danej prędkości liniowej: ta sama proporcja co w wartościach domyślnych."""
    fields = ExplorationParams.model_fields
    return float(fields["v_rot_max"].default) * v_max / float(fields["v_max"].default)
