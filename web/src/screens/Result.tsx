import { useEffect, useState } from 'react';

import { api } from '../api';
import type { CameraSource, MissionCapture, Snapshot } from '../api/types';
import { CameraDialog } from '../components/CameraFeed';
import {
  Chip,
  ConsoleBar,
  ConsoleBody,
  MapView,
  ProbMapView,
  RobotState,
  Segmented,
  StillCam,
  Tele,
  VIEW_CAMERAS,
  ViewTile,
  exploredArea,
  useBlockSpaceOnButtons,
  type CamView,
  type Tone,
} from '../components/Console';
import { CAMERAS, Spinner } from '../components/ui';
import { formatDuration, formatMeters, polylineLength } from '../lib/grid';

export type Outcome = 'found' | 'not-found' | 'stopped' | 'error';

/** Akcja na dole podsumowania; pierwsza jest główna. */
export type ResultAction = { label: string; run: () => Promise<void> | void };

type Props = {
  /** mission = misja autonomiczna, manual = sesja ręczna z szukaniem przedmiotu. */
  kind: 'mission' | 'manual';
  outcome: Outcome;
  snapshot: Snapshot | null;
  durationMs: number;
  error: string | null;
  /** Sesja liczyła P(obiekt) (VISION=on): mapa P(obiekt) i nakładki na zdjęciach. */
  vision: boolean;
  actions: ResultAction[];
};

const label = (source: CameraSource) => CAMERAS.find((c) => c.source === source)!.label;

function headline(kind: Props['kind'], outcome: Outcome, vision: boolean): [string, Tone][] {
  if (kind === 'manual') {
    return [
      ['Sesja ręczna zakończona', 'muted'],
      outcome === 'found' ? ['Znaleziono przedmiot', 'found'] : ['Nie znaleziono przedmiotu', 'wait'],
    ];
  }
  if (outcome === 'found') return [['Znaleziono przedmiot', 'found']];
  if (outcome === 'error') return [['Błąd', 'err']];
  if (outcome === 'stopped') return [['Eksploracja przerwana', 'muted'], ['STOP operatora', 'wait']];
  return [[vision ? 'Nie znaleziono przedmiotu' : 'Eksploracja zakończona', 'muted']];
}

/** Kamera, na której widać przedmiot: duża (zielona ramka); reszta mniejsza obok. */
const CAM_VIEW: Record<CameraSource, CamView> = {
  frontleft: 'front',
  frontright: 'front',
  left: 'left',
  right: 'right',
  back: 'back',
};

export function Result({ kind, outcome, snapshot, durationMs, error, vision, actions }: Props) {
  const [capture, setCapture] = useState<MissionCapture | null>(null);
  const [zoomed, setZoomed] = useState<CameraSource | null>(null);
  const found = outcome === 'found';
  const [mapView, setMapView] = useState<'map' | 'prob'>(kind === 'manual' && vision && !found ? 'prob' : 'map');
  const [layer, setLayer] = useState<'photo' | 'prob'>('photo');
  const [busy, setBusy] = useState<number | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [endedAt] = useState(() => new Date());

  useBlockSpaceOnButtons();

  useEffect(() => {
    api.missionCapture().then(setCapture).catch(() => setCapture(null));
  }, []);

  async function run(i: number) {
    setBusy(i);
    setActionError(null);
    try {
      await actions[i].run();
    } catch (e) {
      setActionError((e as Error).message);
      setBusy(null);
    }
  }

  const start = snapshot?.trajectory[0] ?? null;
  const target = snapshot?.search?.target ?? null;
  const fromStart = found && start && target ? Math.hypot(target[0] - start[0], target[1] - start[1]) : null;
  const travelled = snapshot ? polylineLength(snapshot.trajectory) : 0;
  const area = exploredArea(snapshot);
  const stamp = formatDuration(durationMs);

  const image = (source: CameraSource) => (capture ? (layer === 'prob' ? capture.probabilityImages[source] : capture.images[source]) : null);
  const still = (source: CameraSource) => (
    <StillCam key={`${source}-${layer}`} source={source} label={label(source)} src={image(source)} upright={capture?.upright} stamp={stamp} />
  );
  const layerTools = vision ? (
    <Segmented
      value={layer}
      options={[
        { value: 'photo', label: 'Zdjęcia' },
        { value: 'prob', label: 'P(obiekt)' },
      ]}
      onChange={setLayer}
    />
  ) : null;

  const objectCamera = found ? (capture?.objectCamera ?? null) : null;
  const stats: [string, string][] = [
    ...(fromStart !== null ? ([['Od startu', formatMeters(fromStart)]] as [string, string][]) : []),
    ['Czas', stamp],
    ['Trasa', formatMeters(travelled)],
    ['Zbadano', `${area.toFixed(0)} m²`],
  ];

  const statsRow =
    outcome === 'error' ? (
      <div className="cerr" role="alert">
        <b>Misja przerwana przez błąd</b>
        <span>{error ?? 'Backend nie podał szczegółów.'}</span>
      </div>
    ) : (
      <div className="cstats">
        {stats.map(([k, v]) => (
          <div className="cstat" key={k}>
            <span>{k}</span>
            <b>{v}</b>
          </div>
        ))}
      </div>
    );

  const actionsRow = (
    <div className="cacts">
      {actionError ? <p className="error">{actionError}</p> : null}
      {actions.map((a, i) => (
        <button key={a.label} type="button" className={`cbtn ${i === 0 ? 'cbtn-primary' : ''}`} disabled={busy !== null} onClick={() => run(i)}>
          {busy === i ? <Spinner /> : null}
          {a.label}
        </button>
      ))}
    </div>
  );

  const mainTile = (
    <ViewTile
      view={mapView}
      main
      tools={
        vision ? (
          <Segmented
            value={mapView}
            options={[
              { value: 'map', label: 'Mapa' },
              { value: 'prob', label: 'P(obiekt)' },
            ]}
            onChange={setMapView}
          />
        ) : null
      }
    >
      {mapView === 'map' ? <MapView snapshot={snapshot} variant="result" legend /> : <ProbMapView intervalMs={0} />}
    </ViewTile>
  );

  let body;
  if (found) {
    // Duże zdjęcie przedmiotu, pod nim pozostałe kamery z tej samej chwili.
    const others = CAMERAS.filter((c) => c.source !== objectCamera);
    body = (
      <ConsoleBody
        main={mainTile}
        cols="repeat(4, 1fr)"
        areas={'"photo photo photo photo" "c0 c1 c2 c3" "stats stats stats stats" "actions actions actions actions"'}
        rows="1.75fr 0.8fr auto auto"
      >
        <ViewTile
          view={objectCamera ? CAM_VIEW[objectCamera] : 'front'}
          area="photo"
          main
          tone="found"
          caption={objectCamera ? `${label(objectCamera)} · przedmiot` : 'Zdjęcie przedmiotu'}
          tools={layerTools}
          overlay={
            snapshot?.search ? <span className="cv-ptag ok">P {snapshot.search.probability.toFixed(2)}</span> : null
          }
        >
          {objectCamera ? (
            <button type="button" className="cv-zoom" onClick={() => setZoomed(objectCamera)} aria-label="Powiększ zdjęcie przedmiotu">
              {still(objectCamera)}
            </button>
          ) : (
            <StillCam source="frontleft" label="zdjęcie przedmiotu — brak zrzutu" src={null} />
          )}
        </ViewTile>
        {others.slice(0, 4).map((c, i) => (
          <ViewTile key={c.source} view={CAM_VIEW[c.source]} area={`c${i}`} caption={c.label} onSelect={() => setZoomed(c.source)}>
            {still(c.source)}
          </ViewTile>
        ))}
        {statsRow}
        {actionsRow}
      </ConsoleBody>
    );
  } else {
    // Kamery w chwili zakończenia, w tych samych miejscach co w trakcie sesji.
    const other: 'map' | 'prob' = mapView === 'map' ? 'prob' : 'map';
    const areas = vision
      ? '"s0 s0" "s1 s2" "s3 s4" "stats stats" "actions actions"'
      : '"s0 s0" "s1 s2" "s3 s3" "stats stats" "actions actions"';
    const cams: CamView[] = ['front', 'left', 'right', 'back'];
    body = (
      <ConsoleBody main={mainTile} areas={areas} rows="1fr 0.85fr 0.85fr auto auto">
        {cams.map((view, i) => (
          <ViewTile key={view} view={view} area={`s${i}`} tools={i === 0 ? layerTools : null} onSelect={i === 0 ? undefined : () => setZoomed(VIEW_CAMERAS[view][0])}>
            {VIEW_CAMERAS[view].map(still)}
          </ViewTile>
        ))}
        {vision ? (
          <ViewTile view={other} area="s4" onSelect={() => setMapView(other)}>
            {other === 'map' ? <MapView snapshot={snapshot} variant="result" /> : <ProbMapView intervalMs={0} />}
          </ViewTile>
        ) : null}
        {statsRow}
        {actionsRow}
      </ConsoleBody>
    );
  }

  return (
    <div className="console">
      <ConsoleBar>
        {headline(kind, outcome, vision).map(([text, tone]) => (
          <Chip key={text} tone={tone}>
            {text}
          </Chip>
        ))}
        <Tele items={[['zakończono', endedAt.toLocaleTimeString('pl-PL', { hour: '2-digit', minute: '2-digit' })]]} />
        {/* W miejscu STOP nie ma przycisku: odruchowe kliknięcie nie uruchomi nowej misji. */}
        <div className="cbar-end">
          <RobotState>Robot zatrzymany</RobotState>
        </div>
      </ConsoleBar>

      {body}

      {zoomed ? (
        <CameraDialog
          source={zoomed}
          label={zoomed === objectCamera ? `${label(zoomed)} · przedmiot` : label(zoomed)}
          src={capture ? capture.images[zoomed] : null}
          probabilitySrc={vision ? (capture ? capture.probabilityImages[zoomed] : null) : undefined}
          initialLayer={layer}
          upright={capture?.upright}
          onClose={() => setZoomed(null)}
        />
      ) : null}
    </div>
  );
}
