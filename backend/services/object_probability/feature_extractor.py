"""Gęste cechy DINOv2: siatka (rows, cols, C) znormalizowanych wektorów, jeden na łatkę 14x14 px.

Skopiowane z prob_map_poc/feature_extractor.py (bez funkcji pomocniczych CLI i benchmarku).
"""

from __future__ import annotations

from typing import Optional

import numpy as np
import torch
import torch.nn.functional as F
from transformers import AutoModel

DEFAULT_MODEL = "facebook/dinov2-with-registers-base"
DEFAULT_RESOLUTION = 448  # krótszy bok przed podziałem na łatki (448 / 14 = 32 łatki)

_IMAGENET_MEAN = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
_IMAGENET_STD = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)


class FeatureExtractor:
    def __init__(self, model_name: str = DEFAULT_MODEL, device: Optional[str] = None) -> None:
        self.model_name = model_name
        self.device = torch.device(device or ("cuda" if torch.cuda.is_available() else "cpu"))
        self.model = AutoModel.from_pretrained(model_name).to(self.device).eval()
        self.patch_size = self.model.config.patch_size
        self.num_registers = getattr(self.model.config, "num_register_tokens", 0)
        self.dim = self.model.config.hidden_size
        # Połowiczna precyzja na GPU ~2x szybciej bez widocznej straty jakości.
        self.dtype = torch.float16 if self.device.type == "cuda" else torch.float32
        self.model.to(self.dtype)

    def grid_size(self, height: int, width: int, resolution: int = DEFAULT_RESOLUTION) -> tuple[int, int]:
        """Rozmiar siatki łatek (rows, cols) dla obrazu o danym rozmiarze."""
        scale = resolution / min(height, width)
        rows = max(1, round(height * scale / self.patch_size))
        cols = max(1, round(width * scale / self.patch_size))
        return rows, cols

    def _preprocess(self, rgb: np.ndarray, resolution: int) -> tuple[torch.Tensor, int, int]:
        if rgb.ndim == 2:
            rgb = np.repeat(rgb[:, :, None], 3, axis=2)
        rows, cols = self.grid_size(rgb.shape[0], rgb.shape[1], resolution)
        x = torch.from_numpy(np.array(rgb[:, :, :3])).to(self.device)  # kopia: obrazy z PIL są tylko do odczytu
        x = x.permute(2, 0, 1).unsqueeze(0).float() / 255.0
        x = F.interpolate(
            x,
            size=(rows * self.patch_size, cols * self.patch_size),
            mode="bilinear",
            align_corners=False,
            antialias=True,
        )
        x = (x - _IMAGENET_MEAN.to(self.device)) / _IMAGENET_STD.to(self.device)
        return x.to(self.dtype), rows, cols

    @torch.inference_mode()
    def extract(self, rgb: np.ndarray, resolution: int = DEFAULT_RESOLUTION) -> torch.Tensor:
        """(rows, cols, C) float32 na self.device, wektory znormalizowane L2."""
        pixels, rows, cols = self._preprocess(rgb, resolution)
        tokens = self.model(pixel_values=pixels).last_hidden_state  # (1, 1 + R + N, C)
        patches = tokens[0, 1 + self.num_registers:].float()  # bez CLS i tokenów rejestrów
        patches = F.normalize(patches, dim=-1)
        return patches.reshape(rows, cols, self.dim)
