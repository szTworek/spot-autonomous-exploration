"""P(obiekt) dla każdego piksela obrazu — inferencja modelu obiektu.

Dla każdej łatki DINOv2:
    s_obj, s_bg = średnia top-k podobieństw cosinusowych do prototypów obiektu / tła,
    p = sigmoid(w . [s_obj, s_bg] + b)              kalibracja (model_builder.py),
    p *= sigmoid((s_obj - próg) / szerokość)        bramka z histerezą (gate.py).
Obraz jest analizowany w kilku skalach (np. 1.0 i 1.5 — małe/dalekie obiekty zajmują wtedy
więcej łatek); mapy są skalowane do rozmiaru obrazu i łączone maksimum.

Odpowiednik ProbabilityEstimator z prob_map_poc/probability_map.py.
"""

from __future__ import annotations

import pickle
from pathlib import Path
from typing import Optional, Union

import numpy as np
import torch
import torch.nn.functional as F

from .feature_extractor import FeatureExtractor
from .gate import gate_thresholds


def similarity_scores(features: torch.Tensor, obj_protos: torch.Tensor, bg_protos: torch.Tensor, topk: int) -> torch.Tensor:
    """features (N, C) znormalizowane; zwraca (N, 2) = [s_obj, s_bg] (średnia top-k podobieństw)."""

    def top_k_mean(prototypes: torch.Tensor) -> torch.Tensor:
        similarity = features @ prototypes.T
        return similarity.topk(min(topk, prototypes.shape[0]), dim=1).values.mean(dim=1)

    return torch.stack([top_k_mean(obj_protos), top_k_mean(bg_protos)], dim=1)


def calibrated_probability(
    scores: torch.Tensor, coef: torch.Tensor, intercept: float, gate: Optional[tuple[float, float]] = None
) -> torch.Tensor:
    """p = sigmoid(w . [s_obj, s_bg] + b), opcjonalnie razy bramka sigmoid((s_obj - t) / szerokość)
    ze stałym progiem (wersja bez histerezy — do kalibracji przy budowie modelu)."""
    probability = torch.sigmoid(scores @ coef + intercept)
    if gate is not None:
        threshold, width = gate
        probability = probability * torch.sigmoid((scores[:, 0] - threshold) / width)
    return probability


class ObjectProbabilityModel:
    def __init__(
        self,
        model_path: Union[str, Path],
        device: Optional[str] = None,
        extractor: Optional[FeatureExtractor] = None,
    ) -> None:
        """extractor: już załadowany DINOv2 (np. przy podmianie modelu po przebudowie) — musi
        być tym samym modelem DINOv2, z którym zbudowano plik."""
        with open(model_path, "rb") as file:
            model = pickle.load(file)
        if extractor is not None and extractor.model_name != model["dino_model"]:
            extractor = None
        self.model_path = str(model_path)
        self.extractor = extractor or FeatureExtractor(model["dino_model"], device)
        device_ = self.extractor.device
        self.obj_protos = torch.from_numpy(model["obj_protos"]).float().to(device_)
        self.bg_protos = torch.from_numpy(model["bg_protos"]).float().to(device_)
        self.coef = torch.from_numpy(model["calib_coef"]).float().to(device_)
        self.intercept = float(model["calib_intercept"])
        self.gate = model.get("gate")  # (próg, szerokość); brak w starszych modelach
        self.gate_low = model.get("gate_low")
        self.topk = int(model["topk"])
        self.resolution = int(model["resolution"])
        self.inference_scales = list(model.get("inference_scales", [1.0]))
        self.references = list(model.get("references", []))

    @property
    def device(self) -> str:
        return str(self.extractor.device)

    @torch.inference_mode()
    def _patch_probability(self, rgb: np.ndarray, resolution: int) -> torch.Tensor:
        """(rows, cols) P(obiekt) dla siatki łatek przy danym krótszym boku obrazu."""
        features = self.extractor.extract(rgb, resolution)
        rows, cols, dim = features.shape
        scores = similarity_scores(features.reshape(-1, dim), self.obj_protos, self.bg_protos, self.topk)
        probability = calibrated_probability(scores, self.coef, self.intercept).reshape(rows, cols)
        if self.gate is not None:
            _, width = self.gate
            s_obj = scores[:, 0].reshape(rows, cols)
            thresholds = gate_thresholds(s_obj.cpu().numpy(), self.gate[0], self.gate_low)
            probability = probability * torch.sigmoid((s_obj - torch.from_numpy(thresholds).to(s_obj.device)) / width)
        return probability

    @torch.inference_mode()
    def predict_pixels(self, rgb: np.ndarray) -> np.ndarray:
        """(H, W) float32 P(obiekt) w rozmiarze obrazu wejściowego."""
        height, width = rgb.shape[:2]
        maps = [
            F.interpolate(
                self._patch_probability(rgb, round(self.resolution * scale))[None, None],
                size=(height, width),
                mode="bilinear",
                align_corners=False,
            )[0, 0]
            for scale in self.inference_scales
        ]
        return torch.stack(maps).amax(dim=0).clamp(0.0, 1.0).cpu().numpy().astype(np.float32)
