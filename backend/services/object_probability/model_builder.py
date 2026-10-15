"""Budowa modelu obiektu (object_model.pkl) ze zdjęć referencyjnych i masek.

Model:
  * prototypy obiektu  — centroidy sferycznego k-means cech DINOv2 łatek wewnątrz masek,
  * prototypy tła      — to samo dla łatek poza maskami,
  * kalibracja         — regresja logistyczna (podobieństwo do obiektu, do tła) -> P(obiekt),
                         dopasowana leave-one-image-out (odzwierciedla zdjęcia, których model nie widział),
  * bramka             — P razy sigmoid((s_obj - t) / w): łatka musi być prawie tak podobna do
                         obiektu jak prawdziwe łatki obiektu na odłożonych zdjęciach (histereza w gate.py).
Zdjęcie z całkiem czarną maską to przykład negatywny (samo tło).

Skopiowane z prob_map_poc/build_object_model.py (bez augmentacji, domyślnie wyłączonych w PoC).
"""

from __future__ import annotations

import pickle
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
import torch
from PIL import Image
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

from .estimator import calibrated_probability, similarity_scores
from .feature_extractor import DEFAULT_RESOLUTION, FeatureExtractor
from .references import ReferenceStore

OBJ_COVERAGE = 0.5  # łatka = obiekt, gdy >= 50% jej pikseli jest w masce
BG_COVERAGE = 0.05  # łatka = tło, gdy <= 5% jej pikseli jest w masce
TOPK = 3
GATE_PERCENTILE = 10  # próg bramki: ten percentyl podobieństwa odłożonych łatek obiektu ...
GATE_MARGIN = 0.10  # ... minus margines (maski nie są idealne)
GATE_WIDTH = 0.02
GATE_LOW_DELTA = 0.15  # histereza: łatki połączone z łatką ponad progiem potrzebują tylko t - 0.15
REFERENCE_SCALES = (0.5, 0.75, 1.0, 1.25)  # referencje widziane też mniejsze / większe niż na zdjęciu
INFERENCE_SCALES = (1.0, 1.5)  # obrazy na żywo analizowane w tych skalach (max); 1.5x pomaga małym obiektom
N_OBJECT_PROTOTYPES = 256
N_BACKGROUND_PROTOTYPES = 1024


def _labelled_patches(extractor: FeatureExtractor, rgb: np.ndarray, mask: np.ndarray, resolution: int):
    """(cechy łatek obiektu, cechy łatek tła) dla jednego widoku referencji."""
    features = extractor.extract(rgb, resolution)
    rows, cols, dim = features.shape
    coverage = cv2.resize(mask.astype(np.float32), (cols, rows), interpolation=cv2.INTER_AREA)
    coverage = torch.from_numpy(coverage).to(features.device).reshape(-1)
    flat = features.reshape(-1, dim)
    obj = coverage >= OBJ_COVERAGE
    if mask.any() and not obj.any():
        # Bardzo mały obiekt: bierzemy łatki, które pokrywa najbardziej.
        obj = coverage >= max(0.2, float(coverage.max()) * 0.8)
    return flat[obj], flat[coverage <= BG_COVERAGE]


def _spherical_kmeans(x: torch.Tensor, k: int, iters: int = 25, seed: int = 0) -> torch.Tensor:
    """Klastrowanie wektorów jednostkowych po podobieństwie cosinusowym; (k, C) centroidy."""
    if x.shape[0] <= k:
        return x.clone()
    generator = torch.Generator(device="cpu").manual_seed(seed)
    centroids = x[torch.randperm(x.shape[0], generator=generator)[:k].to(x.device)].clone()
    for _ in range(iters):
        assign = (x @ centroids.T).argmax(dim=1)
        sums = torch.zeros_like(centroids).index_add_(0, assign, x)
        empty = torch.bincount(assign, minlength=k) == 0
        if empty.any():  # puste klastry dostają losowe punkty
            idx = torch.randint(0, x.shape[0], (int(empty.sum()),), generator=generator).to(x.device)
            sums[empty] = x[idx]
        centroids = torch.nn.functional.normalize(sums, dim=1)
    return centroids


def _prototypes(views: list[tuple[torch.Tensor, torch.Tensor]]) -> tuple[torch.Tensor, torch.Tensor]:
    obj = torch.cat([o for o, _ in views if len(o)])
    bg = torch.cat([b for _, b in views if len(b)])
    return _spherical_kmeans(obj, N_OBJECT_PROTOTYPES), _spherical_kmeans(bg, N_BACKGROUND_PROTOTYPES)


def build(
    store: ReferenceStore,
    out_path: Path,
    extractor: FeatureExtractor,
    log: Callable[[str], None] = print,
    resolution: int = DEFAULT_RESOLUTION,
) -> dict:
    """Buduje i zapisuje model. Zwraca podsumowanie; ValueError przy złych danych wejściowych."""
    names = [n for n in store.names() if store.has_mask(n)]
    for n in store.names():
        if not store.has_mask(n):
            log(f"  ! {n}: brak maski, pomijam")
    if not names:
        raise ValueError("Brak zdjęć z maskami.")
    log(f"DINOv2: {extractor.model_name} na {extractor.device}; {len(names)} zdjęć referencyjnych")

    # views: (indeks referencji, cechy obiektu, cechy tła) dla każdej skali i odbicia;
    # plain[i] = referencja i bez odbicia, w rozdzielczości inferencji.
    resolutions = [resolution] + [round(resolution * s) for s in REFERENCE_SCALES if s != 1.0]
    views, plain = [], []
    for i, name in enumerate(names):
        rgb = store.load_rgb(name)
        mask = np.asarray(Image.open(store.mask_path(name)).convert("L")) > 127
        if mask.shape != rgb.shape[:2]:
            mask = cv2.resize(mask.astype(np.uint8), (rgb.shape[1], rgb.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
        for res in resolutions:
            for flip in (False, True):
                image, m = (rgb[:, ::-1], mask[:, ::-1]) if flip else (rgb, mask)
                o, b = _labelled_patches(extractor, np.ascontiguousarray(image), np.ascontiguousarray(m), res)
                views.append((i, o, b))
                if res == resolution and not flip:
                    plain.append((o, b))
        o, b = plain[i]
        kind = "negatyw (bez obiektu)" if not mask.any() else f"{len(o)} łatek obiektu / {len(b)} tła"
        log(f"  {name}: {kind}")

    if sum(1 for o, _ in plain if len(o)) < 2:
        raise ValueError("Potrzeba co najmniej 2 zdjęć z obiektem (niepuste maski).")

    # Leave-one-image-out: każda referencja oceniana prototypami zbudowanymi bez niej.
    log("Kalibracja (leave-one-image-out)...")
    scores, labels = [], []
    for i in range(len(plain)):
        others = [(o, b) for source, o, b in views if source != i]
        if not any(len(o) for o, _ in others):
            continue
        obj_p, bg_p = _prototypes(others)
        for features, label in zip(plain[i], (1, 0)):
            if len(features):
                scores.append(similarity_scores(features, obj_p, bg_p, TOPK).cpu().numpy())
                labels.append(np.full(len(features), label))
    scores, labels = np.concatenate(scores), np.concatenate(labels)

    calibration = LogisticRegression(class_weight="balanced", C=10.0).fit(scores, labels)
    coef = calibration.coef_[0].astype(np.float32)
    intercept = float(calibration.intercept_[0])
    gate = (float(np.percentile(scores[labels == 1, 0], GATE_PERCENTILE)) - GATE_MARGIN, GATE_WIDTH)
    p = calibrated_probability(torch.from_numpy(scores).float(), torch.from_numpy(coef), intercept, gate).numpy()
    auc = float(roc_auc_score(labels, p))
    log(f"  odłożone łatki: {int(labels.sum())} obiektu / {int((1 - labels).sum())} tła")
    log(f"  ROC-AUC {auc:.3f} | średnie P(obiekt) na obiekcie {p[labels == 1].mean():.2f}, na tle {p[labels == 0].mean():.2f}")

    obj_p, bg_p = _prototypes([(o, b) for _, o, b in views])
    model = {
        "dino_model": extractor.model_name,
        "resolution": resolution,
        "inference_scales": list(INFERENCE_SCALES),
        "topk": TOPK,
        "obj_protos": obj_p.cpu().numpy().astype(np.float32),
        "bg_protos": bg_p.cpu().numpy().astype(np.float32),
        "calib_coef": coef,
        "calib_intercept": intercept,
        "gate": gate,
        "gate_low": gate[0] - GATE_LOW_DELTA,
        "references": names,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    with open(tmp, "wb") as file:
        pickle.dump(model, file)
    tmp.replace(out_path)  # atomowo — wątek kamer nigdy nie czyta połowy pliku
    log(f"Zapisano {out_path.name}: {len(obj_p)} prototypów obiektu + {len(bg_p)} tła")
    return {
        "images": len(names),
        "auc": auc,
        "p_object": float(p[labels == 1].mean()),
        "p_background": float(p[labels == 0].mean()),
    }
