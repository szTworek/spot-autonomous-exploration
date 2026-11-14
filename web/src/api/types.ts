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
}

/** Zakres suwaka prędkości misji [m/s] — jak SPEED_MIN / SPEED_MAX w backendzie (params.py). */
export const MISSION_SPEED = { min: 0.1, max: 0.5, step: 0.05, initial: 0.35 } as const;
