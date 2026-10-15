"""SAM (Segment Anything) — maska obiektu z kliknięć (punkty) i/lub prostokąta.

Skopiowane z prob_map_poc/propose_masks.py (klasa Segmenter + clean_mask).
"""

from __future__ import annotations

import threading
import warnings
from typing import Optional, Sequence

import cv2
import numpy as np
import torch
from transformers import SamModel, SamProcessor

warnings.filterwarnings("ignore", message=".*point_pad_value.*")  # nieszkodliwe ostrzeżenie SAM w transformers

SAM_MODEL = "facebook/sam-vit-base"

Point = tuple[float, float, int]  # (x, y, etykieta: 1 = obiekt, 0 = tło)


def clean_mask(mask: np.ndarray, min_island: float = 0.02, max_hole: float = 0.05) -> np.ndarray:
    """Usuwa drobinki (< min_island pola maski) i wypełnia dziury (< max_hole pola maski).

    Maski SAM błyszczących / teksturowanych obiektów mają ich dużo.
    """
    area = mask.sum()
    if area == 0:
        return mask
    out = mask.copy()
    for value, limit in ((True, min_island), (False, max_hole)):
        n, labels, stats, _ = cv2.connectedComponentsWithStats((out == value).astype(np.uint8), connectivity=8)
        for i in range(1, n):
            x, y, w, h, component_area = stats[i]
            touches_border = x == 0 or y == 0 or x + w == out.shape[1] or y + h == out.shape[0]
            if component_area < limit * area and (value or not touches_border):  # "dziury" przy krawędzi to tło
                out[labels == i] = not value
    return out


class Segmenter:
    """SAM z cache osadzenia ostatniego obrazu (kolejne kliknięcia na tym samym zdjęciu są szybkie)."""

    def __init__(self, model_name: str = SAM_MODEL) -> None:
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.processor = SamProcessor.from_pretrained(model_name)
        self.model = SamModel.from_pretrained(model_name).to(self.device).eval()
        self._cache_key: Optional[str] = None
        self._cache = None
        self._lock = threading.Lock()

    def _embed(self, key: str, image: np.ndarray):
        if key != self._cache_key:
            pixels = self.processor(images=image, return_tensors="pt")["pixel_values"].to(self.device)
            self._cache_key, self._cache = key, self.model.get_image_embeddings(pixels)
        return self._cache

    @torch.inference_mode()
    def candidates(
        self,
        key: str,
        image: np.ndarray,
        points: Sequence[Point] = (),
        box: Optional[Sequence[float]] = None,
        multimask: bool = True,
    ) -> tuple[np.ndarray, np.ndarray]:
        """(maski (n, H, W) bool, przewidywane IoU (n,))."""
        with self._lock:
            embedding = self._embed(key, image)
            kwargs = {}
            if points:
                kwargs["input_points"] = [[[[x, y] for x, y, _ in points]]]
                kwargs["input_labels"] = [[[int(label) for _, _, label in points]]]
            if box is not None:
                kwargs["input_boxes"] = [[list(map(float, box))]]
            inputs = self.processor(images=image, return_tensors="pt", **kwargs).to(self.device)
            inputs.pop("pixel_values")
            out = self.model(image_embeddings=embedding, multimask_output=multimask, **inputs)
            masks = self.processor.image_processor.post_process_masks(
                out.pred_masks.cpu(), inputs["original_sizes"].cpu(), inputs["reshaped_input_sizes"].cpu()
            )[0][0]
            return masks.numpy(), out.iou_scores[0, 0].float().cpu().numpy()

    def segment(self, key: str, image: np.ndarray, points: Sequence[Point]) -> np.ndarray:
        """Edycja ręczna: jedno kliknięcie jest niejednoznaczne, więc SAM daje 3 maski i bierzemy najlepszą."""
        single = len(points) == 1
        masks, scores = self.candidates(key, image, points, multimask=single)
        return clean_mask(masks[int(scores.argmax())] if single else masks[0])
