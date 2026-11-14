import { useEffect, useState } from 'react';

import { api } from '../api';
import type { CameraSource, MissionCapture, Snapshot } from '../api/types';
import { CameraDialog } from '../components/CameraFeed';
import {
  CamGrid,
  Chip,
  Column,
  ConsoleBar,
  LayerSwitch,
  MapSwitch,
  MapView,
  ProbMapView,
  RobotState,
  StillCam,
  SplitBody,
  Tele,
  VIEW_CAMERAS,
  ViewTile,
  Zone,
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
  /** Sesja liczyła prawdopodobieństwo (VISION=on): mapa prawdopodobieństwa i nakładki na zdjęciach. */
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
    <StillCam key={`${source}-${layer}`} source={source} label={label(source)} src={image(source)} stamp={stamp} />
  );
  const layerTools = vision ? <LayerSwitch value={layer} onChange={setLayer} photoLabel="Zdjęcia" /> : null;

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

  // Lewa połowa: strefa map (przełącznik mapa / prawdopodobieństwo). Prawa: strefa kamer ze zdjęciami
  // z końca sesji, pod nią liczby i przyciski.
  const mapsZone = (
    <Zone kind="maps" title="Mapy" hint={found ? 'miejsce przedmiotu i trasa' : 'trasa i zbadany obszar'}>
      <ViewTile view={mapView} main tools={vision ? <MapSwitch value={mapView} onChange={setMapView} /> : null}>
        {mapView === 'map' ? <MapView snapshot={snapshot} variant="result" legend /> : <ProbMapView intervalMs={0} />}
      </ViewTile>
    </Zone>
  );

  let cams;
  if (found) {
    // Duże zdjęcie przedmiotu, pod nim pozostałe kamery z tej samej chwili.
    const others = CAMERAS.filter((c) => c.source !== objectCamera).slice(0, 4);
    cams = (
      <CamGrid
        big={
          <ViewTile
            view={objectCamera ? CAM_VIEW[objectCamera] : 'front'}
            main
            tone="found"
            caption={objectCamera ? `${label(objectCamera)} · przedmiot` : 'Zdjęcie przedmiotu'}
            tools={layerTools}
            overlay={snapshot?.search ? <span className="cv-ptag ok">P {snapshot.search.probability.toFixed(2)}</span> : null}
          >
            {objectCamera ? (
              <button type="button" className="cv-zoom" onClick={() => setZoomed(objectCamera)} aria-label="Powiększ zdjęcie przedmiotu">
                {still(objectCamera)}
              </button>
            ) : (
              <StillCam source="frontleft" label="zdjęcie przedmiotu — brak zrzutu" src={null} />
            )}
          </ViewTile>
        }
        small={others.map((c) => (
          <ViewTile key={c.source} view={CAM_VIEW[c.source]} caption={c.label} onSelect={() => setZoomed(c.source)}>
            {still(c.source)}
          </ViewTile>
        ))}
      />
    );
  } else {
    // Kamery w chwili zakończenia, w tym samym układzie co w trakcie sesji.
    const smallViews: CamView[] = ['left', 'back', 'right'];
    cams = (
      <CamGrid
        big={
          <ViewTile view="front" main tools={layerTools}>
            {VIEW_CAMERAS.front.map(still)}
          </ViewTile>
        }
        small={smallViews.map((view) => (
          <ViewTile key={view} view={view} onSelect={() => setZoomed(VIEW_CAMERAS[view][0])}>
            {VIEW_CAMERAS[view].map(still)}
          </ViewTile>
        ))}
      />
    );
  }

  const body = (
    <SplitBody>
      <Column>{mapsZone}</Column>
      <Column>
        <Zone kind="cams" title="Kamery" hint={found ? 'zdjęcia z chwili znalezienia · kliknij, by powiększyć' : 'zdjęcia z końca sesji · kliknij, by powiększyć'}>
          {cams}
        </Zone>
        {statsRow}
        {actionsRow}
      </Column>
    </SplitBody>
  );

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
          onClose={() => setZoomed(null)}
        />
      ) : null}
    </div>
  );
}
