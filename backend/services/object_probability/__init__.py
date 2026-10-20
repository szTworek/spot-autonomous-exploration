"""Prawdopodobieństwo obiektu dla każdego piksela obrazu (DINOv2 + prototypy z prob_map_poc).

Moduły:
- gate.py              bramka z histerezą (czysty numpy),
- feature_extractor.py cechy DINOv2 (wymaga torch + transformers, requirements-vision.txt),
- estimator.py         ObjectProbabilityModel.predict_pixels(rgb) -> P(obiekt) w rozmiarze obrazu.

Model (object_model.pkl) buduje prob_map_poc/build_object_model.py — tutaj jest tylko inferencja.
Pakiet nie importuje torch przy imporcie, więc backend działa bez zależności wizyjnych.
"""
