# Spot — aplikacja webowa

Poszukiwanie przedmiotu Spotem: połączenie z robotem → zdjęcia przedmiotu (maski) → eksploracja na żywo → wynik.
Jedna aplikacja na telefon i komputer (Vite + React + TypeScript). Expo (`mobile/`) zostaje bez zmian.

## Uruchomienie

```bash
cd web
npm install
```

| Tryb | Komenda | Co robi |
|---|---|---|
| mock | `npm run mock` | Bez backendu i bez robota. W rogu chip MOCK. Misja to nagranie z `public/mock/session.json`. |
| prod | `npm run prod` | Prawdziwy backend FastAPI pod `/api` (proxy Vite). Domyślnie `http://localhost:8000`. |

Inny adres backendu (PowerShell):

```powershell
$env:BACKEND_URL="http://192.168.0.80:8000"; npm run prod
```

Obie komendy wystawiają serwer w sieci lokalnej, więc telefon otwiera `http://<ip-laptopa>:5173`.
W mocku tempo misji można przyspieszyć parametrem adresu, np. `http://localhost:5173/?speed=4`.

## Co jest prawdziwe, a co nie

| Element | prod | mock |
|---|---|---|
| Połączenie ze Spotem | `POST /connection` — logowanie do robota (bez ruszania nim) | udawane |
| Zdjęcia, maski, edytor | `/object-model/*` (SAM, DINOv2; wymaga `requirements-vision.txt`) | zdjęcia demo: prawdziwe maski SAM z Colaba; inne: prosta segmentacja po kolorze |
| Mapa, trasa, cel, Weryfikacja, wynik | `/exploration/stream` | nagranie prawdziwego `ExplorationEngine` na symulowanym Spocie |
| Kamery | podgląd na żywo (klatki JPEG odpytywane co ~150 ms), kliknięcie = powiększenie w oknie | placeholdery (też w oknie) |
| Tryb manualny (joystick / WASD) | `POST /manual/start`, komendy przez `WS /manual/control` | udawane wstawanie, prędkość tylko w telemetrii, kamery = placeholdery |
| Zrzut kamer na ekranie wyniku | `GET /exploration/capture` — wszystkie kamery z chwili FOUND (kamera z przedmiotem: okrąg wokół niego) albo z końca misji | zdjęcie przedmiotu = `public/mock/demo/found.jpg` (mapa cieplna modelu Alberta z Colaba), reszta placeholdery |
| Prawdopodobieństwo (tylko z backendem `VISION=on`) | mapa `map.png?layer=probability`, zdjęcia `overlay.png?mode=probability`, zrzut `capture/{kamera}.jpg?layer=probability` — wymaga backendu z `VISION=on` | placeholdery (zdjęcie przedmiotu = `found.jpg`) |

Mapa jest rysowana tym samym kodem w obu trybach, z tych samych pól strumienia.

## Prawdopodobieństwo (vision)

Zakładki z prawdopodobieństwem (mapa P(obiekt) w misji, zdjęcia z mapą cieplną na ekranie wyniku) pojawiają się
same, gdy backend działa z `VISION=on` (pole `vision` w `/exploration/status`). Z `VISION=off` ich nie ma.

## Tryb manualny

Na ekranie startowym przycisk **Tryb manualny**. Gdy backend ma `VISION=on`, aplikacja pyta, czy szukać przedmiotu:

- **Nie — samo sterowanie**: robot wstaje, aplikacja pokazuje wszystkie kamery — kliknięcie miniatury przenosi
  ją na duży ekran,
- **Tak — prześlij zdjęcia przedmiotu**: najpierw zdjęcia i model (jak przed misją), potem sterowanie z szukaniem.
  Sesja działa w silniku eksploracji z `control="manual"` (`POST /manual/start {"search": true}`): robot jedzie
  według komend z aplikacji, a silnik mapuje, liczy P(obiekt) i wykrywa obiekt (EXPLORE → VERIFY → FOUND), bez
  planowania trasy i bez kończenia misji po znalezieniu. Wśród miniatur jest **Mapa** (z zaznaczonym podejrzanym /
  znalezionym obiektem), a przełącznik **Obraz / P(obiekt)** nakłada prawdopodobieństwo na główny widok (kamerę
  albo mapę). W mocku robot jeździ po mapie z nagrania misji, a przedmiot wykrywa się po obejrzeniu go z bliska
  z dwóch miejsc.

- telefon: kółko (joystick) — góra/dół = przód/tył, lewo/prawo = obrót,
- komputer: `W`/`S` przód/tył, `A`/`D` obrót, `Q`/`E` krok w bok (strzałki jak WASD),
- prędkość: Wolno / Średnio / Szybko = 35 / 65 / 100% limitów backendu (domyślnie 0,5 m/s, 0,4 m/s w bok, 0,8 rad/s),
- aplikacja wysyła komendę ~10 razy/s; po 0,5 s ciszy (puszczone sterowanie, zerwane Wi-Fi) backend zatrzymuje robota.

Tryb manualny i misja poszukiwania wykluczają się (oba biorą lease robota).

## Narzędzia (`tools/`)

Uruchamiane z katalogu `Inzynierka-app` interpreterem backendu.

**Nagranie mocka z symulacji** — prawdziwy silnik eksploracji (`goal_strategy=belief`, moduły Alberta) na
symulowanym Spocie: mieszkanie 10 × 7 m (korytarz i 4 pokoje, układ jak w notebooku
`poc_ml/frontier_probability_tradeoff_poc.ipynb`), Local Grid 128 × 128 × 3 cm, pięć kamer, detektor-atrapa
z obiektem i wabikiem. Ziarno 1: po ~50 s Spot zauważa przedmiot, weryfikuje go ~13 s i kończy misję po ~1 min.

```powershell
backend\venv\Scripts\python.exe web\tools\generate_mock_session.py --seed 1
```

**Nagranie prawdziwej misji** — zapisuje strumień z działającego backendu w formacie mocka.
Włącz przed startem misji, kończy się sam:

```powershell
backend\venv\Scripts\python.exe web\tools\record_stream.py --backend ws://localhost:8000
```

## Zdjęcia do demo (Colab)

Prawdziwe maski i mapa cieplna P(obiekt) z modelu Alberta (`backend/services/object_probability`, bez zmian),
liczone na darmowym GPU w Colabie.

1. Dwa foldery ze zdjęciami z telefonu (wysokość ~0,5 m, obiektyw 0,5×):
   - `referencja` — przedmiot, 5–10 ujęć z różnych stron i odległości,
   - `scena` — 1–3 ujęcia pomieszczenia z przedmiotem gdzieś w kadrze.
2. Na https://colab.research.google.com: *File → Upload notebook* → `web/tools/colab/spot_demo.ipynb`,
   *Runtime → Change runtime type → T4 GPU*.
3. Przeciągnij oba foldery do panelu **Pliki** po lewej i uruchom *Runtime → Run all*.
4. Pobierze się `colab_output.zip`. Wypakuj go do `public/mock/demo/`:

   ```powershell
   python web\tools\colab\unpack.py $HOME\Downloads\colab_output.zip
   ```

W demo dodaj w aplikacji te same zdjęcia przedmiotu co w `referencja`. Mock rozpozna je po rozmiarze pliku
i pokaże maski z Colaba. Ekran wyniku pokaże `found.jpg` (ujęcie pomieszczenia z najwyższym P).

Obecnie w `public/mock/demo/`: maski dla `IMG_2544`–`IMG_2547.jpeg` (zielone etui) i `found.jpg` = scena
`IMG_2549` z mapą cieplną. Model: ROC-AUC 0,999, średnie P(obiekt) 0,95 na obiekcie i 0,01 na tle.

## Zmiany w backendzie

- `backend/routers/connection.py` — `GET/POST /connection` (dane połączenia z aplikacji, ważne do restartu backendu),
- `backend/main.py` — import i podpięcie routerów `connection` i `manual`,
- `backend/routers/manual.py` + `backend/services/manual_control/` — tryb manualny (sesja, deadman, podgląd kamer),
- `backend/mock/manual.py` — tryb manualny bez robota (`SPOT_MODE=mock`),
- `backend/routers/camera.py` — `frame.jpg` (aplikacja) i `live.mjpg` (panel /debug) biorą podgląd z eksploracji
  albo z trybu manualnego; aplikacja nie używa MJPEG, bo 5 stałych strumieni zajmowało limit 6 połączeń przeglądarki,
- `backend/services/camera_mapping/upright.py` — model P(obiekt) widzi zdjęcia z kamer obrócone do pionu (przednie
  90° w prawo, prawa 180°, jak w przykładach Spot SDK), tak jak zdjęcia przedmiotu z telefonu; mapa P wraca do
  orientacji surowego obrazu. Wszystko, co backend wysyła (podgląd na żywo, nakładki P(obiekt), zrzut kamer, zdjęcia
  referencyjne z kamer Spota, panel `/debug`), też jest w pionie — aplikacja niczego nie obraca; współrzędne pikseli
  w API (`/project`, `u`/`v` nakładki, `/cell`) dotyczą obrazu w pionie,
- zrzut kamer: zdjęcie przedmiotu i jego wersja z P(obiekt) to to samo ujęcie (cykl mapowania, które analizował
  model), więc okrąg wokół przedmiotu trafia w to samo miejsce na obu; pozostałe kamery to najświeższe klatki podglądu,
- `backend/main.py` — zapytania o klatki podglądu (`frame.jpg`) nie są logowane (poza błędami serwera),
- `backend/services/camera_mapping/capture.py` + `engine.py` — zrzut kamer przy FOUND / na koniec misji,
  `GET /exploration/capture` i `/exploration/capture/{kamera}.jpg` w `backend/routers/exploration.py`.
