import { useEffect, useRef, useState, type ReactNode } from 'react';

import { api } from '../api';
import type { ManualLink, ManualState, SearchInfo, Snapshot, Velocity } from '../api/types';
import {
  Banner,
  Chip,
  CamGrid,
  Column,
  ConsoleBar,
  LayerSwitch,
  LiveCam,
  MANUAL_SPEED_KEY,
  MapSwitch,
  MapZoneView,
  Panel,
  ProbCam,
  SpeedSlider,
  SplitBody,
  StopButton,
  Tele,
  VIEW_CAMERAS,
  ViewTile,
  Zone,
  isCamView,
  isMapView,
  useConsoleKeys,
  useStoredNumber,
  useViewSlots,
  type CamView,
  type MapViewKey,
  type Tone,
} from '../components/Console';
import { Joystick, type Stick } from '../components/Joystick';
import type { MapMarker } from '../components/MapCanvas';
import { CAMERAS } from '../components/ui';
import { formatDuration } from '../lib/grid';

const SEND_MS = 100; // ~10 komend/s; backend zatrzymuje robota po 0,5 s ciszy
/** Suwak prędkości: ułamek limitów backendu (max_vx, max_vy, max_rot), liniowo. */
const FACTOR = { min: 0.1, max: 1, step: 0.05, initial: 0.35 };

/** Klawisz -> [oś, znak]. W/S przód/tył, A/D obrót, Q/E krok w bok (strzałki jak W/S/A/D). */
const KEYS: Record<string, [keyof Velocity, number]> = {
  KeyW: ['vx', 1],
  ArrowUp: ['vx', 1],
  KeyS: ['vx', -1],
  ArrowDown: ['vx', -1],
  KeyA: ['rot', 1],
  ArrowLeft: ['rot', 1],
  KeyD: ['rot', -1],
  ArrowRight: ['rot', -1],
  KeyQ: ['vy', 1],
  KeyE: ['vy', -1],
};

const KEY_HINTS: { code: string; key: string; hint: string }[] = [
  { code: 'KeyQ', key: 'Q', hint: 'bok ←' },
  { code: 'KeyW', key: 'W', hint: 'przód' },
  { code: 'KeyE', key: 'E', hint: 'bok →' },
  { code: 'KeyA', key: 'A', hint: 'obrót ↺' },
  { code: 'KeyS', key: 'S', hint: 'tył' },
  { code: 'KeyD', key: 'D', hint: 'obrót ↻' },
];

const ZERO: Velocity = { vx: 0, vy: 0, rot: 0 };
const isZero = (v: Velocity) => v.vx === 0 && v.vy === 0 && v.rot === 0;

const IDLE: ManualState = { status: 'idle', running: false, error: null, velocity: null, limits: null, search: false };

/** Wynik sesji ręcznej z szukaniem — dla ekranu podsumowania. */
export type ManualSummary = { snapshot: Snapshot | null; durationMs: number };

function searchChip(search: SearchInfo | null | undefined): { label: string; tone: Tone } {
  if (search?.mode === 'FOUND') return { label: 'Znaleziono przedmiot', tone: 'found' };
  if (search?.mode === 'VERIFY') return { label: `Podejrzany obiekt · P=${search.probability.toFixed(2)}`, tone: 'verify' };
  return { label: 'Szukanie przedmiotu', tone: 'muted' };
}

function phase(state: ManualState, starting: boolean): { label: string; tone: Tone } {
  if (state.status === 'error') return { label: 'Błąd', tone: 'err' };
  if (state.status === 'running') return { label: 'Sterowanie ręczne', tone: 'manual' };
  if (state.status === 'stopped') return { label: 'Zatrzymany', tone: 'wait' };
  return { label: starting || state.status === 'connecting' ? 'Robot wstaje' : 'Tryb manualny', tone: 'wait' };
}

const fmt = (v: number) => (Math.abs(v) < 0.005 ? '0.00' : v.toFixed(2));
const camLabel = (source: string) => CAMERAS.find((c) => c.source === source)!.label;

/** search: sterowanie z szukaniem przedmiotu — mapa z zaznaczonym obiektem i prawdopodobieństwo na mapie i zdjęciach.
 *  STOP kończy sesję od razu (bez potwierdzenia): z szukaniem -> onFinished (podsumowanie), bez -> onExit. */
export function Manual({
  search,
  onExit,
  onFinished,
  aside = null,
  mapMarkers,
}: {
  search: boolean;
  /** Dodatkowy panel w prawej kolumnie nad sterowaniem (np. stan nagrania kalibracji). */
  aside?: ReactNode;
  /** Dodatkowe punkty na mapie (np. znane położenie obiektu w nagraniu kalibracji). */
  mapMarkers?: MapMarker[];
  /** Powrót na ekran startowy; notice = krótki komunikat (np. czas zakończonej sesji). */
  onExit: (notice?: string) => void;
  onFinished: (summary: ManualSummary) => void;
}) {
  const [state, setState] = useState<ManualState>(IDLE);
  const [linkUp, setLinkUp] = useState(true);
  const [starting, setStarting] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Dwie strefy: kamery (lewa połowa — przy sterowaniu najważniejsze) i mapy z przełącznikiem (prawa, tylko z szukaniem).
  const { main: bigCam, slots: smallCams, select: selectCam } = useViewSlots('front', ['left', 'back', 'right']);
  const [mapView, setMapView] = useState<MapViewKey>('map');
  const [layer, setLayer] = useState<'photo' | 'prob'>('photo');
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [factor, setFactor] = useStoredNumber(MANUAL_SPEED_KEY, FACTOR.initial, FACTOR.min, FACTOR.max);
  const [pressed, setPressed] = useState<Set<string>>(new Set());
  const [stopping, setStopping] = useState(false);
  const [blind, setBlind] = useState<string[]>([]);
  const [startedAt, setStartedAt] = useState<number | null>(null);

  const link = useRef<ManualLink | null>(null);
  const stick = useRef<Stick>({ x: 0, y: 0 });
  const keys = useRef<Set<string>>(new Set());
  const factorRef = useRef(factor);
  const sentZero = useRef(true);
  const snapshotRef = useRef<Snapshot | null>(null);

  factorRef.current = factor;
  const ready = state.status === 'running' && linkUp;
  const readyRef = useRef(ready);
  readyRef.current = ready;

  // Kanał sterowania i start sesji (robot loguje się, włącza silniki i wstaje).
  useEffect(() => {
    link.current = api.openManual((event) => {
      if (event.type === 'link') setLinkUp(event.connected);
      else setState(event.state);
    });
    api
      .startManual({ search })
      .catch((e: Error) => setError(e.message))
      .finally(() => setStarting(false));
    // Niesprawne kamery z backendu (BLIND_CAMERAS) — te same, co w misji.
    // Z szukaniem: mapa i wykrycie obiektu przychodzą strumieniem misji (/exploration/stream).
    const off = api.subscribe((event) => {
      if (event.type === 'status') setBlind(event.status.blindCameras);
      else if (event.type === 'snapshot' && search) {
        snapshotRef.current = event.snapshot;
        setSnapshot(event.snapshot);
      }
    });
    return () => {
      off();
      link.current?.close();
      link.current = null;
    };
  }, []);

  useEffect(() => {
    if (state.status === 'running' && startedAt === null) setStartedAt(Date.now());
  }, [state.status, startedAt]);

  // Pętla komend: joystick + klawisze -> prędkość, ~10 razy/s. Puszczone sterowanie = jedno zero.
  useEffect(() => {
    const timer = setInterval(() => {
      const v = currentVelocity(stick.current, keys.current, factorRef.current);
      if (!readyRef.current) return;
      if (!isZero(v)) {
        link.current?.send(v);
        sentZero.current = false;
      } else if (!sentZero.current) {
        link.current?.send(ZERO);
        sentZero.current = true;
      }
    }, SEND_MS);
    return () => clearInterval(timer);
  }, []);

  // WASD / strzałki (pomijane, gdy fokus jest w polu tekstowym albo na suwaku — strzałki przesuwają suwak).
  useEffect(() => {
    const sync = () => setPressed(new Set(keys.current));
    const down = (e: KeyboardEvent) => {
      const t = e.target;
      if (!(e.code in KEYS) || (t instanceof HTMLInputElement && (t.type !== 'range' || e.code.startsWith('Arrow')))) return;
      e.preventDefault();
      if (!keys.current.has(e.code)) {
        keys.current.add(e.code);
        sync();
      }
    };
    const up = (e: KeyboardEvent) => {
      if (keys.current.delete(e.code)) sync();
    };
    const clear = () => {
      keys.current.clear();
      sync();
    };
    window.addEventListener('keydown', down);
    window.addEventListener('keyup', up);
    window.addEventListener('blur', clear);
    document.addEventListener('visibilitychange', clear);
    return () => {
      window.removeEventListener('keydown', down);
      window.removeEventListener('keyup', up);
      window.removeEventListener('blur', clear);
      document.removeEventListener('visibilitychange', clear);
    };
  }, []);

  // Zamknięcie karty, gdy robot stoi pod naszym sterowaniem, wymaga potwierdzenia.
  useEffect(() => {
    if (!state.running) return;
    const guard = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener('beforeunload', guard);
    return () => window.removeEventListener('beforeunload', guard);
  }, [state.running]);

  function finish() {
    const durationMs = startedAt ? Date.now() - startedAt : 0;
    if (search) onFinished({ snapshot: snapshotRef.current, durationMs });
    else onExit(durationMs > 0 ? `Sesja ręczna zakończona · ${formatDuration(durationMs)}` : undefined);
  }

  // STOP: zatrzymuje robota i kończy sesję od razu, bez potwierdzenia.
  async function stop() {
    if (stopping) return;
    keys.current.clear();
    setPressed(new Set());
    stick.current = { x: 0, y: 0 };
    link.current?.send(ZERO);
    if (!state.running && state.status !== 'connecting' && !starting) {
      finish();
      return;
    }
    setStopping(true);
    setError(null);
    try {
      await api.stopManual();
      finish();
    } catch (e) {
      setError((e as Error).message);
      setStopping(false);
    }
  }

  const stepFactor = (direction: -1 | 1) =>
    setFactor((f) => Math.min(FACTOR.max, Math.max(FACTOR.min, Math.round((f + direction * FACTOR.step) * 100) / 100)));

  const failed = state.status === 'error' || (error !== null && !state.running);
  useConsoleKeys({
    onStop: failed || state.status === 'stopped' ? undefined : stop,
    onView: (view) => {
      if (isMapView(view)) {
        if (search) setMapView(view);
      } else if (isCamView(view)) selectCam(view);
    },
    onSpeed: stepFactor,
    onLayer: search ? () => setLayer((l) => (l === 'photo' ? 'prob' : 'photo')) : undefined,
  });

  const { label, tone } = phase(state, starting);
  const vel = state.velocity ?? ZERO;
  const prob = search && layer === 'prob';
  const chip = searchChip(snapshot?.search);
  const found = snapshot?.search?.mode === 'FOUND';
  const pct = Math.round(factor * 100);
  const speedDisplay = state.limits ? `${(state.limits.vx * factor).toFixed(2)} m/s · ${pct}%` : `${pct}%`;

  function cams(view: CamView, isMain: boolean) {
    return VIEW_CAMERAS[view].map((source) =>
      isMain && prob ? (
        <ProbCam key={`p-${source}`} source={source} label={camLabel(source)} active={state.running} />
      ) : (
        <LiveCam key={source} source={source} label={camLabel(source)} active={state.running} blind={blind.includes(source)} />
      ),
    );
  }

  return (
    <div className="console">
      <ConsoleBar>
        <Chip tone={tone} pulse={state.status === 'running' || starting}>
          {label}
        </Chip>
        {search && state.status === 'running' ? <Chip tone={chip.tone}>{chip.label}</Chip> : null}
        <Tele
          items={[
            ['przód', `${fmt(vel.vx)} m/s`],
            ['bok', `${fmt(vel.vy)} m/s`],
            ['obrót', `${fmt(vel.rot)} rad/s`],
          ]}
        />
        <div className="cbar-end">
          <SpeedSlider
            id="manual-speed"
            label="Prędkość maks."
            value={factor}
            min={FACTOR.min}
            max={FACTOR.max}
            step={FACTOR.step}
            minLabel="10%"
            maxLabel="100%"
            display={speedDisplay}
            onChange={setFactor}
          />
          {failed || state.status === 'stopped' ? (
            <button type="button" className="cbtn" onClick={() => onExit()}>
              Wróć
            </button>
          ) : (
            <StopButton busy={stopping} onStop={stop} />
          )}
        </div>
      </ConsoleBar>

      {!linkUp ? <Banner tone="err">Brak połączenia z serwerem — robot stoi</Banner> : null}
      {failed ? <Banner tone="err">{state.error ?? error}</Banner> : null}
      {error && !failed ? <Banner tone="err">{error}</Banner> : null}
      {found ? <Banner tone="found">Znaleziono przedmiot — zaznaczony na mapie</Banner> : null}

      <SplitBody cols={search ? '1fr 1fr' : '1fr 380px'}>
        <Column>
          <Zone kind="cams" title="Kamery" hint="przód u góry, tył na dole" keys="1–4">
            <CamGrid
              big={
                <ViewTile view={bigCam} main tools={search ? <LayerSwitch value={layer} onChange={setLayer} /> : null}>
                  {cams(bigCam as CamView, true)}
                </ViewTile>
              }
              small={smallCams.map((view) => (
                <ViewTile key={view} view={view} onSelect={() => selectCam(view)}>
                  {cams(view as CamView, false)}
                </ViewTile>
              ))}
            />
          </Zone>
        </Column>
        <Column>
          {search ? (
            <Zone kind="maps" title="Mapy" hint="mapa, prawdopodobieństwo lub obie" keys="5 · 6 · 7" flex={1.5}>
              <ViewTile view={mapView} main tools={<MapSwitch value={mapView} onChange={setMapView} />}>
                <MapZoneView view={mapView} snapshot={snapshot} variant="live" markers={mapMarkers} />
              </ViewTile>
            </Zone>
          ) : null}
          {aside}
            <Panel title="Sterowanie">
              <div className="cctl">
                <Joystick disabled={!ready} onChange={(s) => (stick.current = s)} />
                <div className="cctl-side">
                  <div className="keys" aria-label="Sterowanie klawiaturą">
                    {KEY_HINTS.map((k) => (
                      <span key={k.code} className={`key ${pressed.has(k.code) ? 'key-on' : ''} ${ready ? '' : 'key-off'}`}>
                        <b>{k.key}</b>
                        <i>{k.hint}</i>
                      </span>
                    ))}
                  </div>
                  <div className="cvel">
                    <span>
                      <em>przód</em>
                      {fmt(vel.vx)} m/s
                    </span>
                    <span>
                      <em>bok</em>
                      {fmt(vel.vy)} m/s
                    </span>
                    <span>
                      <em>obrót</em>
                      {fmt(vel.rot)} rad/s
                    </span>
                  </div>
                </div>
              </div>
            </Panel>
        </Column>
      </SplitBody>
    </div>
  );
}

/** Joystick: góra/dół = przód/tył, lewo/prawo = obrót. Klawisze sumują się z joystickiem.
 *  factor (suwak) skaluje wszystkie osie liniowo; backend mnoży wynik przez swoje limity. */
function currentVelocity(stick: Stick, keys: Set<string>, factor: number): Velocity {
  const v: Velocity = { vx: stick.y, vy: 0, rot: -stick.x };
  keys.forEach((code) => {
    const [axis, sign] = KEYS[code] ?? [];
    if (axis) v[axis] += sign;
  });
  const clamp = (x: number) => Math.max(-1, Math.min(1, x)) * factor;
  return { vx: clamp(v.vx), vy: clamp(v.vy), rot: clamp(v.rot) };
}
