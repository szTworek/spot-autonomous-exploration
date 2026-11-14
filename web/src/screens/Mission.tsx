import { useEffect, useRef, useState } from 'react';

import { api } from '../api';
import { MISSION_SPEED, type Snapshot, type StatusInfo } from '../api/types';
import {
  Banner,
  Chip,
  CamGrid,
  Column,
  ConsoleBar,
  LayerSwitch,
  LiveCam,
  MISSION_SPEED_KEY,
  MapSwitch,
  MapView,
  ProbCam,
  ProbMapView,
  SpeedSlider,
  SplitBody,
  StopButton,
  Tele,
  VIEW_CAMERAS,
  VIEW_META,
  ViewTile,
  Zone,
  isCamView,
  useConsoleKeys,
  useNow,
  useStoredNumber,
  useViewSlots,
  viewToward,
  type CamView,
  type Tone,
} from '../components/Console';
import { CAMERAS } from '../components/ui';
import { formatDuration, formatMeters, polylineLength } from '../lib/grid';

type Props = {
  status: StatusInfo;
  snapshot: Snapshot | null;
  startedAt: number | null;
  linkUp: boolean;
  /** Backend liczy prawdopodobieństwo (VISION=on): widać mapę prawdopodobieństwa i nakładki na zdjęciach. */
  vision: boolean;
};

/** Powyżej tej prędkości mapa i prawdopodobieństwo dostają wyraźnie mniej klatek na metr trasy. */
const FAST_SPEED = 0.4;
const SPEED_SEND_MS = 150;

function phase(status: StatusInfo, snapshot: Snapshot | null): { label: string; tone: Tone } {
  if (status.status === 'connecting' || (status.status === 'running' && !snapshot)) {
    return { label: 'Uruchamianie', tone: 'wait' };
  }
  const mode = snapshot?.search?.mode ?? status.search?.mode;
  if (mode === 'VERIFY') return { label: 'Weryfikacja', tone: 'verify' };
  return { label: 'Eksploracja', tone: 'explore' };
}

const camLabel = (source: string) => CAMERAS.find((c) => c.source === source)!.label;

export function Mission({ status, snapshot, startedAt, linkUp, vision }: Props) {
  // Dwie strefy: mapy (lewa połowa, przełącznik mapa / prawdopodobieństwo) i kamery (prawa połowa,
  // duża kamera + Lewa · Tył · Prawa). Zamiana widoków działa tylko w obrębie strefy.
  const { main: bigCam, slots: smallCams, select: selectCam } = useViewSlots('front', ['left', 'back', 'right']);
  const [mapView, setMapView] = useState<'map' | 'prob'>('map');
  const [layer, setLayer] = useState<'photo' | 'prob'>('photo');
  const [speed, setSpeed] = useStoredNumber(MISSION_SPEED_KEY, MISSION_SPEED.initial, MISSION_SPEED.min, MISSION_SPEED.max);
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [speedError, setSpeedError] = useState<string | null>(null);
  const now = useNow(1000);

  // Zamknięcie karty w trakcie misji wymaga potwierdzenia.
  useEffect(() => {
    const guard = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener('beforeunload', guard);
    return () => window.removeEventListener('beforeunload', guard);
  }, []);

  // Suwak: zmiana trafia do backendu po krótkiej chwili bez ruchu (nie przy każdym pikselu).
  const sentSpeed = useRef(speed);
  useEffect(() => {
    if (speed === sentSpeed.current || !status.running) return;
    const timer = setTimeout(() => {
      sentSpeed.current = speed;
      api
        .setMissionSpeed(speed)
        .then(() => setSpeedError(null))
        .catch((e: Error) => setSpeedError(`Nie udało się zmienić prędkości: ${e.message}`));
    }, SPEED_SEND_MS);
    return () => clearTimeout(timer);
  }, [speed, status.running]);

  // STOP działa od razu, bez potwierdzenia — to przycisk bezpieczeństwa.
  async function stop() {
    if (stopping) return;
    setStopping(true);
    setError(null);
    try {
      await api.stopMission();
    } catch (e) {
      setError((e as Error).message);
      setStopping(false);
    }
  }

  const step = (direction: -1 | 1) =>
    setSpeed((v) => Math.min(MISSION_SPEED.max, Math.max(MISSION_SPEED.min, Math.round((v + direction * MISSION_SPEED.step) * 100) / 100)));

  useConsoleKeys({
    onStop: stop,
    onView: (view) => {
      if (view === 'map' || (view === 'prob' && vision)) setMapView(view);
      else if (isCamView(view)) selectCam(view);
    },
    onSpeed: step,
    onLayer: vision ? () => setLayer((l) => (l === 'photo' ? 'prob' : 'photo')) : undefined,
  });

  const { label, tone } = phase(status, snapshot);
  const search = snapshot?.search ?? status.search;
  const verifying = search?.mode === 'VERIFY';
  const suspectView = verifying ? viewToward(snapshot?.robot ?? null, search?.target ?? null) : null;
  const elapsed = startedAt ? now - startedAt : 0;
  const travelled = snapshot ? polylineLength(snapshot.trajectory) : 0;

  function cams(view: CamView, isMain: boolean) {
    return VIEW_CAMERAS[view].map((source) =>
      isMain && vision && layer === 'prob' ? (
        <ProbCam key={`p-${source}`} source={source} label={camLabel(source)} active={status.running} />
      ) : (
        <LiveCam key={source} source={source} label={camLabel(source)} active={status.running} blind={status.blindCameras.includes(source)} />
      ),
    );
  }

  const alert =
    verifying && search ? (
      <div className="cv-alert" role="status">
        <b>Podejrzany obiekt</b>
        <span>
          P = {search.probability.toFixed(2)}
          {suspectView ? ` · kamera ${VIEW_META[suspectView].name}` : ''} · robot podjeżdża, żeby sprawdzić
        </span>
        {suspectView && suspectView !== bigCam ? (
          <button type="button" onClick={() => selectCam(suspectView)}>
            Pokaż {VIEW_META[suspectView].name} · {VIEW_META[suspectView].key}
          </button>
        ) : null}
      </div>
    ) : null;

  const message = snapshot?.message ?? status.message;

  return (
    <div className="console">
      <ConsoleBar>
        <Chip tone={tone} pulse>
          {label}
        </Chip>
        {verifying && search ? <Chip tone="verify">P = {search.probability.toFixed(2)}</Chip> : null}
        <Tele
          items={[
            ['czas', formatDuration(elapsed)],
            ['trasa', formatMeters(travelled)],
            ['iteracja', String(snapshot?.iteration ?? status.iteration)],
          ]}
        />
        <div className="cbar-end">
          <SpeedSlider
            id="mission-speed"
            label="Prędkość"
            value={speed}
            min={MISSION_SPEED.min}
            max={MISSION_SPEED.max}
            step={MISSION_SPEED.step}
            minLabel={MISSION_SPEED.min.toFixed(2)}
            maxLabel={MISSION_SPEED.max.toFixed(2)}
            display={`${speed.toFixed(2)} m/s`}
            hint={speed > FAST_SPEED ? 'szybko: mniej klatek na metr' : null}
            onChange={setSpeed}
          />
          <StopButton busy={stopping} onStop={stop} />
        </div>
      </ConsoleBar>

      {!linkUp ? <Banner tone="err">Brak połączenia z serwerem</Banner> : null}
      {error ? <Banner tone="err">{error}</Banner> : null}
      {speedError ? <Banner tone="warn">{speedError}</Banner> : null}
      {status.blindCameras.length ? <Banner tone="warn">Tryb awaryjny: niesprawne kamery {status.blindCameras.join(', ')}</Banner> : null}

      <SplitBody>
        <Column>
          <Zone kind="maps" title="Mapy" hint={vision ? 'mapa lub prawdopodobieństwo' : message} keys={vision ? '5 · 6' : '5'}>
            <ViewTile view={mapView} main tools={vision ? <MapSwitch value={mapView} onChange={setMapView} /> : null} overlay={alert}>
              {mapView === 'map' ? <MapView snapshot={snapshot} variant="live" legend /> : <ProbMapView />}
            </ViewTile>
          </Zone>
        </Column>
        <Column>
          <Zone kind="cams" title="Kamery" hint="przód u góry, tył na dole" keys="1–4">
            <CamGrid
              big={
                <ViewTile
                  view={bigCam}
                  main
                  tone={suspectView === bigCam ? 'verify' : undefined}
                  tools={vision ? <LayerSwitch value={layer} onChange={setLayer} /> : null}
                >
                  {cams(bigCam as CamView, true)}
                </ViewTile>
              }
              small={smallCams.map((view) => (
                <ViewTile key={view} view={view} tone={suspectView === view ? 'verify' : undefined} onSelect={() => selectCam(view)}>
                  {cams(view as CamView, false)}
                </ViewTile>
              ))}
            />
          </Zone>
        </Column>
      </SplitBody>
    </div>
  );
}
