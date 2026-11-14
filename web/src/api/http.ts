/** Prawdziwy backend (FastAPI) przez proxy Vite pod /api. */

import { decodeGrid } from '../lib/grid';
import type {
  Api,
  CameraSource,
  ConnectionInfo,
  ConnectionRequest,
  ManualEvent,
  ManualLink,
  ManualState,
  ManualStatus,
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
    return { found: Boolean(data.found), objectCamera: data.object_camera ?? null, images, probabilityImages, upright: false };
  }

  cameraUrl(source: CameraSource): string {
    return `${BASE}/exploration/camera/${source}/frame.jpg`;
  }

  cameraProbabilityUrl(source: CameraSource): string {
    return `${BASE}/exploration/camera/${source}/overlay.png?mode=probability`;
  }

  probabilityMapUrl(): string {
    return `${BASE}/exploration/map.png?layer=probability`;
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
