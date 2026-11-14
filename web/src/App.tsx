import { useEffect, useRef, useState } from 'react';

import { api, IS_MOCK } from './api';
import { MISSION_SPEED, type ReferenceImage, type Snapshot, type StatusInfo } from './api/types';
import { MISSION_SPEED_KEY, loadNumber } from './components/Console';
import { Calibration } from './screens/Calibration';
import { Connect } from './screens/Connect';
import { Experiments } from './screens/Experiments';
import { Manual } from './screens/Manual';
import { MaskEditor } from './screens/MaskEditor';
import { Mission } from './screens/Mission';
import { Photos } from './screens/Photos';
import { Result, type Outcome, type ResultAction } from './screens/Result';
import { Start } from './screens/Start';

type Screen = 'connect' | 'start' | 'photos' | 'editor' | 'mission' | 'result' | 'manual' | 'experiments' | 'calibration';

/** Po co są zdjęcia przedmiotu: misja autonomiczna albo tryb manualny z szukaniem. */
type PhotosFor = 'mission' | 'manual';

type ResultInfo = { kind: 'mission' | 'manual'; outcome: Outcome; durationMs: number; error: string | null };

const NOTICE_MS = 8000;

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

/** Misja startuje z prędkością ustawioną ostatnio suwakiem (zapamiętana w przeglądarce). */
const startMission = () =>
  api.startMission({ speed: loadNumber(MISSION_SPEED_KEY, MISSION_SPEED.initial, MISSION_SPEED.min, MISSION_SPEED.max) });

export default function App() {
  const [screen, setScreen] = useState<Screen>('connect');
  const [hostname, setHostname] = useState('');
  const [editing, setEditing] = useState<ReferenceImage | null>(null);
  const [linkUp, setLinkUp] = useState(false);
  const [status, setStatus] = useState<StatusInfo>(IDLE);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [startedAt, setStartedAt] = useState<number | null>(null);
  // Prawdopodobieństwo widać, gdy backend ma wykrywanie obiektu (VISION=on) — zapamiętane przy starcie sesji.
  const [missionVision, setMissionVision] = useState(false);
  const [photosFor, setPhotosFor] = useState<PhotosFor>('mission');
  const [manualSearch, setManualSearch] = useState(false);
  const [result, setResult] = useState<ResultInfo | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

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
            kind: 'mission',
            outcome,
            durationMs: startedRef.current ? Date.now() - startedRef.current : 0,
            error: next.error,
          });
          setScreen('result');
        }
      }),
    [],
  );

  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(null), NOTICE_MS);
    return () => clearTimeout(timer);
  }, [notice]);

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

  function resultActions(info: ResultInfo): ResultAction[] {
    const home = { label: 'Ekran główny', run: () => setScreen('start') };
    if (info.kind === 'manual') {
      return [
        // Model przedmiotu jest już zbudowany — misja szuka tego samego przedmiotu, bez nowych zdjęć.
        {
          label: 'Szukaj dalej autonomicznie',
          run: async () => {
            await startMission();
            missionStarted();
          },
        },
        {
          label: 'Steruj ponownie',
          run: () => {
            setManualSearch(true);
            setScreen('manual');
          },
        },
        home,
      ];
    }
    return [
      {
        label: 'Spróbuj ponownie',
        run: async () => {
          await startMission();
          missionStarted();
        },
      },
      {
        label: 'Nowa eksploracja',
        run: () => {
          setPhotosFor('mission');
          setScreen('photos');
        },
      },
      home,
    ];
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
          notice={notice}
          onNext={() => {
            setNotice(null);
            setPhotosFor('mission');
            setScreen('photos');
          }}
          onExperiments={() => {
            setNotice(null);
            setScreen('experiments');
          }}
          onCalibration={() => {
            setNotice(null);
            setScreen('calibration');
          }}
          onManual={(search) => {
            setNotice(null);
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
      content = (
        <Manual
          search={manualSearch}
          onExit={(message) => {
            setNotice(message ?? null);
            setScreen('start');
          }}
          onFinished={(summary) => {
            setMissionVision(status.visionAvailable);
            setSnapshot(summary.snapshot);
            setResult({
              kind: 'manual',
              outcome: summary.snapshot?.search?.mode === 'FOUND' ? 'found' : 'not-found',
              durationMs: summary.durationMs,
              error: null,
            });
            setScreen('result');
          }}
        />
      );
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
            await startMission();
            missionStarted();
          }}
        />
      );
      break;
    case 'experiments':
      content = <Experiments linkUp={linkUp} status={status} onBack={() => setScreen('start')} />;
      break;
    case 'calibration':
      content = <Calibration linkUp={linkUp} status={status} onBack={() => setScreen('start')} />;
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
          key={`${result.kind}-${result.outcome}-${result.durationMs}`}
          kind={result.kind}
          outcome={result.outcome}
          snapshot={snapshot}
          durationMs={result.durationMs}
          error={result.error}
          vision={missionVision}
          actions={resultActions(result)}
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
