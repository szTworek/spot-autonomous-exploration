import { useEffect, useState } from 'react';

import { api } from '../api';
import type { CameraSource, MissionCapture, Snapshot } from '../api/types';
import { CameraDialog, CameraFeed } from '../components/CameraFeed';
import { LiveImage } from '../components/LiveImage';
import { MapCanvas } from '../components/MapCanvas';
import { CAMERAS, Spinner } from '../components/ui';
import { formatDuration, formatMeters, polylineLength } from '../lib/grid';

export type Outcome = 'found' | 'not-found' | 'stopped' | 'error';

type Props = {
  outcome: Outcome;
  snapshot: Snapshot | null;
  durationMs: number;
  error: string | null;
  /** Misja liczyła P(obiekt) (VISION=on): zakładki z prawdopodobieństwem na mapie i zdjęciach. */
  vision: boolean;
  /** Ta sama misja jeszcze raz (ten sam model przedmiotu). */
  onRetry: () => Promise<void>;
  /** Nowa eksploracja: zdjęcia przedmiotu od nowa. */
  onNewExploration: () => void;
  onHome: () => void;
};

const TITLES: Record<Outcome, string> = {
  found: 'Eksploracja zakończona',
  'not-found': 'Eksploracja zakończona',
  stopped: 'Eksploracja przerwana',
  error: 'Eksploracja przerwana',
};

const label = (source: CameraSource) => CAMERAS.find((c) => c.source === source)!.label;

export function Result({ outcome, snapshot, durationMs, error, vision, onRetry, onNewExploration, onHome }: Props) {
  const [capture, setCapture] = useState<MissionCapture | null>(null);
  const [zoomed, setZoomed] = useState<CameraSource | null>(null);
  const [mapTab, setMapTab] = useState<'map' | 'prob'>('map');
  const [layer, setLayer] = useState<'photo' | 'prob'>('photo');
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);

  useEffect(() => {
    api.missionCapture().then(setCapture).catch(() => setCapture(null));
  }, []);

  async function retry() {
    setRetrying(true);
    setRetryError(null);
    try {
      await onRetry();
    } catch (e) {
      setRetryError((e as Error).message);
      setRetrying(false);
    }
  }

  const found = outcome === 'found';
  const start = snapshot?.trajectory[0] ?? null;
  const target = snapshot?.search?.target ?? null;
  const fromStart = found && start && target ? Math.hypot(target[0] - start[0], target[1] - start[1]) : null;
  const travelled = snapshot ? polylineLength(snapshot.trajectory) : 0;

  // Zdjęcie przedmiotu na górze (duże), pozostałe kamery pod nim.
  const objectCamera = found ? (capture?.objectCamera ?? null) : null;
  const others = CAMERAS.filter((c) => c.source !== objectCamera);
  const photo = (source: CameraSource) => (capture ? capture.images[source] : null);
  const probability = (source: CameraSource) => (capture ? capture.probabilityImages[source] : null);
  const image = (source: CameraSource) => (layer === 'prob' ? probability(source) : photo(source));
  const pl = layer === 'prob' ? ' · P(obiekt)' : '';

  return (
    <div className="screen result">
      <header className="bar">
        <h1 className="bar-title">{TITLES[outcome]}</h1>
      </header>
      <div className="result-main">
        <div className="result-view">
          {vision ? (
            <div className="seg">
              <button type="button" className={mapTab === 'map' ? 'on' : ''} onClick={() => setMapTab('map')}>
                Mapa
              </button>
              <button type="button" className={mapTab === 'prob' ? 'on' : ''} onClick={() => setMapTab('prob')}>
                Prawdopodobieństwo
              </button>
            </div>
          ) : null}
          {vision && mapTab === 'prob' ? (
            <LiveImage url={api.probabilityMapUrl()} label="P(obiekt)" intervalMs={0} className="map map-img" alt="Mapa P(obiekt)" />
          ) : snapshot ? (
            <div className="map">
              <MapCanvas snapshot={snapshot} variant="result" />
            </div>
          ) : null}
        </div>

        <aside className="result-side">
          {found ? (
            <div className="outcome outcome-found">
              <span className="tick">✓</span>Znaleziono przedmiot
            </div>
          ) : outcome === 'error' ? (
            <div className="outcome outcome-err">
              <span className="tick">!</span>Błąd
            </div>
          ) : (
            <div className="outcome outcome-none">
              <span className="tick">–</span>
              {vision ? 'Nie znaleziono przedmiotu' : 'Eksploracja bez wykrywania obiektu'}
            </div>
          )}
          {outcome === 'error' && error ? <p className="errmsg">{error}</p> : null}

          <section className="section capture">
            <span className="label">{found ? 'Zdjęcie przedmiotu i widok z kamer' : 'Kamery w chwili zakończenia'}</span>
            {vision ? (
              <div className="seg">
                <button type="button" className={layer === 'photo' ? 'on' : ''} onClick={() => setLayer('photo')}>
                  Zdjęcia
                </button>
                <button type="button" className={layer === 'prob' ? 'on' : ''} onClick={() => setLayer('prob')}>
                  P(obiekt)
                </button>
              </div>
            ) : null}
            {objectCamera ? (
              <div className="capture-main">
                <CameraFeed
                  key={`${objectCamera}-${layer}`}
                  source={objectCamera}
                  label={`${label(objectCamera)} · przedmiot${pl}`}
                  active
                  src={image(objectCamera)}
                  upright={capture?.upright}
                  highlight
                  main
                  onSelect={() => setZoomed(objectCamera)}
                />
              </div>
            ) : found ? (
              <div className="capture-main">
                <CameraFeed source="frontleft" label="zdjęcie przedmiotu" active src={null} main />
              </div>
            ) : null}
            <div className={`feeds ${objectCamera ? 'feeds-4' : 'feeds-5'}`}>
              {others.map((c) => (
                <CameraFeed
                  key={`${c.source}-${layer}`}
                  source={c.source}
                  label={c.label}
                  active
                  src={image(c.source)}
                  upright={capture?.upright}
                  onSelect={() => setZoomed(c.source)}
                />
              ))}
            </div>
          </section>

          {outcome !== 'error' ? (
            <div className={`stats ${fromStart === null ? 'stats-2' : ''}`}>
              {fromStart !== null ? (
                <div className="stat">
                  <span className="label">Od startu</span>
                  <b>{formatMeters(fromStart)}</b>
                </div>
              ) : null}
              <div className="stat">
                <span className="label">Czas</span>
                <b>{formatDuration(durationMs)}</b>
              </div>
              <div className="stat">
                <span className="label">Trasa</span>
                <b>{formatMeters(travelled)}</b>
              </div>
            </div>
          ) : null}
          <span className="spacer" />
          <div className="result-actions">
            {retryError ? <p className="error">{retryError}</p> : null}
            <button type="button" className="btn btn-primary" disabled={retrying} onClick={retry}>
              {retrying ? <Spinner /> : null}
              Spróbuj ponownie
            </button>
            <button type="button" className="btn btn-ghost" disabled={retrying} onClick={onNewExploration}>
              Rozpocznij nową eksplorację
            </button>
            <button type="button" className="btn btn-ghost" disabled={retrying} onClick={onHome}>
              Wróć na ekran główny
            </button>
          </div>
        </aside>
      </div>

      {zoomed ? (
        <CameraDialog
          source={zoomed}
          label={zoomed === objectCamera ? `${label(zoomed)} · przedmiot` : label(zoomed)}
          src={photo(zoomed)}
          probabilitySrc={vision ? probability(zoomed) : undefined}
          initialLayer={layer}
          upright={capture?.upright}
          onClose={() => setZoomed(null)}
        />
      ) : null}
    </div>
  );
}
