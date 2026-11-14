/** Prawdziwy backend (FastAPI) przez proxy Vite pod /api. */

import { decodeGrid } from '../lib/grid';
import type {
  Api,
  CalibrationConfig,
  CalibrationFile,
  CalibrationObjectStats,
  CalibrationState,
  CalibrationStats,
  CameraSource,
  ConnectionInfo,
  ConnectionRequest,
  ExperimentConfig,
  ExperimentFile,
  ExperimentKind,
  ExperimentRun,
  ExperimentState,
  ManualEvent,
  ManualLink,
  ManualState,
  ManualStatus,
  MaskPoint,
  MissionCapture,
  MissionStatus,
  Point,
  ReferenceImage,
  SavedExperiment,
  SearchInfo,
  Snapshot,
  StatusInfo,
  StreamEvent,
  Velocity,
} from './types';

const BASE = '/api';

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(BASE + path, init);
  } catch {
    throw new Error('Brak połączenia z serwerem.');
  }
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (typeof body?.detail === 'string') detail = body.detail;
    } catch {
      // odpowiedź bez JSON-a
    }
    throw new Error(detail);
  }
  return response;
}

const postJson = (path: string, body: unknown) =>
  request(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

function parseSearch(value: unknown): SearchInfo | null {
  if (!value || typeof value !== 'object') return null;
  const v = value as { mode?: string; target?: unknown; probability?: number };
  if (v.mode !== 'EXPLORE' && v.mode !== 'VERIFY' && v.mode !== 'FOUND') return null;
  const target = Array.isArray(v.target) && v.target.length === 2 ? (v.target as [number, number]) : null;
  return { mode: v.mode, target, probability: Number(v.probability ?? 0) };
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function parseStatus(data: any): StatusInfo {
  return {
    status: data.status as MissionStatus,
    running: Boolean(data.running),
    iteration: Number(data.iteration ?? 0),
    error: data.error ?? null,
    message: data.message ?? null,
    search: parseSearch(data.search),
    blindCameras: Array.isArray(data.blind_cameras) ? data.blind_cameras : [],
    visionAvailable: data.vision === 'on',
    phase: data.phase === 'search' || data.phase === 'homing' ? data.phase : null,
  };
}

const num = (value: unknown): number | null => (typeof value === 'number' && Number.isFinite(value) ? value : null);

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function parseRuns(list: any): ExperimentRun[] {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  return (Array.isArray(list) ? list : []).map((r: any) => ({
    index: Number(r.index),
    value: Number(r.value ?? r.beta),
    beta: num(r.beta),
    vMax: num(r.v_max),
    status: r.status,
    outcome: r.outcome ?? null,
    tFoundS: num(r.t_found_s),
    durationS: num(r.duration_s),
    pathLengthM: num(r.path_length_m),
    verifyTargets: num(r.verify_targets),
    returnedHome: typeof r.returned_home === 'boolean' ? r.returned_home : null,
    returnS: num(r.return_s),
    homeErrorM: num(r.home_error_m),
    error: r.error ?? null,
    hasMaps: Boolean(r.has_maps),
  }));
}

const parseKind = (value: unknown): ExperimentKind => (value === 'speed' ? 'speed' : 'beta');

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function parseExperiment(data: any): ExperimentState {
  return {
    id: data.id ?? null,
    title: data.title ?? '',
    kind: parseKind(data.kind),
    status: data.status ?? 'idle',
    error: data.error ?? null,
    current: typeof data.current === 'number' ? data.current : null,
    startedAt: data.started_at ?? null,
    runs: parseRuns(data.runs),
  };
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function parseSnapshot(data: any): Snapshot | null {
  if (!data.grid || !data.origin_xy) return null;
  return {
    iteration: Number(data.iteration),
    status: data.status as MissionStatus,
    resolution: Number(data.resolution),
    halfExtent: Number(data.half_extent),
    originXY: data.origin_xy as Point,
    rows: Number(data.grid.rows),
    cols: Number(data.grid.cols),
    cells: decodeGrid(data.grid.data),
    robot: data.robot ?? null,
    trajectory: (data.trajectory ?? []) as Point[],
    path: (data.path ?? []) as Point[],
    goal: (data.goal ?? null) as Point | null,
    message: data.message ?? null,
    search: parseSearch(data.search),
  };
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function parseManual(data: any): ManualState {
  return {
    status: data.status as ManualStatus,
    running: Boolean(data.running),
    error: data.error ?? null,
    velocity: data.velocity ?? null,
    limits: data.limits ?? null,
    search: Boolean(data.search),
  };
}

function wsUrl(path: string): string {
  const protocol = location.protocol === 'https:' ? 'wss' : 'ws';
  return `${protocol}://${location.host}${BASE}${path}`;
}

const enc = encodeURIComponent;

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function parseObjectStats(data: any): CalibrationObjectStats | null {
  if (!data || typeof data !== 'object') return null;
  return {
    looks: Array.isArray(data.looks) ? data.looks : [],
    hits: Array.isArray(data.hits) ? data.hits : [],
    cellLooks: Number(data.cell_looks ?? 0),
    cellHits: Number(data.cell_hits ?? 0),
  };
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function parseCalibrationStats(data: any): CalibrationStats | null {
  if (!data || typeof data !== 'object') return null;
  return {
    object: parseObjectStats(data.object),
    cycles: Number(data.cycles ?? 0),
    rows: Number(data.rows ?? 0),
    hits: Number(data.hits ?? 0),
    cells: Number(data.cells ?? 0),
    coverage: {
      rEdges: Array.isArray(data.r_edges) ? data.r_edges : [],
      aEdges: Array.isArray(data.a_edges) ? data.a_edges : [],
      looks: Array.isArray(data.looks) ? data.looks : [],
      hits: Array.isArray(data.bin_hits) ? data.bin_hits : [],
    },
  };
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function parseCalibration(data: any): CalibrationState {
  const last = data.last ? parseCalibrationStats(data.last) : null;
  return {
    active: Boolean(data.active),
    id: data.id ?? null,
    title: data.title ?? '',
    scenario: data.scenario === 'object' || data.scenario === 'no_object' ? data.scenario : null,
    startedAt: data.started_at ?? null,
    lastCycleAgeS: num(data.last_cycle_age_s),
    error: data.error ?? null,
    object:
      data.object && Array.isArray(data.object.xy)
        ? { xy: data.object.xy, cycle: Number(data.object.cycle ?? 0), frontOffsetM: num(data.object.body_front_offset_m) }
        : null,
    stats: parseCalibrationStats(data.stats),
    last: last && data.last ? { id: String(data.last.id), title: data.last.title ?? '', ...last } : null,
  };
}

/** Ile WebSocket podglądu kamer zostaje otwarty bez subskrybentów [ms] — przełączenie widoku
 *  (odmontowanie i zamontowanie kafelków) nie zrywa wtedy połączenia. */
const CAMERA_IDLE_CLOSE_MS = 2000;

/** WebSocket /exploration/camera/stream: klatki wszystkich subskrybowanych kamer jednym połączeniem
 *  (protokół w backend/routers/camera.py). Otwierany przy pierwszym subskrybencie, ponawiany po zerwaniu.
 *  Ostatnia klatka kamery jest trzymana, żeby nowy subskrybent (powiększenie, przełączony widok) od razu
 *  miał obraz; czyszczona, gdy połączenie zamyka się z braku subskrybentów. */
class CameraStream {
  private listeners = new Map<string, Set<(frame: Blob | null) => void>>();
  private latest = new Map<string, Blob>();
  private socket: WebSocket | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private idleTimer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;

  subscribe(source: string, listener: (frame: Blob | null) => void): () => void {
    let set = this.listeners.get(source);
    const added = !set;
    if (!set) {
      set = new Set();
      this.listeners.set(source, set);
    }
    set.add(listener);
    const cached = this.latest.get(source);
    if (cached) listener(cached);

    if (this.idleTimer) {
      clearTimeout(this.idleTimer);
      this.idleTimer = null;
    }
    if (this.socket === null && this.reconnectTimer === null) this.open();
    else if (added) this.sendSubscription();

    return () => {
      const current = this.listeners.get(source);
      if (!current?.delete(listener) || current.size > 0) return;
      // Ostatnia klatka zostaje (do shutdown): przełączenie widoku montuje kafelek od nowa i ma od razu obraz.
      this.listeners.delete(source);
      this.sendSubscription();
      if (this.listeners.size === 0) this.idleTimer = setTimeout(() => this.shutdown(), CAMERA_IDLE_CLOSE_MS);
    };
  }

  private emit(source: string, frame: Blob | null) {
    if (frame) this.latest.set(source, frame);
    else this.latest.delete(source);
    this.listeners.get(source)?.forEach((listener) => listener(frame));
  }

  private sendSubscription() {
    if (this.socket?.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ type: 'subscribe', sources: [...this.listeners.keys()] }));
    }
  }

  private shutdown() {
    this.idleTimer = null;
    if (this.listeners.size > 0) return;
    this.latest.clear();
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    const socket = this.socket;
    this.socket = null;
    socket?.close();
  }

  private open() {
    this.reconnectTimer = null;
    const socket = new WebSocket(wsUrl('/exploration/camera/stream'));
    socket.binaryType = 'arraybuffer';
    this.socket = socket;
    socket.onopen = () => {
      this.attempt = 0;
      this.sendSubscription();
    };
    socket.onmessage = (message) => {
      if (message.data instanceof ArrayBuffer) {
        const bytes = new Uint8Array(message.data);
        if (bytes.length < 2) return;
        const n = bytes[0];
        const source = new TextDecoder().decode(bytes.subarray(1, 1 + n));
        this.emit(source, new Blob([bytes.subarray(1 + n)], { type: 'image/jpeg' }));
        return;
      }
      try {
        const data = JSON.parse(message.data);
        if (data.type === 'lost' && typeof data.source === 'string') this.emit(data.source, null);
      } catch {
        // pomijamy uszkodzoną wiadomość
      }
    };
    socket.onclose = () => {
      if (this.socket !== socket) return; // zamknięty celowo (shutdown) albo już zastąpiony
      this.socket = null;
      if (this.listeners.size === 0) return;
      // Ostatnia klatka zostaje na ekranie (LiveCam pokazuje jej wiek), aż połączenie wróci.
      const delay = Math.min(3000, 300 * 2 ** this.attempt);
      this.attempt += 1;
      this.reconnectTimer = setTimeout(() => this.open(), delay);
    };
  }
}

/** WebSocket /manual/control z ponownym łączeniem. Komendy wysłane bez połączenia przepadają —
 *  i dobrze: backend bez komend zatrzymuje robota (deadman). */
class HttpManualLink implements ManualLink {
  private socket: WebSocket | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;
  private closed = false;

  constructor(private listener: (event: ManualEvent) => void) {
    this.open();
  }

  send(velocity: Velocity) {
    if (this.socket?.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ type: 'velocity', ...velocity }));
    }
  }

  close() {
    this.closed = true;
    if (this.timer) clearTimeout(this.timer);
    this.socket?.close();
  }

  private open() {
    const socket = new WebSocket(wsUrl('/manual/control'));
    this.socket = socket;
    socket.onopen = () => {
      this.attempt = 0;
      this.listener({ type: 'link', connected: true });
    };
    socket.onmessage = (message) => {
      try {
        const data = JSON.parse(message.data);
        if (data.type === 'status') this.listener({ type: 'status', state: parseManual(data) });
      } catch {
        // pomijamy uszkodzoną wiadomość
      }
    };
    socket.onclose = () => {
      this.socket = null;
      if (this.closed) return;
      this.listener({ type: 'link', connected: false });
      const delay = Math.min(3000, 300 * 2 ** this.attempt);
      this.attempt += 1;
      this.timer = setTimeout(() => this.open(), delay);
    };
  }
}

export class HttpApi implements Api {
  readonly mode = 'prod' as const;

  private cameras = new CameraStream();
  private listeners = new Set<(event: StreamEvent) => void>();
  private socket: WebSocket | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;

  async getConnection(): Promise<ConnectionInfo> {
    const data = await (await request('/connection')).json();
    return { hostname: data.hostname ?? '', username: data.username ?? '', hasPassword: Boolean(data.has_password) };
  }

  async connect(req: ConnectionRequest): Promise<void> {
    await postJson('/connection', req);
  }

  async listReferences(): Promise<ReferenceImage[]> {
    const state = await (await request('/object-model/api/state')).json();
    const stamp = Date.now();
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return (state.images as any[]).map((it) => ({
      name: it.name,
      imageUrl: `${BASE}/object-model/references/${enc(it.name)}`,
      maskUrl: it.mask ? `${BASE}/object-model/masks/${enc(it.name)}?t=${stamp}` : null,
    }));
  }

  async uploadReferences(files: File[]): Promise<void> {
    for (const file of files) {
      await request(`/object-model/api/upload?name=${enc(file.name || 'zdjecie.jpg')}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: file,
      });
    }
  }

  async deleteReference(name: string): Promise<void> {
    await request(`/object-model/api/images/${enc(name)}`, { method: 'DELETE' });
  }

  async proposeMasks(): Promise<void> {
    await postJson('/object-model/api/propose', { redo: false });
  }

  async segment(name: string, points: MaskPoint[]): Promise<string> {
    const blob = await (await postJson('/object-model/api/segment', { name, points })).blob();
    return URL.createObjectURL(blob);
  }

  async saveMask(name: string, points: MaskPoint[], empty: boolean): Promise<void> {
    await postJson('/object-model/api/save', { name, points, empty });
  }

  async buildModel(): Promise<void> {
    await request('/object-model/api/build', { method: 'POST' });
  }

  async startMission({ speed }: { speed?: number } = {}): Promise<void> {
    await postJson('/exploration/start', { goal_strategy: 'belief', ...(speed ? { v_max: speed } : {}) });
  }

  async setMissionSpeed(speed: number): Promise<void> {
    await postJson('/exploration/speed', { v_max: speed });
  }

  async stopMission(): Promise<void> {
    await request('/exploration/stop', { method: 'POST' });
  }

  async startManual({ search }: { search: boolean }): Promise<void> {
    await postJson('/manual/start', { search });
  }

  async stopManual(): Promise<void> {
    await request('/manual/stop', { method: 'POST' });
  }

  openManual(listener: (event: ManualEvent) => void): ManualLink {
    return new HttpManualLink(listener);
  }

  async missionCapture(): Promise<MissionCapture> {
    const data = await (await request('/exploration/capture')).json();
    const cameras: string[] = Array.isArray(data.cameras) ? data.cameras : [];
    const stamp = encodeURIComponent(String(data.taken_at ?? Date.now()));
    const withProbability: string[] = Array.isArray(data.probability_cameras) ? data.probability_cameras : [];
    const images = {} as Record<CameraSource, string | null>;
    const probabilityImages = {} as Record<CameraSource, string | null>;
    for (const source of ['frontleft', 'frontright', 'left', 'right', 'back'] as CameraSource[]) {
      const url = `${BASE}/exploration/capture/${source}.jpg?t=${stamp}`;
      images[source] = cameras.includes(source) ? url : null;
      probabilityImages[source] = withProbability.includes(source) ? `${url}&layer=probability` : null;
    }
    return { found: Boolean(data.found), objectCamera: data.object_camera ?? null, images, probabilityImages };
  }

  async experimentState(): Promise<ExperimentState> {
    return parseExperiment(await (await request('/experiments/state')).json());
  }

  async startExperiment(config: ExperimentConfig): Promise<ExperimentState> {
    const response = await postJson('/experiments/start', {
      title: config.title,
      kind: config.kind,
      values: config.values,
      beta: config.beta,
      v_max: config.kind === 'beta' ? config.speed : null,
      repeats: config.repeats,
      shuffle: config.shuffle,
      time_limit_s: config.timeLimitS,
      pause_s: config.pauseS,
    });
    return parseExperiment(await response.json());
  }

  async stopExperiment(): Promise<void> {
    await request('/experiments/stop', { method: 'POST' });
  }

  async experimentFiles(): Promise<ExperimentFile[]> {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const list: any[] = await (await request('/experiments/files')).json();
    return list.map((f) => ({ id: f.id, title: f.title ?? '', kind: parseKind(f.kind), rows: Number(f.rows), modified: f.modified }));
  }

  async experimentRuns(id: string): Promise<SavedExperiment> {
    const data = await (await request(`/experiments/${enc(id)}/runs`)).json();
    return { id: data.id, title: data.title ?? '', kind: parseKind(data.kind), runs: parseRuns(data.runs) };
  }

  experimentCsvUrl(id: string): string {
    return `${BASE}/experiments/${enc(id)}.csv`;
  }

  experimentRunImageUrl(id: string, index: number, layer: 'map' | 'belief'): string {
    return `${BASE}/experiments/${enc(id)}/runs/${index}/${layer}.png`;
  }

  async calibrationState(): Promise<CalibrationState> {
    return parseCalibration(await (await request('/calibration/state')).json());
  }

  async startCalibration(config: CalibrationConfig): Promise<CalibrationState> {
    const object = config.scenario === 'object';
    const response = await postJson('/calibration/start', {
      title: config.title,
      notes: config.notes,
      scenario: config.scenario,
      object_ahead_m: object ? config.objectAheadM : null,
      object_lateral_m: object ? config.objectLateralM ?? 0 : 0,
      object_size_m: object ? config.objectSizeM ?? 0.2 : 0.2,
    });
    return parseCalibration(await response.json());
  }

  async stopCalibration(): Promise<void> {
    await request('/calibration/stop', { method: 'POST' });
  }

  async calibrationFiles(): Promise<CalibrationFile[]> {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const list: any[] = await (await request('/calibration/files')).json();
    return list.map((f) => ({
      id: f.id,
      title: f.title ?? '',
      scenario: f.scenario === 'object' ? 'object' : 'no_object',
      rows: num(f.rows),
      cycles: num(f.cycles),
      hits: num(f.hits),
      object: parseObjectStats(f.object),
      hasObjectCsv: Boolean(f.has_object_csv),
      sizeKb: Number(f.size_kb ?? 0),
      modified: f.modified,
    }));
  }

  calibrationFileUrl(id: string, kind: 'csv' | 'object' | 'json'): string {
    return kind === 'object' ? `${BASE}/calibration/${enc(id)}/object.csv` : `${BASE}/calibration/${enc(id)}.${kind}`;
  }

  subscribeCamera(source: CameraSource, listener: (frame: Blob | null) => void): () => void {
    return this.cameras.subscribe(source, listener);
  }

  cameraProbabilityUrl(source: CameraSource): string {
    return `${BASE}/exploration/camera/${source}/overlay.png?mode=probability`;
  }

  probabilityMapUrl(): string {
    return `${BASE}/exploration/map.png?layer=belief`;
  }

  subscribe(listener: (event: StreamEvent) => void): () => void {
    this.listeners.add(listener);
    if (this.socket === null) this.open();
    return () => {
      this.listeners.delete(listener);
    };
  }

  private emit(event: StreamEvent) {
    this.listeners.forEach((listener) => listener(event));
  }

  private open() {
    const socket = new WebSocket(wsUrl('/exploration/stream'));
    this.socket = socket;
    socket.onopen = () => {
      this.attempt = 0;
      this.emit({ type: 'link', connected: true });
    };
    socket.onmessage = (message) => {
      let data;
      try {
        data = JSON.parse(message.data);
      } catch {
        return;
      }
      if (data.type === 'status') {
        this.emit({ type: 'status', status: parseStatus(data) });
      } else if (data.type === 'snapshot') {
        const snapshot = parseSnapshot(data);
        if (snapshot) this.emit({ type: 'snapshot', snapshot });
      }
    };
    socket.onclose = () => {
      this.socket = null;
      this.emit({ type: 'link', connected: false });
      const delay = Math.min(5000, 500 * 2 ** this.attempt);
      this.attempt += 1;
      if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
      this.reconnectTimer = setTimeout(() => this.open(), delay);
    };
  }
}
