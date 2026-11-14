import { useEffect, useState } from 'react';

import { api } from '../api';
import type { CameraSource, Snapshot, StatusInfo } from '../api/types';
import { CameraDialog } from '../components/CameraFeed';
import { MapCanvas } from '../components/MapCanvas';
import { CAMERAS, CameraTiles, Placeholder } from '../components/ui';
import { formatDuration, formatMeters, polylineLength } from '../lib/grid';

type Props = {
  status: StatusInfo;
  snapshot: Snapshot | null;
  startedAt: number | null;
  linkUp: boolean;
};

function phase(status: StatusInfo, snapshot: Snapshot | null): { label: string; tone: string } {
  if (status.status === 'connecting' || (status.status === 'running' && !snapshot)) {
    return { label: 'Uruchamianie', tone: 'wait' };
  }
  const mode = snapshot?.search?.mode ?? status.search?.mode;
  if (mode === 'VERIFY') return { label: 'Weryfikacja', tone: 'verify' };
  return { label: 'Eksploracja', tone: 'explore' };
}

export function Mission({ status, snapshot, startedAt, linkUp }: Props) {
  const [tab, setTab] = useState<'map' | 'prob'>('map');
  const [zoomed, setZoomed] = useState<CameraSource | null>(null);
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  // Zamknięcie karty w trakcie misji wymaga potwierdzenia.
  useEffect(() => {
    const guard = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener('beforeunload', guard);
    return () => window.removeEventListener('beforeunload', guard);
  }, []);

  // STOP działa od razu, bez potwierdzenia — to przycisk bezpieczeństwa.
  async function stop() {
    setStopping(true);
    setError(null);
    try {
      await api.stopMission();
    } catch (e) {
      setError((e as Error).message);
      setStopping(false);
    }
  }

  const { label, tone } = phase(status, snapshot);
  const elapsed = startedAt ? now - startedAt : 0;
  const travelled = snapshot ? polylineLength(snapshot.trajectory) : 0;

  return (
    <div className="screen mission">
      <header className="bar mission-bar">
        <span className={`status status-${tone}`}>
          <span className="pulse" />
          {label}
        </span>
        <span className="spacer" />
        <div className="tele">
          <span>
            <i>czas</i>
            {formatDuration(elapsed)}
          </span>
          <span>
            <i>trasa</i>
            {formatMeters(travelled)}
          </span>
        </div>
      </header>

      {!linkUp ? <div className="banner banner-err">Brak połączenia z serwerem</div> : null}
      {status.blindCameras.length ? (
        <div className="banner banner-warn">Tryb awaryjny: niesprawne kamery {status.blindCameras.join(', ')}</div>
      ) : null}

      <div className="mission-main">
        <div className="mission-map">
          <div className="seg">
            <button type="button" className={tab === 'map' ? 'on' : ''} onClick={() => setTab('map')}>
              Mapa
            </button>
            <button type="button" className={tab === 'prob' ? 'on' : ''} onClick={() => setTab('prob')}>
              Prawdopodobieństwo
            </button>
          </div>
          {tab === 'map' ? (
            <div className="map">
              <MapCanvas snapshot={snapshot} variant="live" />
            </div>
          ) : (
            <Placeholder label="P(obiekt)" className="map" />
          )}
        </div>

        <aside className="mission-side">
          <section className="section">
            <span className="label">Kamery</span>
            <CameraTiles active={status.running} blind={status.blindCameras} onSelect={setZoomed} />
          </section>
          <section className="section desktop-only">
            <span className="label">Prawdopodobieństwo</span>
            <Placeholder label="P(obiekt)" className="prob" />
          </section>
          <span className="spacer" />
          {error ? <p className="error">{error}</p> : null}
          <button type="button" className="btn btn-stop" disabled={stopping} onClick={stop}>
            {stopping ? 'ZATRZYMYWANIE' : 'STOP'}
          </button>
        </aside>
      </div>

      {zoomed ? (
        <CameraDialog
          source={zoomed}
          label={CAMERAS.find((c) => c.source === zoomed)!.label}
          active={status.running}
          blind={status.blindCameras.includes(zoomed)}
          onClose={() => setZoomed(null)}
        />
      ) : null}
    </div>
  );
}
