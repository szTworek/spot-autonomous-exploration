"""Prawdopodobieństwo obiektu dla każdego piksela obrazu (DINOv2 + prototypy obiektu i tła).

Moduły:
- gate.py              bramka z histerezą (czysty numpy),
- feature_extractor.py cechy DINOv2 (wymaga torch + transformers, requirements-vision.txt),
- estimator.py         ObjectProbabilityModel.predict_pixels(rgb) -> P(obiekt) w rozmiarze obrazu.

Model (object_model.pkl) buduje model_builder.py (warsztat /object-model) — tutaj jest tylko inferencja.
Pakiet nie importuje torch przy imporcie, więc backend działa bez zależności wizyjnych.
"""
