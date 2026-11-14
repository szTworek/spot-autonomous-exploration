/** Wspólny kontrakt aplikacji z backendem. Implementacje: http.ts (prod) i mock.ts (mock). */

export type MissionStatus = 'idle' | 'connecting' | 'running' | 'finished' | 'stopped' | 'error';

export type SearchMode = 'EXPLORE' | 'VERIFY' | 'FOUND';

/** Pole `search` z silnika (goal_strategy=belief): tryb i środek podejrzanego / znalezionego skupiska. */
export type SearchInfo = {
  mode: SearchMode;
  target: [number, number] | null;
  probability: number;
};

export type Point = [number, number];

/** Klatka z /exploration/stream po zdekodowaniu siatki (wszystkie współrzędne w ramce odom, metry). */
export type Snapshot = {
  iteration: number;
  status: MissionStatus;
  resolution: number;
  halfExtent: number;
  originXY: Point;
  rows: number;
  cols: number;
  /** UNKNOWN=0, FREE=1, OCCUPIED=2; wiersz = y, kolumna = x (jak cell_map w backendzie). */
  cells: Uint8Array;
  robot: { x: number; y: number; yaw: number } | null;
  trajectory: Point[];
  path: Point[];
  goal: Point | null;
  message: string | null;
  search: SearchInfo | null;
};

export type StatusInfo = {
  status: MissionStatus;
  running: boolean;
  iteration: number;
  error: string | null;
  message: string | null;
  search: SearchInfo | null;
  blindCameras: string[];
  /** Backend ma wykrywanie obiektu (VISION=on) — w misji i na wyniku widać prawdopodobieństwo. */
  visionAvailable: boolean;
  /** Faza misji: search = szukanie, homing = powrót na punkt startu (eksperyment); brak = nieznana. */
  phase?: 'search' | 'homing' | null;
};

export type StreamEvent =
  | { type: 'link'; connected: boolean }
  | { type: 'status'; status: StatusInfo }
  | { type: 'snapshot'; snapshot: Snapshot };

export type ConnectionInfo = {
  hostname: string;
  username: string;
  hasPassword: boolean;
};

export type ConnectionRequest = {
  hostname: string;
  username: string;
  /** Puste = zostaw hasło, które backend już ma. */
  password: string;
};

export type ReferenceImage = {
  name: string;
  imageUrl: string;
  /** PNG maski (biały = obiekt) albo null, gdy maski jeszcze nie ma. */
  maskUrl: string | null;
};

/** Punkt w pikselach oryginalnego zdjęcia: [x, y, 1 = obiekt / 0 = tło] (jak w API /object-model). */
export type MaskPoint = [number, number, 0 | 1];

export type CameraSource = 'frontleft' | 'frontright' | 'left' | 'right' | 'back';

/** Zrzut kamer z końca misji (ekran wyniku). */
export type MissionCapture = {
  found: boolean;
  /** Kamera, na której jest znaleziony przedmiot (zaznaczony na zdjęciu) albo null. */
  objectCamera: CameraSource | null;
  /** URL zdjęcia każdej kamery; null = brak zrzutu tej kamery (placeholder). */
  images: Record<CameraSource, string | null>;
  /** To samo ujęcie z mapą cieplną prawdopodobieństwa (tylko misja z wykrywaniem); null = brak. */
  probabilityImages: Record<CameraSource, string | null>;
};

/** Tryb manualny (sterowanie z joysticka / WASD). */
export type ManualStatus = 'idle' | 'connecting' | 'running' | 'stopped' | 'error';

/** Komenda ruchu, każda oś w [-1, 1]: vx = przód, vy = w lewo, rot = obrót w lewo.
 *  Backend mnoży ją przez swoje limity prędkości. */
export type Velocity = { vx: number; vy: number; rot: number };

export type ManualState = {
  status: ManualStatus;
  running: boolean;
  error: string | null;
  /** Prędkość, którą robot dostaje teraz [m/s, rad/s] (null, gdy nie stoi gotowy). */
  velocity: Velocity | null;
  /** Limity prędkości backendu [m/s, rad/s]. */
  limits: Velocity | null;
  /** Sterowanie z szukaniem przedmiotu: mapa, prawdopodobieństwo i wykrycie idą strumieniem misji (subscribe). */
  search: boolean;
};

export type ManualEvent = { type: 'link'; connected: boolean } | { type: 'status'; state: ManualState };

/** Kanał trybu manualnego: stan z backendu i komendy ruchu do robota. */
export interface ManualLink {
  send(velocity: Velocity): void;
  close(): void;
}

export interface Api {
  readonly mode: 'mock' | 'prod';

  getConnection(): Promise<ConnectionInfo>;
  connect(request: ConnectionRequest): Promise<void>;

  listReferences(): Promise<ReferenceImage[]>;
  uploadReferences(files: File[]): Promise<void>;
  deleteReference(name: string): Promise<void>;
  /** Automatyczne maski dla zdjęć, które jeszcze ich nie mają (backend wymaga >= 2 zdjęć). */
  proposeMasks(): Promise<void>;
  /** Podgląd maski z kliknięć — zwraca URL obrazka maski, nic nie zapisuje. */
  segment(name: string, points: MaskPoint[]): Promise<string>;
  saveMask(name: string, points: MaskPoint[], empty: boolean): Promise<void>;
  buildModel(): Promise<void>;

  /** speed: max prędkość liniowa misji [m/s] (suwak, MISSION_SPEED); bez niej domyślna backendu. */
  startMission(options?: { speed?: number }): Promise<void>;
  stopMission(): Promise<void>;
  /** Zmiana prędkości działającej misji [m/s] — robot przyspiesza / zwalnia od następnej komendy. */
  setMissionSpeed(speed: number): Promise<void>;
  subscribe(listener: (event: StreamEvent) => void): () => void;

  /** Tryb manualny: łączy się ze Spotem, włącza silniki i robot wstaje (status connecting -> running).
   *  search: z szukaniem przedmiotu (model ze zdjęć musi być zbudowany, backend z VISION=on). */
  startManual(options: { search: boolean }): Promise<void>;
  stopManual(): Promise<void>;
  openManual(listener: (event: ManualEvent) => void): ManualLink;

  /** Podgląd kamery na żywo (useLiveFrame): listener dostaje każdą nową klatkę JPEG, a null, gdy podgląd
   *  zniknął (koniec sesji). Wszystkie kamery idą jednym WebSocketem. Zwraca rezygnację. Mock nic nie wysyła. */
  subscribeCamera(source: CameraSource, listener: (frame: Blob | null) => void): () => void;
  /** Ostatnie zdjęcie kamery z mapą cieplną prawdopodobieństwa (odświeżać co ~1 s) albo null (mock). */
  cameraProbabilityUrl(source: CameraSource): string | null;
  /** Mapa prawdopodobieństwa (PNG z backendu, odświeżać) albo null (mock): mapa przeszukania L(c)
   *  (warstwa belief, SearchBelief), czyli ta, na której eksploracja wybiera cele i wykrywa obiekt. */
  probabilityMapUrl(): string | null;

  /** Zrzut wszystkich kamer z końca misji (przy znalezieniu: zdjęcie przedmiotu + pozostałe kamery). */
  missionCapture(): Promise<MissionCapture>;

  /** Eksperymenty na robocie: beta albo prędkość (backend/services/autonomous_exploration/experiment.py). */
  experimentState(): Promise<ExperimentState>;
  startExperiment(config: ExperimentConfig): Promise<ExperimentState>;
  stopExperiment(): Promise<void>;
  experimentFiles(): Promise<ExperimentFile[]>;
  /** Zapisany eksperyment (z CSV) — przejazdy z wynikami i informacją, czy są mapy. */
  experimentRuns(id: string): Promise<SavedExperiment>;
  /** Link do pobrania CSV eksperymentu albo null (mock). */
  experimentCsvUrl(id: string): string | null;
  /** Mapa (map) albo mapa prawdopodobieństwa (belief) z końca szukania danego przejazdu; null (mock). */
  experimentRunImageUrl(id: string, index: number, layer: 'map' | 'belief'): string | null;

  /** Kalibracja detektora: nagrywanie danych do estymacji P_fa i P_d (backend/services/camera_mapping/calibration_log.py). */
  calibrationState(): Promise<CalibrationState>;
  startCalibration(config: CalibrationConfig): Promise<CalibrationState>;
  stopCalibration(): Promise<void>;
  calibrationFiles(): Promise<CalibrationFile[]>;
  /** Link do pobrania CSV komórek (csv), CSV obiektu (object, tylko z obiektem) albo ustawień i statystyk (json); null (mock). */
  calibrationFileUrl(id: string, kind: 'csv' | 'object' | 'json'): string | null;
}

/** no_object = w otoczeniu nie ma obiektu: każda komórka ma m = 0 (dane do P_fa). */
export type CalibrationScenario = 'no_object' | 'object';

export type CalibrationConfig = {
  title: string;
  notes: string;
  scenario: CalibrationScenario;
  /** Z obiektem: zmierzona odległość od przodu korpusu Spota do środka obiektu [m]. */
  objectAheadM?: number;
  /** Z obiektem: przesunięcie w bok [m], + = w lewo. */
  objectLateralM?: number;
  /** Z obiektem: rozmiar obiektu [m]. */
  objectSizeM?: number;
};

/** Pozycja obiektu ustalona w pierwszym cyklu z pozą robota (odom). */
export type CalibrationObject = { xy: [number, number][]; cycle: number; frontOffsetM: number | null };

/** Obiekt w kadrze (niezasłonięty): spojrzenia i wykrycia w koszach z_cam x kąt + komórki obiektu (m = 1). */
export type CalibrationObjectStats = { looks: number[][]; hits: number[][]; cellLooks: number; cellHits: number };

/** Pokrycie nagrania: kosze odległości r [m] x kąta a = theta/theta_half; looks = spojrzenia, hits = p > 0,5. */
export type CalibrationCoverage = {
  rEdges: (number | null)[];
  aEdges: (number | null)[];
  looks: number[][];
  hits: number[][];
};

export type CalibrationStats = {
  cycles: number;
  rows: number;
  hits: number;
  cells: number;
  coverage: CalibrationCoverage;
  object: CalibrationObjectStats | null;
};

export type CalibrationState = {
  active: boolean;
  id: string | null;
  title: string;
  scenario: CalibrationScenario | null;
  startedAt: string | null;
  /** Ile sekund temu przyszedł ostatni cykl kamer (null = jeszcze żaden). */
  lastCycleAgeS: number | null;
  error: string | null;
  /** Z obiektem: null, dopóki pozycja nie jest ustalona (robot jeszcze nie wstał / brak pozy). */
  object: CalibrationObject | null;
  stats: CalibrationStats | null;
  /** Ostatnie zakończone nagranie (id, tytuł, statystyki). */
  last: ({ id: string; title: string } & CalibrationStats) | null;
};

export type CalibrationFile = {
  id: string;
  title: string;
  scenario: CalibrationScenario;
  /** null = nagranie trwa albo zostało przerwane bez zamknięcia. */
  rows: number | null;
  cycles: number | null;
  hits: number | null;
  object: CalibrationObjectStats | null;
  hasObjectCsv: boolean;
  sizeKb: number;
  modified: string;
};

export type ExperimentStatus = 'idle' | 'running' | 'finished' | 'stopped' | 'error';

/** beta = zmienia się search_beta (prędkość stała), speed = zmienia się prędkość (beta stała). */
export type ExperimentKind = 'beta' | 'speed';

/** found = znaleziony, exhausted = koniec bez znalezienia (brak celów), timeout = limit czasu. */
export type ExperimentOutcome = 'found' | 'exhausted' | 'timeout' | 'stopped' | 'error';

export type ExperimentRun = {
  index: number;
  /** Wartość zmienianej wielkości: beta albo prędkość [m/s]. */
  value: number;
  beta: number | null;
  vMax: number | null;
  status: 'pending' | 'running' | 'done' | 'skipped';
  outcome: ExperimentOutcome | null;
  /** Czas do znalezienia obiektu [s] — metryka eksperymentu; null = nie znaleziono. */
  tFoundS: number | null;
  durationS: number | null;
  pathLengthM: number | null;
  verifyTargets: number | null;
  returnedHome: boolean | null;
  returnS: number | null;
  homeErrorM: number | null;
  error: string | null;
  /** Są zapisane mapy z końca szukania (experimentRunImageUrl). */
  hasMaps: boolean;
};

export type ExperimentConfig = {
  title: string;
  kind: ExperimentKind;
  /** Wartości zmienianej wielkości (dowolna liczba). */
  values: number[];
  /** Stała beta (eksperyment prędkości). */
  beta: number;
  /** Stała prędkość [m/s] (eksperyment beta). */
  speed: number;
  repeats: number;
  shuffle: boolean;
  /** Limit czasu szukania jednego przejazdu [s]. */
  timeLimitS: number;
  /** Postój na starcie między przejazdami [s]. */
  pauseS: number;
};

export type ExperimentState = {
  id: string | null;
  title: string;
  kind: ExperimentKind;
  status: ExperimentStatus;
  error: string | null;
  /** Indeks (od 0) bieżącego przejazdu albo null. */
  current: number | null;
  startedAt: string | null;
  runs: ExperimentRun[];
};

export type SavedExperiment = { id: string; title: string; kind: ExperimentKind; runs: ExperimentRun[] };

export type ExperimentFile = { id: string; title: string; kind: ExperimentKind; rows: number; modified: string };

/** 5 wartości beta mniej więcej równo w [0.5, 0.95] — jak DEFAULT_BETAS w backendzie. */
export const EXPERIMENT_BETAS = [0.5, 0.61, 0.73, 0.84, 0.95] as const;
/** Domyślne prędkości eksperymentu prędkości [m/s] — jak DEFAULT_SPEEDS w backendzie. */
export const EXPERIMENT_SPEEDS = [0.2, 0.3, 0.4, 0.5] as const;

/** Zakres suwaka prędkości misji [m/s] — jak SPEED_MIN / SPEED_MAX w backendzie (params.py). */
export const MISSION_SPEED = { min: 0.1, max: 0.5, step: 0.05, initial: 0.35 } as const;
