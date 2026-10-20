# Modele

`object_model.pkl` — model obiektu dla warstwy P(obiekt) w wątku kamer
(`services/object_probability`). Nie jest w repozytorium (gitignore), bo jest budowany
osobno w `prob_map_poc`:

1. W `prob_map_poc` wgraj ~10 zdjęć obiektu i zbuduj model (`docker compose up`, strona
   *Build model*, albo `python build_object_model.py`).
2. Skopiuj `prob_map_poc/object_model.pkl` tutaj.

Plik zawiera nazwę modelu DINOv2, prototypy obiektu/tła, kalibrację i bramkę podobieństwa.
Wagi DINOv2 pobierają się z Hugging Face przy pierwszym uruchomieniu (~350 MB).

Ścieżkę zmienia parametr eksploracji `object_model_path`; `object_probability=false`
wyłącza warstwę. Zależności: `requirements-vision.txt`.
