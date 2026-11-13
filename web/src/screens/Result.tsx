import { useEffect, useState } from 'react';

import { api } from '../api';
import type { Snapshot } from '../api/types';
import { MapCanvas } from '../components/MapCanvas';
import { Placeholder } from '../components/ui';
import { formatDuration, formatMeters, polylineLength } from '../lib/grid';

export type Outcome = 'found' | 'not-found' | 'stopped' | 'error';

type Props = {
  outcome: Outcome;
  snapshot: Snapshot | null;
  durationMs: number;
  error: string | null;
  onNew: () => void;
};

const TITLES: Record<Outcome, string> = {
  found: 'Eksploracja zakończona',
  'not-found': 'Eksploracja zakończona',
  stopped: 'Eksploracja przerwana',
  error: 'Eksploracja przerwana',
};

export function Result({ outcome, snapshot, durationMs, error, onNew }: Props) {
  const [tab, setTab] = useState<'photo' | 'map'>('map');
  const [photoUrl, setPhotoUrl] = useState<string | null>(null);

  useEffect(() => {
    if (outcome === 'found') api.foundPhotoUrl().then(setPhotoUrl).catch(() => setPhotoUrl(null));
  }, [outcome]);
  const found = outcome === 'found';
  const start = snapshot?.trajectory[0] ?? null;
  const target = snapshot?.search?.target ?? null;
  const fromStart = found && start && target ? Math.hypot(target[0] - start[0], target[1] - start[1]) : null;
  const travelled = snapshot ? polylineLength(snapshot.trajectory) : 0;

  return (
    <div className="screen result">
      <header className="bar">
        <h1 className="bar-title">{TITLES[outcome]}</h1>
      </header>
      <div className="result-main">
        <div className="result-view">
          {found ? (
            <div className="seg">
              <button type="button" className={tab === 'photo' ? 'on' : ''} onClick={() => setTab('photo')}>
                Zdjęcie
              </button>
              <button type="button" className={tab === 'map' ? 'on' : ''} onClick={() => setTab('map')}>
                Mapa
              </button>
            </div>
          ) : null}
          {found && tab === 'photo' ? (
            photoUrl ? (
              <div className="map photo">
                <img src={photoUrl} alt="Znaleziony przedmiot" />
              </div>
            ) : (
              <Placeholder label="zdjęcie obiektu" className="map" />
            )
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
              <span className="tick">–</span>Nie znaleziono przedmiotu
            </div>
          )}
          {outcome === 'error' && error ? <p className="errmsg">{error}</p> : null}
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
          <button type="button" className="btn btn-ghost" onClick={onNew}>
            {outcome === 'error' ? 'Wróć do startu' : 'Nowe poszukiwania'}
          </button>
        </aside>
      </div>
    </div>
  );
}
