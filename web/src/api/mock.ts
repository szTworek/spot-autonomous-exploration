/**
 * Tryb mock: aplikacja bez backendu i bez robota.
 * - misja: odtwarzanie public/mock/session.json — nagrania prawdziwego ExplorationEngine na symulowanym
 *   Spocie (tools/generate_mock_session.py), w tempie nagrania; klatki mają ten sam format co strumień,
 * - zdjęcia i maski: w pamięci przeglądarki; zdjęcia demo (public/mock/demo, z notebooka Colab) dostają
 *   prawdziwe maski SAM rozpoznane po rozmiarze pliku, inne — prostą segmentację po kolorze (lib/segment.ts),
 * - zrzut kamer na koniec misji: przy znalezieniu zdjęcie przedmiotu = public/mock/demo/found.jpg (mapa
 *   cieplna modelu Alberta), jeśli jest; pozostałe kamery = placeholdery,
 * - połączenie, budowa modelu: tylko opóźnienia, jak w prawdziwym backendzie,
 * - tryb manualny: udawane wstawanie, komendy tylko odbijane w stanie (kamery = placeholdery).
 * Tempo odtwarzania można zmienić parametrem ?speed=2 w adresie.
 */

import { base64ToBytes, decimate } from '../lib/grid';
import { autoMask, loadPixels, maskToUrl, pointsMask } from '../lib/segment';
import { inflate } from 'pako';
import type {
  Api,
  ConnectionInfo,
  ConnectionRequest,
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

  async startManual(): Promise<void> {
    if (this.status.running) throw new Error('Trwa misja poszukiwania — zatrzymaj ją przed trybem manualnym.');
    if (this.manual.running) throw new Error('Tryb manualny już działa.');
    await wait(200);
    this.setManual({ ...idleManual(), status: 'connecting', running: true, limits: MANUAL_LIMITS });
    this.manualTimer = setTimeout(() => {
      this.setManual({ ...this.manual, status: 'running', velocity: { vx: 0, vy: 0, rot: 0 } });
    }, MANUAL_CONNECTING_MS);
  }

  async stopManual(): Promise<void> {
    if (!this.manual.running) throw new Error('Tryb manualny nie działa.');
    if (this.manualTimer) clearTimeout(this.manualTimer);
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
      const cmd = this.manualCommand;
      const live = cmd && Date.now() - cmd.at <= MANUAL_DEADMAN_MS ? cmd.velocity : { vx: 0, vy: 0, rot: 0 };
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

  private setManual(state: ManualState) {
    this.manual = state;
    this.manualListeners.forEach((listener) => listener({ type: 'status', state }));
  }

  cameraUrl(): null {
    return null;
  }

  async missionCapture(): Promise<MissionCapture> {
    const found = this.status.search?.mode === 'FOUND';
    const demo = found ? await this.loadDemo() : null;
    const photo = demo?.found ? DEMO_BASE + demo.found : null;
    return {
      found,
      objectCamera: found ? 'frontleft' : null,
      images: { frontleft: photo, frontright: null, left: null, right: null, back: null },
      upright: true,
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

  async startMission(): Promise<void> {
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
          this.status = { ...this.status, iteration: frame.iteration, search: frame.search, message: frame.message };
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
}

function idleManual(): ManualState {
  return { status: 'idle', running: false, error: null, velocity: null, limits: null };
}

function idleStatus(): StatusInfo {
  return { status: 'idle', running: false, iteration: 0, error: null, message: null, search: null, blindCameras: [] };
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
