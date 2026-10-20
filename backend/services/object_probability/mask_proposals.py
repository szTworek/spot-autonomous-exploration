"""Automatyczne propozycje masek obiektu dla zestawu zdjęć referencyjnych (bez klikania).

Wszystkie zdjęcia pokazują ten sam obiekt, więc obiekt to to, co
  (a) powtarza się na pozostałych zdjęciach (współwystępowanie), i
  (b) nie wygląda jak krawędzie własnego zdjęcia (krawędzie to prawie zawsze tło).

Krok 1 — mapa zgrubna: łatki DINOv2 oceniane jako (a) - (b), potem 3 rundy doprecyzowania przez
         porównanie z pewnymi łatkami obiektu / tła z INNYCH zdjęć.
Krok 2 — ostra maska: mapa zgrubna daje SAM prostokąt i punkty; z kandydatów SAM wybieramy ten,
         który najlepiej zgadza się z mapą zgrubną.

Skopiowane z prob_map_poc/propose_masks.py.
"""

from __future__ import annotations

from typing import Optional, Sequence

import cv2
import numpy as np
import torch

from .feature_extractor import DEFAULT_RESOLUTION, FeatureExtractor
from .segmenter import Segmenter, clean_mask

TOPK = 5


def _topk_sim(a: torch.Tensor, b: torch.Tensor, k: int = TOPK) -> torch.Tensor:
    return (a @ b.T).topk(min(k, b.shape[0]), dim=1).values.mean(dim=1)


def _border(rows: int, cols: int, device) -> torch.Tensor:
    border = torch.zeros(rows, cols, dtype=torch.bool, device=device)
    border[0, :] = border[-1, :] = border[:, 0] = border[:, -1] = True
    return border.reshape(-1)


def _otsu(x: np.ndarray) -> float:
    x8 = np.clip((x - x.min()) / (np.ptp(x) + 1e-8) * 255, 0, 255).astype(np.uint8)
    t, _ = cv2.threshold(x8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return x.min() + t / 255 * np.ptp(x)


def coarse_scores(feature_maps: list[torch.Tensor], rounds: int = 3) -> list[np.ndarray]:
    """feature_maps: lista (rows, cols, C) znormalizowanych map. Zwraca (rows, cols) oceny; > 0 = obiekt."""
    flat = [f.reshape(-1, f.shape[-1]) for f in feature_maps]
    n = len(flat)

    # Runda 1: współwystępowanie na innych zdjęciach minus podobieństwo do krawędzi własnego zdjęcia.
    scores = []
    for i, fi in enumerate(flat):
        common = torch.stack([(fi @ flat[j].T).max(dim=1).values for j in range(n) if j != i]).mean(0)
        border = fi[_border(*feature_maps[i].shape[:2], fi.device)]
        s = common - _topk_sim(fi, border)
        scores.append((s - s.mean()) / (s.std() + 1e-6))

    # Kolejne rundy: pewne łatki obiektu / tła z INNYCH zdjęć jako prototypy (nigdy własne — obiekt
    # dotykający krawędzi pasowałby wtedy sam do siebie jako tło).
    for r in range(rounds):
        if r == 0:
            fg = [fi[s > max(_otsu(s.cpu().numpy()), 0.5)] for fi, s in zip(flat, scores)]
            bg = [fi[s < s.median()] for fi, s in zip(flat, scores)]
        else:
            fg = [fi[s > max(_otsu(s.cpu().numpy()), 0.0)] for fi, s in zip(flat, scores)]
            bg = [fi[s < 0] for fi, s in zip(flat, scores)]
        new = []
        for i, fi in enumerate(flat):
            fg_others = torch.cat([fg[j] for j in range(n) if j != i])
            bg_others = torch.cat([bg[j] for j in range(n) if j != i])
            new.append(_topk_sim(fi, fg_others) - _topk_sim(fi, bg_others))
        scores = new
    return [s.reshape(f.shape[:2]).cpu().numpy() for s, f in zip(scores, feature_maps)]


def _prompts_from_coarse(coarse: np.ndarray, max_points: int = 5):
    """Prostokąt wokół obiektu + dobrze rozłożone punkty wewnątrz (w pikselach obrazu)."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats(coarse.astype(np.uint8), connectivity=8)
    if n <= 1:
        return None, []
    areas = stats[1:, cv2.CC_STAT_AREA]
    keep = [i + 1 for i, a in enumerate(areas) if a >= 0.25 * areas.max()]
    obj = np.isin(labels, keep)
    ys, xs = np.where(obj)
    box = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1)

    # Próbkowanie najdalszych punktów wnętrza (najpierw maksimum transformaty odległości).
    dist = cv2.distanceTransform(obj.astype(np.uint8), cv2.DIST_L2, 5)
    candidates = np.argwhere(dist >= max(1.0, 0.3 * dist.max()))
    points = [tuple(np.unravel_index(dist.argmax(), dist.shape))]
    for _ in range(max_points - 1):
        d = np.min([np.hypot(candidates[:, 0] - y, candidates[:, 1] - x) for y, x in points], axis=0)
        if d.max() < 0.1 * max(obj.shape):
            break
        points.append(tuple(candidates[d.argmax()]))
    return box, [(x, y, 1) for y, x in points]


def refine_with_sam(segmenter: Segmenter, key: str, rgb: np.ndarray, score_map: np.ndarray) -> tuple[np.ndarray, float]:
    """(maska, pewność 0-1): zgodność z mapą zgrubną x własna ocena SAM."""
    h, w = rgb.shape[:2]
    coarse = cv2.resize(score_map, (w, h), interpolation=cv2.INTER_LINEAR) > 0
    if coarse.sum() < 0.002 * h * w:
        return np.zeros((h, w), bool), 0.0
    box, points = _prompts_from_coarse(coarse)
    if box is None:
        return np.zeros((h, w), bool), 0.0
    pad = 0.03 * max(h, w)
    box = (max(0, box[0] - pad), max(0, box[1] - pad), min(w, box[2] + pad), min(h, box[3] + pad))

    candidates, sam_scores = [], []
    for prompt_points, prompt_box in ((points, box), ((), box), (points, None)):
        masks, iou_pred = segmenter.candidates(key, rgb, list(prompt_points), prompt_box, multimask=True)
        candidates.extend(masks)
        sam_scores.extend(iou_pred)
    fit = [(m & coarse).sum() / ((m | coarse).sum() + 1e-6) * q for m, q in zip(candidates, sam_scores)]
    best = int(np.argmax(fit))
    return clean_mask(candidates[best]), float(fit[best])


def propose(
    images: list[np.ndarray],
    extractor: FeatureExtractor,
    segmenter: Segmenter,
    keys: Optional[Sequence[str]] = None,
    resolution: int = DEFAULT_RESOLUTION,
) -> list[tuple[np.ndarray, float]]:
    """images: cały zestaw referencji (RGB). Zwraca (maska bool, pewność) dla każdego zdjęcia."""
    if len(images) < 2:
        raise ValueError("Potrzeba co najmniej 2 zdjęć, żeby znaleźć wspólny obiekt.")
    keys = list(keys) if keys else [f"img{i}" for i in range(len(images))]
    feature_maps = [extractor.extract(image, resolution) for image in images]
    scores = coarse_scores(feature_maps)
    return [refine_with_sam(segmenter, k, image, s) for k, image, s in zip(keys, images, scores)]
