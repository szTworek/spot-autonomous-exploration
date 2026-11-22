/** Konsola operatora (misja, tryb manualny, podsumowanie): pasek z prędkością i STOP, duży widok po lewej,
 *  pozostałe widoki po prawej ułożone jak kamery na robocie. Kliknięcie kafelka / klawisz 1–6 zamienia go
 *  z dużym widokiem w miejscu — pozostałe kafelki się nie przesuwają. */
import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';

import { api } from '../api';
import type { CameraSource, Snapshot } from '../api/types';
import { FREE } from '../lib/grid';
import { CameraFeed } from './CameraFeed';
import { LiveImage, useLiveFrame, usePolledImage } from './LiveImage';
import { MapCanvas, type MapMarker } from './MapCanvas';
import { Spinner } from './ui';

export type ViewKey = 'front' | 'left' | 'right' | 'back' | 'map' | 'prob' | 'both';
export type MapViewKey = 'map' | 'prob' | 'both';
export type CamView = Exclude<ViewKey, MapViewKey>;

export const VIEW_META: Record<ViewKey, { name: string; key: string }> = {
  front: { name: 'Przód', key: '1' },
  left: { name: 'Lewa', key: '2' },
  right: { name: 'Prawa', key: '3' },
  back: { name: 'Tył', key: '4' },
  map: { name: 'Mapa', key: '5' },
  prob: { name: 'Prawdopodobieństwo', key: '6' },
  both: { name: 'Mapa + prawdopodobieństwo', key: '7' },
};

export const isMapView = (view: ViewKey): view is MapViewKey => view === 'map' || view === 'prob' || view === 'both';

/** Kamery widoku. Przednie są skrzyżowane (lewa patrzy w prawo), więc po lewej stronie kafelka „Przód”
 *  stoi frontright — do potwierdzenia na robocie. */
export const VIEW_CAMERAS: Record<CamView, CameraSource[]> = {
  front: ['frontright', 'frontleft'],
  left: ['left'],
  right: ['right'],
  back: ['back'],
};

export const isCamView = (view: ViewKey): view is CamView => !isMapView(view);

/** Widok kamery, w której stronę leży punkt (x, y) względem robota — np. kamera, która widzi podejrzany obiekt. */
export function viewToward(robot: { x: number; y: number; yaw: number } | null, point: [number, number] | null): CamView | null {
  if (!robot || !point) return null;
  let rel = Math.atan2(point[1] - robot.y, point[0] - robot.x) - robot.yaw;
  rel = Math.atan2(Math.sin(rel), Math.cos(rel));
  const deg = (rel * 180) / Math.PI;
  if (Math.abs(deg) <= 45) return 'front';
  if (deg > 45 && deg < 135) return 'left';
  if (deg < -45 && deg > -135) return 'right';
  return 'back';
}

/** Zbadany obszar mapy [m²]: wolne komórki razy pole komórki. */
export function exploredArea(snapshot: Snapshot | null): number {
  if (!snapshot) return 0;
  let free = 0;
  for (let i = 0; i < snapshot.cells.length; i += 1) if (snapshot.cells[i] === FREE) free += 1;
  return free * snapshot.resolution * snapshot.resolution;
}

// ---------- pamięć ustawień (tylko wygoda: bez localStorage działa wartość domyślna) ----------

export function loadNumber(key: string, fallback: number, min: number, max: number): number {
  try {
    const raw = window.localStorage.getItem(key);
    const value = raw === null ? NaN : Number(raw);
    return Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : fallback;
  } catch {
    return fallback;
  }
}

export function useStoredNumber(key: string, fallback: number, min: number, max: number) {
  const [value, setValue] = useState(() => loadNumber(key, fallback, min, max));
  useEffect(() => {
    try {
      window.localStorage.setItem(key, String(value));
    } catch {
      // brak dostępu do localStorage — wartość zostaje tylko na tę sesję
    }
  }, [key, value]);
  return [value, setValue] as const;
}

export const MISSION_SPEED_KEY = 'spot.missionSpeed';
export const MANUAL_SPEED_KEY = 'spot.manualSpeed';

// ---------- zegar ----------

export function useNow(periodMs = 250): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), periodMs);
    return () => clearInterval(timer);
  }, [periodMs]);
  return now;
}

// ---------- zamiana widoków ----------

/** Duży widok + kafelki. select(v): v idzie na duży ekran, poprzedni duży widok trafia na miejsce v. */
export function useViewSlots(initialMain: ViewKey, initialSlots: ViewKey[]) {
  const [state, setState] = useState({ main: initialMain, slots: initialSlots });
  const select = (view: ViewKey) =>
    setState((s) => {
      if (s.main === view) return s;
      const i = s.slots.indexOf(view);
      if (i < 0) return s;
      const slots = [...s.slots];
      slots[i] = s.main;
      return { main: view, slots };
    });
  return { main: state.main, slots: state.slots, select };
}

/** Skróty konsoli: Spacja = STOP, 1–7 = widok, [ ] = prędkość, P = nakładka prawdopodobieństwa.
 *  Pomijane, gdy fokus jest w polu tekstowym. */
export function useConsoleKeys(handlers: {
  onStop?: () => void;
  onView?: (view: ViewKey) => void;
  onSpeed?: (direction: -1 | 1) => void;
  onLayer?: () => void;
}) {
  const ref = useRef(handlers);
  ref.current = handlers;
  useEffect(() => {
    // Po e.key, nie e.code: działa też klawiatura numeryczna (1–7).
    const byKey = Object.fromEntries(Object.entries(VIEW_META).map(([view, meta]) => [meta.key, view as ViewKey]));
    const down = (e: KeyboardEvent) => {
      const t = e.target;
      if (t instanceof HTMLTextAreaElement || (t instanceof HTMLInputElement && t.type !== 'range')) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const h = ref.current;
      const bracket = e.code === 'BracketLeft' || e.key === '[' ? -1 : e.code === 'BracketRight' || e.key === ']' ? 1 : 0;
      if ((e.code === 'Space' || e.key === ' ') && h.onStop) {
        e.preventDefault();
        if (!e.repeat) h.onStop();
      } else if (byKey[e.key] && h.onView) {
        h.onView(byKey[e.key]);
      } else if (bracket !== 0 && h.onSpeed) {
        e.preventDefault();
        h.onSpeed(bracket);
      } else if ((e.code === 'KeyP' || e.key.toLowerCase() === 'p') && h.onLayer) {
        h.onLayer();
      }
    };
    window.addEventListener('keydown', down);
    return () => window.removeEventListener('keydown', down);
  }, []);
}

/** Na ekranie podsumowania Spacja nie może „kliknąć” przycisku z fokusem (np. Spróbuj ponownie) —
 *  operator naciska ją odruchowo jako STOP. */
export function useBlockSpaceOnButtons() {
  useEffect(() => {
    const block = (e: KeyboardEvent) => {
      if (e.code === 'Space' && e.target instanceof HTMLButtonElement) e.preventDefault();
    };
    window.addEventListener('keydown', block, true);
    window.addEventListener('keyup', block, true);
    return () => {
      window.removeEventListener('keydown', block, true);
      window.removeEventListener('keyup', block, true);
    };
  }, []);
}

// ---------- pasek ----------

export function ConsoleBar({ children }: { children: ReactNode }) {
  return <header className="cbar">{children}</header>;
}

export type Tone = 'explore' | 'verify' | 'manual' | 'found' | 'muted' | 'err' | 'wait';

export function Chip({ tone, pulse = false, children }: { tone: Tone; pulse?: boolean; children: ReactNode }) {
  return (
    <span className={`cchip cchip-${tone}`}>
      {pulse ? <i className="cpulse" /> : null}
      {children}
    </span>
  );
}

export function Tele({ items }: { items: [string, string][] }) {
  return (
    <div className="ctele">
      {items.map(([label, value]) => (
        <span key={label}>
          <em>{label}</em>
          {value}
        </span>
      ))}
    </div>
  );
}

export function SpeedSlider({
  id,
  label,
  value,
  min,
  max,
  step,
  minLabel,
  maxLabel,
  display,
  hint,
  onChange,
}: {
  id: string;
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  minLabel: string;
  maxLabel: string;
  display: string;
  hint?: string | null;
  onChange: (value: number) => void;
}) {
  const pct = ((value - min) / (max - min)) * 100;
  return (
    <>
      {hint ? <span className="cspeed-hint">{hint}</span> : null}
      <label className="cspeed" htmlFor={id}>
        <span className="cspeed-lbl">{label}</span>
        <span className="cspeed-rng">{minLabel}</span>
        <input
          id={id}
          type="range"
          min={min}
          max={max}
          step={step}
          value={value}
          style={{ '--pct': `${pct}%` } as CSSProperties}
          onChange={(e) => onChange(Number(e.target.value))}
          // Po przeciągnięciu fokus wraca do strony: Spacja = STOP i WASD działają od razu.
          onPointerUp={(e) => e.currentTarget.blur()}
          aria-valuetext={display}
        />
        <span className="cspeed-rng">{maxLabel}</span>
        <span className="cspeed-val">{display}</span>
      </label>
    </>
  );
}

export function StopButton({ busy, onStop }: { busy: boolean; onStop: () => void }) {
  return (
    <button type="button" className="cstop" disabled={busy} onClick={onStop}>
      {busy ? <Spinner /> : null}
      {busy ? 'ZATRZYMYWANIE' : 'STOP'}
      {busy ? null : <small>Spacja</small>}
    </button>
  );
}

export function RobotState({ children }: { children: ReactNode }) {
  return <span className="crobot">{children}</span>;
}

export function Banner({ tone, children }: { tone: 'err' | 'warn' | 'found'; children: ReactNode }) {
  return <div className={`cbanner cbanner-${tone}`}>{children}</div>;
}

// ---------- układ ----------

/** Ekran podzielony na kolumny (domyślnie dwie połowy); w każdej kolumnie strefy i panele jeden pod drugim. */
export function SplitBody({ cols = '1fr 1fr', children }: { cols?: string; children: ReactNode }) {
  return (
    <div className="cbody" style={{ gridTemplateColumns: cols }}>
      {children}
    </div>
  );
}

export function Column({ children }: { children: ReactNode }) {
  return <div className="ccol">{children}</div>;
}

/** Strefa jednego rodzaju widoków — tylko mapy albo tylko kamery. Zamiana widoków działa wewnątrz strefy. */
export function Zone({
  kind,
  title,
  hint,
  keys,
  flex = 1,
  children,
}: {
  kind: 'maps' | 'cams';
  title: string;
  hint?: ReactNode;
  keys?: string;
  flex?: number;
  children: ReactNode;
}) {
  return (
    <section className={`czone czone-${kind}`} style={{ flex }} aria-label={title}>
      <header className="czone-h">
        <b>{title}</b>
        {hint ? <span>{hint}</span> : null}
        {keys ? <kbd>{keys}</kbd> : null}
      </header>
      <div className="czone-body">{children}</div>
    </section>
  );
}

/** Układ strefy kamer: jeden duży widok na całą szerokość, pod nim rząd mniejszych (np. Lewa · Tył · Prawa). */
export function CamGrid({ big, small }: { big: ReactNode; small: ReactNode[] }) {
  return (
    <div className="ccams" style={{ '--n': small.length } as CSSProperties}>
      {big}
      {small}
    </div>
  );
}

/** Przełącznik warstwy na dużej kamerze: obraz albo mapa cieplna prawdopodobieństwa. */
export function LayerSwitch({
  value,
  onChange,
  photoLabel = 'Obraz',
}: {
  value: 'photo' | 'prob';
  onChange: (value: 'photo' | 'prob') => void;
  photoLabel?: string;
}) {
  return (
    <Segmented
      value={value}
      options={[
        { value: 'photo', label: photoLabel },
        { value: 'prob', label: 'Prawdopodobieństwo' },
      ]}
      onChange={onChange}
    />
  );
}

/** Przełącznik strefy map: mapa, mapa prawdopodobieństwa albo obie obok siebie. */
export function MapSwitch({ value, onChange }: { value: MapViewKey; onChange: (value: MapViewKey) => void }) {
  return (
    <Segmented
      value={value}
      options={[
        { value: 'map', label: 'Mapa' },
        { value: 'prob', label: 'Prawdopodobieństwo' },
        { value: 'both', label: 'Mapa + P' },
      ]}
      onChange={onChange}
    />
  );
}

/** Kafelek widoku. main = duży widok (z narzędziami), inaczej kafelek klikany (onSelect). */
export function ViewTile({
  view,
  area,
  main = false,
  caption,
  tone,
  tools,
  overlay,
  onSelect,
  children,
}: {
  view: ViewKey;
  area?: string;
  main?: boolean;
  caption?: string;
  tone?: 'verify' | 'found';
  tools?: ReactNode;
  overlay?: ReactNode;
  onSelect?: () => void;
  children: ReactNode;
}) {
  const meta = VIEW_META[view];
  const className = `cv ${main ? 'cv-main' : 'cv-tile'} ${tone ? `cv-${tone}` : ''}`;
  const style = area ? { gridArea: area } : undefined;
  const inner = (
    <>
      <div className="cv-body">{children}</div>
      <span className="cv-cap">
        <b>{caption ?? meta.name}</b>
        <kbd>{meta.key}</kbd>
      </span>
      {tools ? <div className="cv-tools">{tools}</div> : null}
      {overlay}
    </>
  );
  if (onSelect && !main) {
    return (
      <button type="button" className={className} style={style} onClick={onSelect} aria-label={`${caption ?? meta.name}: pokaż na dużym ekranie`}>
        {inner}
      </button>
    );
  }
  return (
    <section className={className} style={style} aria-label={caption ?? meta.name}>
      {inner}
    </section>
  );
}

export function Segmented<T extends string>({
  value,
  options,
  onChange,
}: {
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <span className="cseg" role="group">
      {options.map((o) => (
        <button key={o.value} type="button" className={value === o.value ? 'on' : ''} aria-pressed={value === o.value} onClick={() => onChange(o.value)}>
          {o.label}
        </button>
      ))}
    </span>
  );
}

// ---------- zawartość widoków ----------

const STALE_MS = 1000;
const LOST_MS = 3000;

/** Kamera na żywo z wiekiem klatki (po 1 s pomarańczowy, po 3 s „brak obrazu”). */
export function LiveCam({ source, label, active, blind }: { source: CameraSource; label: string; active: boolean; blind: boolean }) {
  const frame = useLiveFrame(active && !blind ? source : null);
  const last = useRef(0);
  const [, force] = useState(0);
  useEffect(() => {
    if (frame) last.current = Date.now();
  }, [frame]);
  useEffect(() => {
    const timer = setInterval(() => force((n) => n + 1), 250);
    return () => clearInterval(timer);
  }, []);
  const age = frame ? Date.now() - last.current : null;
  return (
    <div className="cv-cam">
      <CameraFeed source={source} label={label} active={active} blind={blind} src={frame} main />
      {age !== null ? (
        <span className={`cv-age ${age > LOST_MS ? 'lost' : age > STALE_MS ? 'stale' : ''}`}>
          {age > LOST_MS ? 'brak obrazu' : `${(age / 1000).toFixed(1)} s`}
        </span>
      ) : null}
    </div>
  );
}

/** Ostatnie zdjęcie kamery z mapą cieplną prawdopodobieństwa, odświeżane co sekundę. */
export function ProbCam({ source, label, active }: { source: CameraSource; label: string; active: boolean }) {
  const src = usePolledImage(active ? api.cameraProbabilityUrl(source) : null, 1000);
  return (
    <div className="cv-cam">
      <CameraFeed source={source} label={src ? `${label} · prawdopodobieństwo` : `${label} · prawdopodobieństwo — czekam na dane`} active src={src} main />
    </div>
  );
}

/** Zdjęcie z zrzutu (podsumowanie): src null = placeholder; stamp = chwila misji. */
export function StillCam({
  source,
  label,
  src,
  stamp,
}: {
  source: CameraSource;
  label: string;
  src: string | null;
  stamp?: string;
}) {
  return (
    <div className="cv-cam">
      <CameraFeed source={source} label={label} active src={src} main />
      {src && stamp ? <span className="cv-age still">{stamp}</span> : null}
    </div>
  );
}

export function MapView({
  snapshot,
  variant,
  legend,
  markers,
}: {
  snapshot: Snapshot | null;
  variant: 'live' | 'result';
  legend?: boolean;
  markers?: MapMarker[];
}) {
  return (
    <>
      <div className="cv-map">
        <MapCanvas snapshot={snapshot} variant={variant} markers={markers} />
      </div>
      {legend ? (
        <span className="cv-legend">
          <span>
            <i style={{ background: '#f8f9f7' }} />
            wolne
          </span>
          <span>
            <i style={{ background: '#2b3036' }} />
            przeszkoda
          </span>
          <span>
            <i style={{ background: '#c3c9ce' }} />
            nieznane
          </span>
          <span>
            <i style={{ background: '#1f5fd1' }} />
            trasa
          </span>
        </span>
      ) : null}
    </>
  );
}

export function ProbMapView({ intervalMs = 1500 }: { intervalMs?: number }) {
  return <LiveImage url={api.probabilityMapUrl()} label="Prawdopodobieństwo — czekam na dane z kamer" intervalMs={intervalMs} className="cv-fill" alt="Mapa prawdopodobieństwa" />;
}

/** Zawartość strefy map wg przełącznika. both = mapa i mapa prawdopodobieństwa obok siebie
 *  (w szerokim kafelku w poziomie, w wysokim jedna pod drugą). */
export function MapZoneView({
  view,
  snapshot,
  variant,
  intervalMs,
  markers,
}: {
  view: MapViewKey;
  snapshot: Snapshot | null;
  variant: 'live' | 'result';
  intervalMs?: number;
  /** Dodatkowe punkty na mapie SLAM (mapa prawdopodobieństwa to PNG z backendu — zaznacza je sam). */
  markers?: MapMarker[];
}) {
  if (view === 'map') return <MapView snapshot={snapshot} variant={variant} legend markers={markers} />;
  if (view === 'prob') return <ProbMapView intervalMs={intervalMs} />;
  return (
    <div className="cv-both">
      <div className="cv-both-in">
        <div className="cv-half">
          <MapView snapshot={snapshot} variant={variant} legend markers={markers} />
        </div>
        <div className="cv-half">
          <ProbMapView intervalMs={intervalMs} />
        </div>
      </div>
    </div>
  );
}

export function Panel({ title, flex = 1, children }: { title: string; flex?: number; children: ReactNode }) {
  return (
    <section className="cpanel" style={{ flex }} aria-label={title}>
      <span className="cpanel-ttl">{title}</span>
      {children}
    </section>
  );
}
