"""Zdjęcia referencyjne obiektu i ich maski (pliki na dysku, bez torch).

Układ katalogu (domyślnie backend/object_references/, w .gitignore):
    references/<nazwa>.jpg     zdjęcie obiektu (wgrane albo z kamery Spota)
    masks/<nazwa>.png          maska: biały = obiekt, czarny = tło; cała czarna = "brak obiektu"
    masks/proposals.json       {nazwa: pewność} masek zaproponowanych automatycznie (nie poprawionych)

Ten sam układ co w prob_map_poc, więc katalogi można między projektami kopiować.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image, ImageOps

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
MAX_SIDE = 2048
LOW_CONFIDENCE = 0.6  # automatyczna maska poniżej tej pewności jest oznaczana "do sprawdzenia"
DUPLICATE_DIFF = 4.0  # średnia różnica miniatur 32x32 (0-255), poniżej której zdjęcia są duplikatami


def _thumb(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("L").resize((32, 32), Image.BILINEAR), dtype=np.float32)


class ReferenceStore:
    def __init__(self, root: Path) -> None:
        self.reference_dir = root / "references"
        self.mask_dir = root / "masks"
        self.proposals_path = self.mask_dir / "proposals.json"
        self.reference_dir.mkdir(parents=True, exist_ok=True)
        self.mask_dir.mkdir(parents=True, exist_ok=True)

    # --- Zdjęcia ---

    def names(self) -> list[str]:
        return sorted(p.name for p in self.reference_dir.iterdir() if p.suffix.lower() in IMAGE_EXTS)

    def image_path(self, name: str) -> Path:
        """Ścieżka zdjęcia; KeyError dla nieznanej nazwy (chroni przed ścieżkami spoza katalogu)."""
        if name not in self.names():
            raise KeyError(name)
        return self.reference_dir / name

    def load_rgb(self, name: str) -> np.ndarray:
        return np.asarray(ImageOps.exif_transpose(Image.open(self.image_path(name))).convert("RGB"))

    def cache_key(self, name: str) -> str:
        """Klucz cache osadzeń SAM — zmienia się, gdy plik zostanie podmieniony pod tą samą nazwą."""
        return f"{name}@{self.image_path(name).stat().st_mtime_ns}"

    def add(self, image: Image.Image, name: str) -> tuple[str, bool]:
        """Zapisuje zdjęcie jako JPEG. Zwraca (nazwa, czy_duplikat) — duplikat nie jest zapisywany."""
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((MAX_SIDE, MAX_SIDE))
        duplicate = self._find_duplicate(image)
        if duplicate:
            return duplicate, True
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(name).stem).strip("_")[:60] or "image"
        out, i = self.reference_dir / f"{stem}.jpg", 1
        while out.exists():
            i += 1
            out = self.reference_dir / f"{stem}_{i}.jpg"
        image.save(out, quality=95)
        return out.name, False

    def add_bytes(self, data: bytes, name: str) -> tuple[str, bool]:
        try:
            image = Image.open(io.BytesIO(data))
            image.load()
        except Exception as exc:  # noqa: BLE001 - każdy błąd dekodowania = "to nie jest obraz"
            raise ValueError(f"{name} nie jest obrazem") from exc
        return self.add(image, name)

    def delete(self, name: str) -> None:
        self.image_path(name).unlink()
        self.mask_path(name).unlink(missing_ok=True)
        self._forget_proposal(name)

    def _find_duplicate(self, image: Image.Image) -> Optional[str]:
        thumb = _thumb(image)
        for name in self.names():
            with Image.open(self.reference_dir / name) as other:
                if np.abs(_thumb(ImageOps.exif_transpose(other)) - thumb).mean() < DUPLICATE_DIFF:
                    return name
        return None

    # --- Maski ---

    def mask_path(self, name: str) -> Path:
        return self.mask_dir / f"{Path(name).stem}.png"

    def has_mask(self, name: str) -> bool:
        return self.mask_path(name).exists()

    def write_mask(self, name: str, mask: np.ndarray, proposal_confidence: Optional[float] = None) -> None:
        """Zapisuje maskę; proposal_confidence=None oznacza maskę poprawioną ręcznie."""
        Image.fromarray(mask.astype(np.uint8) * 255).save(self.mask_path(name))
        proposals = self._proposals()
        if proposal_confidence is None:
            proposals.pop(name, None)
        else:
            proposals[name] = round(float(proposal_confidence), 3)
        self._save_proposals(proposals)

    def is_proposed(self, name: str) -> bool:
        return name in self._proposals()

    def state(self) -> list[dict]:
        proposals = self._proposals()
        images = []
        for name in self.names():
            has = self.has_mask(name)
            confidence = proposals.get(name)
            images.append(
                {
                    "name": name,
                    "mask": has,
                    "source": None if not has else ("auto" if confidence is not None else "edited"),
                    "confidence": confidence,
                    "check": has and confidence is not None and confidence < LOW_CONFIDENCE,
                }
            )
        return images

    def _proposals(self) -> dict:
        try:
            return json.loads(self.proposals_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}

    def _save_proposals(self, proposals: dict) -> None:
        self.proposals_path.write_text(json.dumps(proposals, indent=1), encoding="utf-8")

    def _forget_proposal(self, name: str) -> None:
        proposals = self._proposals()
        if proposals.pop(name, None) is not None:
            self._save_proposals(proposals)
