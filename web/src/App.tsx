import { useEffect, useRef, useState } from 'react';

import { api, IS_MOCK } from './api';
import type { ReferenceImage, Snapshot, StatusInfo } from './api/types';
import { Connect } from './screens/Connect';
import { Manual } from './screens/Manual';
import { MaskEditor } from './screens/MaskEditor';
import { Mission } from './screens/Mission';
import { Photos } from './screens/Photos';
import { Result, type Outcome } from './screens/Result';
import { Start } from './screens/Start';

type Screen = 'connect' | 'start' | 'photos' | 'editor' | 'mission' | 'result' | 'manual';

/** Po co są zdjęcia przedmiotu: misja autonomiczna albo tryb manualny z szukaniem. */
type PhotosFor = 'mission' | 'manual';

const IDLE: StatusInfo = {
  status: 'idle',
  running: false,
  iteration: 0,
  error: null,
  message: null,
  search: null,
  blindCameras: [],
  visionAvailable: false,
};

export default function App() {
  const [screen, setScreen] = useState<Screen>('connect');
  const [hostname, setHostname] = useState('');
  const [editing, setEditing] = useState<ReferenceImage | null>(null);
  const [linkUp, setLinkUp] = useState(false);
  const [status, setStatus] = useState<StatusInfo>(IDLE);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [startedAt, setStartedAt] = useState<number | null>(null);
  // Wykrywanie obiektu (P(obiekt)) w misji: wybór na ekranie zdjęć, domyślnie włączone, gdy backend je ma.
  // Prawdopodobieństwo widać, gdy backend ma wykrywanie obiektu (VISION=on) — zapamiętane przy starcie misji.
  const [missionVision, setMissionVision] = useState(false);
  const [photosFor, setPhotosFor] = useState<PhotosFor>('mission');
  const [manualSearch, setManualSearch] = useState(false);
  const [result, setResult] = useState<{ outcome: Outcome; durationMs: number; error: string | null } | null>(null);

  // Strumień jest jeden na całą aplikację; klatki trafiają do misji dopiero po jej starcie.
  const armed = useRef(false);
  const startedRef = useRef<number | null>(null);
  const snapshotRef = useRef<Snapshot | null>(null);

  useEffect(
    () =>
      api.subscribe((event) => {
        if (event.type === 'link') {
          setLinkUp(event.connected);
          return;
        }
        if (event.type === 'snapshot') {
          if (!armed.current) return;
          snapshotRef.current = event.snapshot;
          setSnapshot(event.snapshot);
          return;
        }
        const next = event.status;
        setStatus(next);
        if (!armed.current) return;
        if (next.status === 'running' && startedRef.current === null) {
          startedRef.current = Date.now();
          setStartedAt(startedRef.current);
        }
        if (next.status === 'finished' || next.status === 'stopped' || next.status === 'error') {
          armed.current = false;
          const last = snapshotRef.current;
          const found = last?.search?.mode === 'FOUND' || next.search?.mode === 'FOUND';
          const outcome: Outcome =
            next.status === 'error' ? 'error' : next.status === 'stopped' ? 'stopped' : found ? 'found' : 'not-found';
          setResult({
            outcome,
            durationMs: startedRef.current ? Date.now() - startedRef.current : 0,
            error: next.error,
          });
          setScreen('result');
        }
      }),
    [],
  );

  function missionStarted() {
    setMissionVision(status.visionAvailable);
    snapshotRef.current = null;
    startedRef.current = null;
    setSnapshot(null);
    setStartedAt(null);
    setResult(null);
    armed.current = true;
    setScreen('mission');
  }

  let content;
  switch (screen) {
    case 'connect':
      content = (
        <Connect
          onConnected={(host) => {
            setHostname(host);
            setScreen('start');
          }}
        />
      );
      break;
    case 'start':
      content = (
        <Start
          hostname={hostname}
          linkUp={linkUp}
          visionAvailable={status.visionAvailable}
          onNext={() => {
            setPhotosFor('mission');
            setScreen('photos');
          }}
          onManual={(search) => {
            setManualSearch(search);
            if (search) {
              setPhotosFor('manual');
              setScreen('photos');
            } else {
              setScreen('manual');
            }
          }}
        />
      );
      break;
    case 'manual':
      content = <Manual search={manualSearch} onExit={() => setScreen('start')} />;
      break;
    case 'photos':
      content = (
        <Photos
          onBack={() => setScreen('start')}
          onEdit={(ref) => {
            setEditing(ref);
            setScreen('editor');
          }}
          startLabel={photosFor === 'manual' ? 'Steruj i szukaj przedmiotu' : 'Szukaj obiektu'}
          onReady={async () => {
            if (photosFor === 'manual') {
              setScreen('manual'); // ekran sterowania sam uruchamia sesję z szukaniem
              return;
            }
            await api.startMission();
            missionStarted();
          }}
        />
      );
      break;
    case 'editor':
      content = editing ? <MaskEditor reference={editing} onClose={() => setScreen('photos')} /> : null;
      break;
    case 'mission':
      content = <Mission status={status} snapshot={snapshot} startedAt={startedAt} linkUp={linkUp} vision={missionVision} />;
      break;
    case 'result':
      content = result ? (
        <Result
          outcome={result.outcome}
          snapshot={snapshot}
          durationMs={result.durationMs}
          error={result.error}
          vision={missionVision}
          onRetry={async () => {
            await api.startMission();
            missionStarted();
          }}
          onNewExploration={() => {
            setPhotosFor('mission');
            setScreen('photos');
          }}
          onHome={() => setScreen('start')}
        />
      ) : null;
      break;
  }

  return (
    <div className={`app ${IS_MOCK ? 'is-mock' : ''}`}>
      {content}
      {IS_MOCK ? <span className="chip-mock">MOCK</span> : null}
    </div>
  );
}
