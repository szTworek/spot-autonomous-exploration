"""Warsztat modelu obiektu: zdjęcia referencyjne -> propozycje masek -> poprawki -> budowa modelu.

Odpowiednik logiki serwera prob_map_poc/app.py, bez HTTP (to robi routers/object_model.py).
DINOv2 i SAM ładują się leniwie przy pierwszym użyciu (torch jest opcjonalny dla reszty backendu).
Jednocześnie działa tylko jedno zadanie (propozycje albo budowa) — oba mocno zajmują GPU.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

import numpy as np

from .references import ReferenceStore

Point = tuple[float, float, int]  # (x, y, etykieta: 1 = obiekt, 0 = tło)


class WorkbenchBusyError(RuntimeError):
    """Inne zadanie (propozycje / budowa) jeszcze trwa."""


class ObjectModelWorkbench:
    def __init__(self, root: Path, model_path: Path) -> None:
        self.store = ReferenceStore(root)
        self.model_path = model_path
        self._job_lock = threading.Lock()
        self._tools_lock = threading.Lock()
        self._extractor: Optional[Any] = None
        self._segmenter: Optional[Any] = None

    # --- Modele (leniwie) ---

    def _tools(self) -> tuple[Any, Any]:
        """(FeatureExtractor, Segmenter) — ładowane raz, przy pierwszym zadaniu."""
        with self._tools_lock:
            if self._extractor is None:
                from .feature_extractor import FeatureExtractor
                from .segmenter import Segmenter

                self._extractor = FeatureExtractor()
                self._segmenter = Segmenter()
            return self._extractor, self._segmenter

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        if not self._job_lock.acquire(blocking=False):
            raise WorkbenchBusyError("Inne zadanie (propozycje / budowa) jeszcze trwa.")
        try:
            yield
        finally:
            self._job_lock.release()

    # --- Stan ---

    def state(self) -> dict:
        return {
            "images": self.store.state(),
            "model": self.model_path.exists(),
            "busy": self._job_lock.locked(),
        }

    # --- Zadania ---

    def propose(self, redo: bool = False) -> list[str]:
        """Proponuje maski dla zdjęć bez maski (redo: także dla wcześniej zaproponowanych;
        ręcznie poprawione nigdy nie są nadpisywane). Zwraca nazwy zapisanych masek."""
        from .mask_proposals import propose

        names = self.store.names()
        if len(names) < 2:
            raise ValueError("Dodaj co najmniej 2 zdjęcia obiektu.")
        todo = [n for n in names if not self.store.has_mask(n) or (redo and self.store.is_proposed(n))]
        if not todo:
            return []
        with self._exclusive():
            extractor, segmenter = self._tools()
            # W propozycjach biorą udział wszystkie zdjęcia (obiekt = to, co mają wspólne).
            images = [self.store.load_rgb(n) for n in names]
            results = propose(images, extractor, segmenter, keys=[self.store.cache_key(n) for n in names])
            for name, (mask, confidence) in zip(names, results):
                if name in todo:
                    self.store.write_mask(name, mask, proposal_confidence=confidence)
        return todo

    def segment(self, name: str, points: Sequence[Point]) -> np.ndarray:
        """Maska z kliknięć (podgląd w edytorze — nic nie zapisuje)."""
        if not points:
            raise ValueError("Brak kliknięć.")
        _, segmenter = self._tools()
        return segmenter.segment(self.store.cache_key(name), self.store.load_rgb(name), list(points))

    def save(self, name: str, points: Sequence[Point], empty: bool = False) -> None:
        """Zapisuje maskę poprawioną ręcznie (empty = zdjęcie bez obiektu)."""
        if empty:
            mask = np.zeros(self.store.load_rgb(name).shape[:2], dtype=bool)
        elif points:
            mask = self.segment(name, points)
        else:
            raise ValueError("Najpierw kliknij na obiekt.")
        self.store.write_mask(name, mask)

    def build(self) -> dict:
        """Buduje model do self.model_path. Zwraca {"summary": ..., "log": ...}."""
        from .model_builder import build

        with self._exclusive():
            extractor, _ = self._tools()
            lines: list[str] = []
            summary = build(self.store, self.model_path, extractor, log=lines.append)
        return {"summary": summary, "log": "\n".join(lines)}
