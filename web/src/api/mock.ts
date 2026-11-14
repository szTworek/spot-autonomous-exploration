/**
 * Tryb mock: aplikacja bez backendu i bez robota.
 * - misja: odtwarzanie public/mock/session.json — nagrania prawdziwego ExplorationEngine na symulowanym
 *   Spocie (tools/generate_mock_session.py), w tempie nagrania; klatki mają ten sam format co strumień,
 * - zdjęcia i maski: w pamięci przeglądarki; zdjęcia demo (public/mock/demo, z notebooka Colab) dostają
 *   prawdziwe maski SAM rozpoznane po rozmiarze pliku, inne — prostą segmentację po kolorze (lib/segment.ts),
 * - zrzut kamer na koniec misji: przy znalezieniu zdjęcie przedmiotu = public/mock/demo/found.jpg (mapa
 *   cieplna modelu Alberta), jeśli jest; pozostałe kamery = placeholdery,
 * - połączenie, budowa modelu: tylko opóźnienia, jak w prawdziwym backendzie,
 * - tryb manualny: udawane wstawanie, komendy odbijane w stanie (kamery = placeholdery); z szukaniem
 *   przedmiotu robot jeździ po mapie z nagrania misji (ściany blokują), mapa odkrywa się wokół niego,
 *   a przedmiot (cel z nagrania) wykrywa się po obejrzeniu go przednimi kamerami z bliska z 2 miejsc.
 * Tempo odtwarzania można zmienić parametrem ?speed=2 w adresie.
 */

import { base64ToBytes, decimate } from '../lib/grid';
import { autoMask, loadPixels, maskToUrl, pointsMask } from '../lib/segment';
import { inflate } from 'pako';
import type {
  Api,
  ConnectionInfo,
  ConnectionRequest,
  CalibrationConfig,
  CalibrationFile,
  CalibrationState,
  CalibrationStats,
  ExperimentConfig,
  ExperimentFile,
  ExperimentState,
  SavedExperiment,
  ManualEvent,
  ManualLink,
  ManualState,
  MaskPoint,
  MissionCapture,
  MissionStatus,
  Point,
  ReferenceImage,
  SearchInfo,
  Snapshot,
  StatusInfo,
  StreamEvent,
  Velocity,
} from './types';

type SessionFrame = {
  t: number;
  iteration: number;
  status: MissionStatus;
  robot: { x: number; y: number; yaw: number };
  trajectory_tail: Point[];
  path: Point[];
  goal: Point | null;
  message: string | null;
  search: SearchInfo | null;
  grid_diff: string | null;
  grid_diff_count: number;
};

type Session = {
  resolution: number;
  half_extent: number;
  origin_xy: Point;
  rows: number;
  cols: number;
  final_status: MissionStatus;
  error: string | null;
  frames: SessionFrame[];
};

type MockReference = { name: string; imageUrl: string; maskUrl: string | null; size: number; file: string };

/** public/mock/demo/manifest.json — wynik web/tools/colab/spot_demo.ipynb. */
type DemoManifest = {
  references: { file: string; size: number; mask: string }[];
  found: string | null;
};

const DEMO_BASE = `${import.meta.env.BASE_URL}mock/demo/`;

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const CONNECTING_MS = 3500; // połączenie, włączenie silników i wstawanie Spota
const MANUAL_CONNECTING_MS = 1500;
const MANUAL_DEADMAN_MS = 500; // jak deadman_s w backendzie
const MANUAL_LIMITS: Velocity = { vx: 0.5, vy: 0.4, rot: 0.8 };
const SIM_DT = 0.1; // krok symulacji trybu manualnego z szukaniem [s]
const SIM_REVEAL_M = 3.0; // zasięg „mapowania” wokół robota
const SIM_SEE_M = 2.6; // z tej odległości przednie kamery „widzą” przedmiot
const SIM_FOUND_S = 2.5; // tyle sekund patrzenia (z >= 2 miejsc) do FOUND

function speed(): number {
  const value = Number(new URLSearchParams(location.search).get('speed'));
  return value > 0 ? value : 1;
}

export class MockApi implements Api {
  readonly mode = 'mock' as const;

  private connection: ConnectionInfo = { hostname: '192.168.80.3', username: 'user', hasPassword: true };
  private references: MockReference[] = [];
  private listeners = new Set<(event: StreamEvent) => void>();
  private session: Promise<Session> | null = null;
  private timers: ReturnType<typeof setTimeout>[] = [];
  private status: StatusInfo = idleStatus();
  private nameCounter = 0;
  private demo: Promise<DemoManifest | null> | null = null;
  private manual: ManualState = idleManual();
  private manualListeners = new Set<(event: ManualEvent) => void>();
  private manualTimer: ReturnType<typeof setTimeout> | null = null;
  private manualCommand: { velocity: Velocity; at: number } | null = null;
  private manualSim: ManualSim | null = null;

  async getConnection(): Promise<ConnectionInfo> {
    return { ...this.connection };
  }

  async connect(req: ConnectionRequest): Promise<void> {
    await wait(1200);
    if (!req.hostname.trim()) throw new Error('Podaj adres robota.');
    this.connection = {
      hostname: req.hostname.trim(),
      username: req.username.trim(),
      hasPassword: this.connection.hasPassword || req.password.length > 0,
    };
  }

  async listReferences(): Promise<ReferenceImage[]> {
    return this.references.map(({ name, imageUrl, maskUrl }) => ({ name, imageUrl, maskUrl }));
  }

  async uploadReferences(files: File[]): Promise<void> {
    for (const file of files) {
      await wait(250);
      this.nameCounter += 1;
      const base = (file.name || 'zdjecie').replace(/\.[^.]+$/, '');
      this.references.push({
        name: `${base}_${this.nameCounter}`,
        imageUrl: URL.createObjectURL(file),
        maskUrl: null,
        size: file.size,
        file: file.name,
      });
    }
  }

  async deleteReference(name: string): Promise<void> {
    this.references = this.references.filter((r) => r.name !== name);
  }

  async proposeMasks(): Promise<void> {
    const todo = this.references.filter((r) => r.maskUrl === null);
    if (this.references.length < 2) throw new Error('Dodaj co najmniej 2 zdjęcia obiektu.');
    await wait(900 + 400 * todo.length);
    const demo = await this.loadDemo();
    for (const ref of todo) {
      // zdjęcie demo: telefon potrafi zmienić nazwę pliku, rozmiar zostaje
      const known = demo?.references.find((d) => d.size === ref.size) ?? demo?.references.find((d) => d.file === ref.file);
      if (known) {
        ref.maskUrl = DEMO_BASE + known.mask;
        continue;
      }
      const px = await loadPixels(ref.imageUrl);
      ref.maskUrl = await maskToUrl(autoMask(px), px.w, px.h);
    }
  }

  async segment(name: string, points: MaskPoint[]): Promise<string> {
    const ref = this.find(name);
    await wait(250);
    const px = await loadPixels(ref.imageUrl);
    return maskToUrl(pointsMask(px, points), px.w, px.h);
  }

  async saveMask(name: string, points: MaskPoint[], empty: boolean): Promise<void> {
    const ref = this.find(name);
    const px = await loadPixels(ref.imageUrl);
    const mask = empty ? new Uint8Array(px.w * px.h) : pointsMask(px, points);
    ref.maskUrl = await maskToUrl(mask, px.w, px.h);
  }

  async buildModel(): Promise<void> {
    if (this.references.filter((r) => r.maskUrl).length < 2) throw new Error('Potrzebne są co najmniej 2 zdjęcia z maską.');
    await wait(3500);
  }

  async startManual({ search }: { search: boolean }): Promise<void> {
    if (this.status.running) throw new Error('Trwa misja poszukiwania — zatrzymaj ją przed trybem manualnym.');
    if (this.manual.running) throw new Error('Tryb manualny już działa.');
    const session = search ? await this.loadSession() : null;
    await wait(200);
    this.setManual({ ...idleManual(), status: 'connecting', running: true, limits: MANUAL_LIMITS, search });
    this.manualTimer = setTimeout(() => {
      this.setManual({ ...this.manual, status: 'running', velocity: { vx: 0, vy: 0, rot: 0 } });
      if (session) this.startManualSim(session);
    }, MANUAL_CONNECTING_MS);
  }

  async stopManual(): Promise<void> {
    if (!this.manual.running) throw new Error('Tryb manualny nie działa.');
    if (this.manualTimer) clearTimeout(this.manualTimer);
    this.stopManualSim();
    await wait(400);
    this.manualCommand = null;
    this.setManual({ ...this.manual, status: 'stopped', running: false, velocity: null });
  }

  openManual(listener: (event: ManualEvent) => void): ManualLink {
    this.manualListeners.add(listener);
    setTimeout(() => {
      listener({ type: 'link', connected: true });
      listener({ type: 'status', state: this.manual });
    }, 0);
    // Stan z „robota” co 200 ms, jak w backendzie: komenda starsza niż deadman wraca do zera.
    const ticker = setInterval(() => {
      if (this.manual.status !== 'running') return;
      const live = this.liveCommand();
      listener({
        type: 'status',
        state: {
          ...this.manual,
          velocity: { vx: live.vx * MANUAL_LIMITS.vx, vy: live.vy * MANUAL_LIMITS.vy, rot: live.rot * MANUAL_LIMITS.rot },
        },
      });
    }, 200);
    return {
      send: (velocity) => {
        if (this.manual.status !== 'running') return;
        const clamp = (v: number) => Math.max(-1, Math.min(1, v));
        this.manualCommand = {
          velocity: { vx: clamp(velocity.vx), vy: clamp(velocity.vy), rot: clamp(velocity.rot) },
          at: Date.now(),
        };
      },
      close: () => {
        clearInterval(ticker);
        this.manualListeners.delete(listener);
        this.manualCommand = null;
      },
    };
  }

  /** Komenda z aplikacji po deadmanie, znormalizowana [-1, 1]. */
  private liveCommand(): Velocity {
    const cmd = this.manualCommand;
    return cmd && Date.now() - cmd.at <= MANUAL_DEADMAN_MS ? cmd.velocity : { vx: 0, vy: 0, rot: 0 };
  }

  /** Tryb manualny z szukaniem: robot jeździ po mapie z nagrania, klatki idą strumieniem misji. */
  private startManualSim(session: Session) {
    const full = new Uint8Array(session.rows * session.cols);
    let target: Point | null = null;
    for (const frame of session.frames) {
      applyDiff(full, frame);
      if (frame.search?.target) target = frame.search.target;
    }
    const start = session.frames[0].robot;
    const sim: ManualSim = {
      session,
      full,
      cells: new Uint8Array(full.length),
      target,
      x: start.x,
      y: start.y,
      yaw: start.yaw,
      trajectory: [[start.x, start.y]],
      seen: 0,
      views: [],
      mode: 'EXPLORE',
      iteration: 0,
      timer: setInterval(() => this.stepManualSim(), SIM_DT * 1000),
    };
    this.manualSim = sim;
    this.revealAround(sim);
  }

  private stopManualSim() {
    if (this.manualSim) clearInterval(this.manualSim.timer);
    this.manualSim = null;
  }

  private stepManualSim() {
    const sim = this.manualSim;
    if (!sim) return;
    const { session } = sim;
    const cmd = this.liveCommand();
    const vx = cmd.vx * MANUAL_LIMITS.vx;
    const vy = cmd.vy * MANUAL_LIMITS.vy;
    const c = Math.cos(sim.yaw);
    const s = Math.sin(sim.yaw);
    const dx = (c * vx - s * vy) * SIM_DT;
    const dy = (s * vx + c * vy) * SIM_DT;
    const free = (x: number, y: number) => {
      // korpus ~0,25 m: osiem punktów na okręgu + środek
      for (let k = 0; k <= 8; k += 1) {
        const r = k === 8 ? 0 : 0.25;
        const a = (k * Math.PI) / 4;
        if (this.cellAt(sim.full, session, x + r * Math.cos(a), y + r * Math.sin(a)) === 2) return false;
      }
      return true;
    };
    // ściana blokuje; wzdłuż niej robot sunie (jak omijanie przeszkód Spota)
    if (free(sim.x + dx, sim.y + dy)) {
      sim.x += dx;
      sim.y += dy;
    } else if (free(sim.x + dx, sim.y)) {
      sim.x += dx;
    } else if (free(sim.x, sim.y + dy)) {
      sim.y += dy;
    }
    sim.yaw = Math.atan2(Math.sin(sim.yaw + cmd.rot * MANUAL_LIMITS.rot * SIM_DT), Math.cos(sim.yaw + cmd.rot * MANUAL_LIMITS.rot * SIM_DT));
    const last = sim.trajectory[sim.trajectory.length - 1];
    if (Math.hypot(sim.x - last[0], sim.y - last[1]) > 0.05) sim.trajectory.push([sim.x, sim.y]);
    this.revealAround(sim);

    // „detektor”: przedmiot w polu widzenia przednich kamer, blisko i bez ściany po drodze
    if (sim.target && sim.mode !== 'FOUND') {
      const [tx, ty] = sim.target;
      const dist = Math.hypot(tx - sim.x, ty - sim.y);
      const bearing = Math.atan2(ty - sim.y, tx - sim.x) - sim.yaw;
      const err = Math.abs(Math.atan2(Math.sin(bearing), Math.cos(bearing)));
      if (dist < SIM_SEE_M && err < 0.9 && this.lineOfSight(sim, tx, ty)) {
        sim.seen += SIM_DT;
        if (!sim.views.some(([x, y]) => Math.hypot(x - sim.x, y - sim.y) < 0.5)) sim.views.push([sim.x, sim.y]);
        sim.mode = sim.seen >= SIM_FOUND_S && sim.views.length >= 2 ? 'FOUND' : 'VERIFY';
      }
    }

    sim.iteration += 1;
    if (sim.iteration % 2 !== 0) return; // klatka co 0,2 s, jak strumień backendu
    const probability = sim.mode === 'FOUND' ? 0.95 : sim.mode === 'VERIFY' ? Math.min(0.9, 0.5 + sim.seen / 6) : 0;
    const search: SearchInfo = { mode: sim.mode, target: sim.mode === 'EXPLORE' ? null : sim.target, probability };
    this.emit({
      type: 'snapshot',
      snapshot: {
        iteration: sim.iteration,
        status: 'running',
        resolution: session.resolution,
        halfExtent: session.half_extent,
        originXY: session.origin_xy,
        rows: session.rows,
        cols: session.cols,
        cells: sim.cells.slice(),
        robot: { x: sim.x, y: sim.y, yaw: sim.yaw },
        trajectory: decimate(sim.trajectory.slice()),
        path: [],
        goal: null,
        message:
          sim.mode === 'FOUND'
            ? 'Obiekt znaleziony — zaznaczony na mapie.'
            : sim.mode === 'VERIFY'
              ? 'Podejrzany obiekt — podjedź i obejrzyj go z kilku stron.'
              : null,
        search,
      },
    });
  }

  private cellIndex(session: Session, x: number, y: number): number {
    const res = session.resolution;
    const col = Math.floor((x - (session.origin_xy[0] - session.half_extent)) / res);
    const row = Math.floor((y - (session.origin_xy[1] - session.half_extent)) / res);
    return row >= 0 && row < session.rows && col >= 0 && col < session.cols ? row * session.cols + col : -1;
  }

  private cellAt(cells: Uint8Array, session: Session, x: number, y: number): number {
    const i = this.cellIndex(session, x, y);
    return i < 0 ? 2 : cells[i];
  }

  private lineOfSight(sim: ManualSim, x: number, y: number): boolean {
    const dist = Math.hypot(x - sim.x, y - sim.y);
    const steps = Math.ceil(dist / (sim.session.resolution / 2));
    for (let k = 1; k < steps - 2; k += 1) {
      const t = k / steps;
      if (this.cellAt(sim.full, sim.session, sim.x + (x - sim.x) * t, sim.y + (y - sim.y) * t) === 2) return false;
    }
    return true;
  }

  /** Odkrywa komórki w zasięgu „czujników” (z linią widzenia, żeby nie widzieć przez ściany). */
  private revealAround(sim: ManualSim) {
    const { session } = sim;
    const res = session.resolution;
    const r = Math.ceil(SIM_REVEAL_M / res);
    for (let i = -r; i <= r; i += 1) {
      for (let j = -r; j <= r; j += 1) {
        if (i * i + j * j > r * r) continue;
        const x = sim.x + j * res;
        const y = sim.y + i * res;
        const idx = this.cellIndex(session, x, y);
        if (idx < 0 || sim.cells[idx] !== 0 || sim.full[idx] === 0) continue;
        if (this.lineOfSight(sim, x, y)) sim.cells[idx] = sim.full[idx];
      }
    }
  }

  private setManual(state: ManualState) {
    this.manual = state;
    this.manualListeners.forEach((listener) => listener({ type: 'status', state }));
  }

  subscribeCamera(): () => void {
    return () => {};
  }

  cameraProbabilityUrl(): null {
    return null;
  }

  probabilityMapUrl(): null {
    return null;
  }

  async missionCapture(): Promise<MissionCapture> {
    const found = this.status.search?.mode === 'FOUND';
    const demo = found ? await this.loadDemo() : null;
    // found.jpg z Colaba to zdjęcie z mapą cieplną prawdopodobieństwa — pasuje do obu widoków.
    const photo = demo?.found ? DEMO_BASE + demo.found : null;
    const none = { frontleft: null, frontright: null, left: null, right: null, back: null };
    return {
      found,
      objectCamera: found ? 'frontleft' : null,
      images: { ...none, frontleft: photo },
      probabilityImages: { ...none, frontleft: photo },
    };
  }

  private loadDemo(): Promise<DemoManifest | null> {
    if (this.demo === null) {
      this.demo = fetch(`${DEMO_BASE}manifest.json`)
        .then((r) => (r.ok && r.headers.get('content-type')?.includes('json') ? (r.json() as Promise<DemoManifest>) : null))
        .catch(() => null);
    }
    return this.demo;
  }

  subscribe(listener: (event: StreamEvent) => void): () => void {
    this.listeners.add(listener);
    setTimeout(() => {
      listener({ type: 'link', connected: true });
      listener({ type: 'status', status: this.status });
    }, 0);
    return () => {
      this.listeners.delete(listener);
    };
  }

  /** Nagranie jedzie swoim tempem — prędkość tylko zapamiętujemy (jak MockExplorationEngine). */
  missionSpeed = 0.35;

  async setMissionSpeed(speed: number): Promise<void> {
    if (!this.status.running) throw new Error('Brak aktywnej sesji eksploracji.');
    this.missionSpeed = speed;
  }

  async startMission({ speed: missionSpeed }: { speed?: number } = {}): Promise<void> {
    if (missionSpeed) this.missionSpeed = missionSpeed;
    if (this.status.running) throw new Error('Misja już trwa.');
    if (this.manual.running) throw new Error('Działa tryb manualny — zakończ go przed misją poszukiwania.');
    const session = await this.loadSession();
    this.clearTimers();
    this.setStatus({ ...idleStatus(), status: 'connecting', running: true });

    const factor = speed();
    const cells = new Uint8Array(session.rows * session.cols);
    const trajectory: Point[] = [];
    let last: Snapshot | null = null;

    this.timers.push(
      setTimeout(() => this.setStatus({ ...idleStatus(), status: 'running', running: true }), CONNECTING_MS / factor),
    );
    session.frames.forEach((frame, index) => {
      const at = (CONNECTING_MS + frame.t * 1000) / factor;
      this.timers.push(
        setTimeout(() => {
          applyDiff(cells, frame);
          trajectory.push(...frame.trajectory_tail);
          last = {
            iteration: frame.iteration,
            status: frame.status,
            resolution: session.resolution,
            halfExtent: session.half_extent,
            originXY: session.origin_xy,
            rows: session.rows,
            cols: session.cols,
            cells: cells.slice(),
            robot: frame.robot,
            trajectory: decimate(trajectory.slice()),
            path: frame.path,
            goal: frame.goal,
            message: frame.message,
            search: frame.search,
          };
          this.emit({ type: 'snapshot', snapshot: last });
          this.status = { ...this.status, iteration: frame.iteration, search: last.search, message: frame.message };
          if (index === session.frames.length - 1) {
            this.setStatus({
              ...this.status,
              status: session.final_status,
              running: false,
              error: session.error,
            });
          }
        }, at),
      );
    });
  }

  async stopMission(): Promise<void> {
    if (!this.status.running) throw new Error('Brak aktywnej sesji eksploracji.');
    this.clearTimers();
    await wait(400);
    this.setStatus({ ...this.status, status: 'stopped', running: false });
  }

  private find(name: string): MockReference {
    const ref = this.references.find((r) => r.name === name);
    if (!ref) throw new Error(`Nieznane zdjęcie ${name}`);
    return ref;
  }

  private loadSession(): Promise<Session> {
    if (this.session === null) {
      this.session = fetch(`${import.meta.env.BASE_URL}mock/session.json`).then((r) => {
        if (!r.ok) throw new Error('Brak nagrania misji (public/mock/session.json).');
        return r.json() as Promise<Session>;
      });
      this.session.catch(() => {
        this.session = null;
      });
    }
    return this.session;
  }

  private setStatus(status: StatusInfo) {
    this.status = status;
    this.emit({ type: 'status', status });
  }

  private emit(event: StreamEvent) {
    this.listeners.forEach((listener) => listener(event));
  }

  private clearTimers() {
    this.timers.forEach(clearTimeout);
    this.timers = [];
  }

  // ---------- eksperyment (symulacja: szukanie -> powrót na start, bez mapy) ----------

  private experiment: ExperimentState = { id: null, title: '', kind: 'beta', status: 'idle', error: null, current: null, startedAt: null, runs: [] };
  private experimentTimer: ReturnType<typeof setTimeout> | null = null;

  async experimentState(): Promise<ExperimentState> {
    return { ...this.experiment, runs: this.experiment.runs.map((run) => ({ ...run })) };
  }

  async startExperiment(config: ExperimentConfig): Promise<ExperimentState> {
    if (this.experiment.status === 'running') throw new Error('Eksperyment już trwa.');
    if (this.status.running) throw new Error('Trwa misja — zakończ ją przed eksperymentem.');
    const plan: number[] = [];
    for (let r = 0; r < config.repeats; r += 1) {
      const block = [...config.values];
      if (config.shuffle) block.sort(() => Math.random() - 0.5);
      plan.push(...block);
    }
    const now = new Date();
    this.experiment = {
      id: now.toISOString().slice(0, 19).replace(/[-:]/g, '').replace('T', '-'),
      title: config.title,
      kind: config.kind,
      status: 'running',
      error: null,
      current: null,
      startedAt: now.toISOString(),
      runs: plan.map((value, k) => ({
        index: k + 1,
        value,
        beta: config.kind === 'beta' ? value : config.beta,
        vMax: config.kind === 'speed' ? value : config.speed,
        status: 'pending',
        outcome: null,
        tFoundS: null,
        durationS: null,
        pathLengthM: null,
        verifyTargets: null,
        returnedHome: null,
        returnS: null,
        homeErrorM: null,
        error: null,
        hasMaps: false,
      })),
    };
    this.runMockExperiment(0, config);
    return this.experimentState();
  }

  async stopExperiment(): Promise<void> {
    if (this.experiment.status !== 'running') throw new Error('Żaden eksperyment nie trwa.');
    if (this.experimentTimer) clearTimeout(this.experimentTimer);
    this.experimentTimer = null;
    this.experiment.runs.forEach((run) => {
      if (run.status === 'running') Object.assign(run, { status: 'done', outcome: 'stopped' });
      else if (run.status === 'pending') run.status = 'skipped';
    });
    this.experiment = { ...this.experiment, status: 'stopped', current: null };
    this.setStatus({ ...idleStatus(), status: 'stopped' });
  }

  async experimentFiles(): Promise<ExperimentFile[]> {
    return [];
  }

  async experimentRuns(id: string): Promise<SavedExperiment> {
    if (id !== this.experiment.id) throw new Error('Mock pamięta tylko bieżący eksperyment.');
    const { title, kind, runs } = await this.experimentState();
    return { id, title, kind, runs };
  }

  experimentCsvUrl(): null {
    return null;
  }

  experimentRunImageUrl(): null {
    return null;
  }

  // ---------- kalibracja detektora (symulacja: rosnące pokrycie, ~1% fałszywych alarmów) ----------

  private calibration: CalibrationState = {
    active: false, id: null, title: '', scenario: null, startedAt: null, lastCycleAgeS: null, error: null, object: null, stats: null, last: null,
  };
  private calibrationTimer: ReturnType<typeof setInterval> | null = null;
  private calibrationFilesList: CalibrationFile[] = [];

  async calibrationState(): Promise<CalibrationState> {
    return structuredClone(this.calibration);
  }

  async startCalibration(config: CalibrationConfig): Promise<CalibrationState> {
    if (this.calibration.active) throw new Error('Nagrywanie już trwa.');
    const rEdges = [0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, null];
    const aEdges = [0, 0.3333, 0.6667, null];
    const zeros = () => rEdges.slice(0, -1).map(() => aEdges.slice(0, -1).map(() => 0));
    const object = config.scenario === 'object' ? { looks: zeros(), hits: zeros(), cellLooks: 0, cellHits: 0 } : null;
    const stats: CalibrationStats = { cycles: 0, rows: 0, hits: 0, cells: 0, coverage: { rEdges, aEdges, looks: zeros(), hits: zeros() }, object };
    const now = new Date();
    this.calibration = {
      ...this.calibration,
      active: true,
      id: now.toISOString().slice(0, 19).replace(/[-:]/g, '').replace('T', '-'),
      title: config.title,
      scenario: config.scenario,
      startedAt: now.toISOString(),
      lastCycleAgeS: null,
      error: null,
      stats,
    };
    this.calibrationTimer = setInterval(() => {
      const st = this.calibration.stats;
      if (!st || !(this.status.running || this.manual.status === 'running')) return; // dane płyną tylko w sesji z kamerami
      st.cycles += 1;
      st.coverage.looks.forEach((row, i) =>
        row.forEach((_, j) => {
          const looks = Math.round(Math.random() * 60 * Math.exp(-i / 4));
          const hits = Math.random() < looks * 0.01 ? 1 : 0;
          st.coverage.looks[i][j] += looks;
          st.coverage.hits[i][j] += hits;
          st.rows += looks;
          st.hits += hits;
        }),
      );
      st.cells = Math.min(4000, st.cells + 25);
      if (st.object) {
        if (!this.calibration.object) this.calibration.object = { xy: [[3.4, 1.0]], cycle: st.cycles, frontOffsetM: 0.42 };
        const i = Math.floor(Math.random() * 7);
        const j = Math.floor(Math.random() * 3);
        const hit = Math.random() < Math.max(0, 0.9 - i * 0.2) ? 1 : 0;
        st.object.looks[i][j] += 1;
        st.object.hits[i][j] += hit;
        st.object.cellLooks += 2;
        st.object.cellHits += 2 * hit;
      }
      this.calibration.lastCycleAgeS = 0.4;
    }, 1000);
    return this.calibrationState();
  }

  async stopCalibration(): Promise<void> {
    if (!this.calibration.active) throw new Error('Nagrywanie nie trwa.');
    if (this.calibrationTimer) clearInterval(this.calibrationTimer);
    this.calibrationTimer = null;
    const { id, title, scenario, stats } = this.calibration;
    if (id && stats) {
      this.calibrationFilesList.unshift({
        id, title, scenario: scenario ?? 'no_object', rows: stats.rows, cycles: stats.cycles, hits: stats.hits,
        object: stats.object, hasObjectCsv: Boolean(stats.object),
        sizeKb: Math.round(stats.rows * 0.12), modified: new Date().toISOString(),
      });
    }
    this.calibration = {
      ...this.calibration,
      active: false, id: null, title: '', scenario: null, startedAt: null, lastCycleAgeS: null, object: null, stats: null,
      last: id && stats ? { id, title, ...stats } : this.calibration.last,
    };
  }

  async calibrationFiles(): Promise<CalibrationFile[]> {
    return this.calibrationFilesList.map((f) => ({ ...f }));
  }

  calibrationFileUrl(): null {
    return null;
  }

  /** Przejazd k: ~4 s szukania (czas „znalezienia” krótszy dla większej beta) + ~2 s powrotu. */
  private runMockExperiment(k: number, config: ExperimentConfig) {
    const runs = this.experiment.runs;
    if (k >= runs.length) {
      this.experiment = { ...this.experiment, status: 'finished', current: null };
      this.setStatus({ ...idleStatus(), status: 'finished' });
      return;
    }
    const run = runs[k];
    const factor = speed();
    run.status = 'running';
    this.experiment = { ...this.experiment, current: k };
    this.setStatus({ ...idleStatus(), status: 'running', running: true, phase: 'search' });
    this.experimentTimer = setTimeout(() => {
      const found = Math.random() > 0.15;
      const tFound = Math.round((240 - 120 * (run.beta ?? 0.5) - 150 * (run.vMax ?? 0.3) + Math.random() * 90) * 10) / 10;
      Object.assign(run, {
        outcome: found ? 'found' : 'timeout',
        tFoundS: found ? tFound : null,
        durationS: found ? tFound : config.timeLimitS,
        pathLengthM: Math.round(tFound * 0.25 * 10) / 10,
        verifyTargets: Math.floor(Math.random() * 3),
      });
      this.setStatus({ ...idleStatus(), status: 'running', running: true, phase: 'homing' });
      this.experimentTimer = setTimeout(() => {
        Object.assign(run, { status: 'done', returnedHome: true, returnS: 35, homeErrorM: Math.round(Math.random() * 12) / 100 });
        this.setStatus({ ...idleStatus(), status: 'finished' });
        this.experimentTimer = setTimeout(() => this.runMockExperiment(k + 1, config), (config.pauseS * 1000) / factor);
      }, 2000 / factor);
    }, 4000 / factor);
  }
}

function idleManual(): ManualState {
  return { status: 'idle', running: false, error: null, velocity: null, limits: null, search: false };
}

type ManualSim = {
  session: Session;
  full: Uint8Array; // pełna mapa z końca nagrania (świat)
  cells: Uint8Array; // to, co robot już „zmapował”
  target: Point | null;
  x: number;
  y: number;
  yaw: number;
  trajectory: Point[];
  seen: number; // ile sekund przedmiot był w kadrze
  views: Point[]; // różne miejsca, z których go widziano
  mode: SearchInfo['mode'];
  iteration: number;
  timer: ReturnType<typeof setInterval>;
};

function idleStatus(): StatusInfo {
  return {
    status: 'idle',
    running: false,
    iteration: 0,
    error: null,
    message: null,
    search: null,
    blindCameras: [],
    visionAvailable: true,
  };
}

/** grid_diff = zlib(indeksy uint32 LE + wartości uint8) zmienionych komórek. */
function applyDiff(cells: Uint8Array, frame: SessionFrame) {
  if (!frame.grid_diff) return;
  const raw = inflate(base64ToBytes(frame.grid_diff));
  const k = frame.grid_diff_count;
  const view = new DataView(raw.buffer, raw.byteOffset, raw.byteLength);
  for (let i = 0; i < k; i += 1) {
    cells[view.getUint32(i * 4, true)] = raw[4 * k + i];
  }
}
