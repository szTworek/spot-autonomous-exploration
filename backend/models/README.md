# Modele

`object_model.pkl` — model obiektu dla warstwy P(obiekt) w wątku kamer
(`services/object_probability`). Nie jest w repozytorium (gitignore), bo powstaje osobno dla
każdego szukanego przedmiotu:

1. W aplikacji web (albo w sekcji *Reference photos* panelu `/debug`) wgraj 5–10 zdjęć obiektu.
2. Backend proponuje maski (SAM), poprawki robisz kliknięciami.
3. Przed startem misji (ekran *Przygotowanie modelu*) backend buduje model, zapisuje go tutaj
   (`routers/object_model.py`) i podmienia w działającym wątku kamer.

Plik zawiera nazwę modelu DINOv2, prototypy obiektu/tła, kalibrację i bramkę podobieństwa.
Wagi DINOv2 pobierają się z Hugging Face przy pierwszym uruchomieniu (~350 MB).

Ścieżkę zmienia parametr eksploracji `object_model_path`; `object_probability=false`
wyłącza warstwę. Zależności: `requirements-vision.txt`.
