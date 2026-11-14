import { useEffect, useRef, useState } from 'react';

import { api } from '../api';
import type { CameraSource, ManualLink, ManualState, Velocity } from '../api/types';
import { CameraFeed } from '../components/CameraFeed';
import { Joystick, type Stick } from '../components/Joystick';
import { CAMERAS, ConfirmSheet, Spinner } from '../components/ui';

const SEND_MS = 100; // ~10 komend/s; backend zatrzymuje robota po 0,5 s ciszy
const SPEEDS = [
  { label: 'Wolno', factor: 0.35 },
  { label: 'Średnio', factor: 0.65 },
  { label: 'Szybko', factor: 1 },
];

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

const IDLE: ManualState = { status: 'idle', running: false, error: null, velocity: null, limits: null };

function phase(state: ManualState, starting: boolean): { label: string; tone: string } {
  if (state.status === 'error') return { label: 'Błąd', tone: 'err' };
  if (state.status === 'running') return { label: 'Sterowanie ręczne', tone: 'explore' };
  if (state.status === 'stopped') return { label: 'Zatrzymany', tone: 'wait' };
  return { label: starting || state.status === 'connecting' ? 'Robot wstaje' : 'Tryb manualny', tone: 'wait' };
}

const fmt = (v: number) => (Math.abs(v) < 0.005 ? '0.00' : v.toFixed(2));

export function Manual({ onExit }: { onExit: () => void }) {
  const [state, setState] = useState<ManualState>(IDLE);
  const [linkUp, setLinkUp] = useState(true);
  const [starting, setStarting] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [main, setMain] = useState<CameraSource>('frontleft');
  const [speed, setSpeed] = useState(0);
  const [pressed, setPressed] = useState<Set<string>>(new Set());
  const [confirm, setConfirm] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [blind, setBlind] = useState<string[]>([]);

  const link = useRef<ManualLink | null>(null);
  const stick = useRef<Stick>({ x: 0, y: 0 });
  const keys = useRef<Set<string>>(new Set());
  const speedRef = useRef(SPEEDS[0].factor);
  const sentZero = useRef(true);

  speedRef.current = SPEEDS[speed].factor;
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
      .startManual()
      .catch((e: Error) => setError(e.message))
      .finally(() => setStarting(false));
    // Niesprawne kamery z backendu (BLIND_CAMERAS) — te same, co w misji.
    const off = api.subscribe((event) => {
      if (event.type === 'status') setBlind(event.status.blindCameras);
    });
    return () => {
      off();
      link.current?.close();
      link.current = null;
    };
  }, []);

  // Pętla komend: joystick + klawisze -> prędkość, ~10 razy/s. Puszczone sterowanie = jedno zero.
  useEffect(() => {
    const timer = setInterval(() => {
      const v = currentVelocity(stick.current, keys.current, speedRef.current);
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

  // WASD / strzałki (pomijane, gdy fokus jest w polu tekstowym).
  useEffect(() => {
    const sync = () => setPressed(new Set(keys.current));
    const down = (e: KeyboardEvent) => {
      if (!(e.code in KEYS) || e.target instanceof HTMLInputElement) return;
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

  async function exit() {
    setConfirm(false);
    keys.current.clear();
    stick.current = { x: 0, y: 0 };
    if (!state.running) {
      onExit();
      return;
    }
    setStopping(true);
    setError(null);
    try {
      await api.stopManual();
      onExit();
    } catch (e) {
      setError((e as Error).message);
      setStopping(false);
    }
  }

  const { label, tone } = phase(state, starting);
  const vel = state.velocity ?? ZERO;
  const mainCam = CAMERAS.find((c) => c.source === main)!;
  const failed = state.status === 'error' || (error !== null && !state.running);

  return (
    <div className="screen manual">
      <header className="bar mission-bar">
        <span className={`status status-${tone}`}>
          <span className="pulse" />
          {label}
        </span>
        <span className="spacer" />
        <div className="tele" aria-label="Prędkość robota">
          <span>
            <i>przód</i>
            {fmt(vel.vx)} m/s
          </span>
          <span>
            <i>bok</i>
            {fmt(vel.vy)} m/s
          </span>
          <span>
            <i>obrót</i>
            {fmt(vel.rot)} rad/s
          </span>
        </div>
      </header>

      {!linkUp ? <div className="banner banner-err">Brak połączenia z serwerem — robot stoi</div> : null}
      {failed ? <div className="banner banner-err">{state.error ?? error}</div> : null}

      <div className="manual-main">
        <div className="manual-view">
          <CameraFeed
            key={`main-${main}`}
            source={main}
            label={mainCam.label}
            active={state.running}
            blind={blind.includes(main)}
            main
          />
        </div>

        <aside className="manual-side">
          <section className="section">
            <span className="label">Kamery · kliknij, by powiększyć</span>
            <div className="feeds">
              {CAMERAS.filter((c) => c.source !== main).map((c) => (
                <CameraFeed
                  key={c.source}
                  source={c.source}
                  label={c.label}
                  active={state.running}
                  blind={blind.includes(c.source)}
                  onSelect={() => setMain(c.source)}
                />
              ))}
            </div>
          </section>

          <section className="section">
            <span className="label">Prędkość</span>
            <div className="seg">
              {SPEEDS.map((s, i) => (
                <button key={s.label} type="button" className={speed === i ? 'on' : ''} onClick={() => setSpeed(i)}>
                  {s.label}
                </button>
              ))}
            </div>
          </section>

          <div className="pad">
            <div className="joy-wrap">
              <Joystick disabled={!ready} onChange={(s) => (stick.current = s)} />
            </div>
            <div className="keys" aria-label="Sterowanie klawiaturą">
              {KEY_HINTS.map((k) => (
                <span key={k.code} className={`key ${pressed.has(k.code) ? 'key-on' : ''} ${ready ? '' : 'key-off'}`}>
                  <b>{k.key}</b>
                  <i>{k.hint}</i>
                </span>
              ))}
            </div>
          </div>

          <span className="spacer" />
          {error && state.running ? <p className="error">{error}</p> : null}
          {failed || state.status === 'stopped' ? (
            <button type="button" className="btn btn-ghost" onClick={onExit}>
              Wróć
            </button>
          ) : (
            <button type="button" className="btn btn-stop" disabled={stopping} onClick={() => setConfirm(true)}>
              {stopping ? <Spinner /> : null}
              ZAKOŃCZ
            </button>
          )}
        </aside>
      </div>

      {confirm ? (
        <ConfirmSheet
          title="Zakończyć tryb manualny?"
          confirmLabel="Zatrzymaj i zakończ"
          onConfirm={exit}
          onCancel={() => setConfirm(false)}
        />
      ) : null}
    </div>
  );
}

/** Joystick: góra/dół = przód/tył, lewo/prawo = obrót. Klawisze sumują się z joystickiem. */
function currentVelocity(stick: Stick, keys: Set<string>, factor: number): Velocity {
  const v: Velocity = { vx: stick.y, vy: 0, rot: -stick.x };
  keys.forEach((code) => {
    const [axis, sign] = KEYS[code] ?? [];
    if (axis) v[axis] += sign;
  });
  const clamp = (x: number) => Math.max(-1, Math.min(1, x)) * factor;
  return { vx: clamp(v.vx), vy: clamp(v.vy), rot: clamp(v.rot) };
}
