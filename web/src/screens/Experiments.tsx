import { useEffect, useRef, useState } from 'react';

import { api } from '../api';
import {
  EXPERIMENT_BETAS,
  EXPERIMENT_SPEEDS,
  MISSION_SPEED,
  type ExperimentFile,
  type ExperimentKind,
  type ExperimentRun,
  type ExperimentState,
  type ReferenceImage,
  type SavedExperiment,
  type Snapshot,
  type StatusInfo,
} from '../api/types';
import {
  Banner,
  Chip,
  Column,
  ConsoleBar,
  MISSION_SPEED_KEY,
  MapSwitch,
  MapZoneView,
  Segmented,
  SpeedSlider,
  SplitBody,
  StopButton,
  Tele,
  ViewTile,
  Zone,
  isMapView,
  useConsoleKeys,
  useNow,
  useStoredNumber,
  type MapViewKey,
  type Tone,
} from '../components/Console';
import { formatDuration } from '../lib/grid';
import './experiments.css';

const POLL_MS = 1000;
const MAX_VALUES = 20;

const OUTCOME_LABEL: Record<string, string> = {
  found: 'znaleziony',
  exhausted: 'brak celów',
  timeout: 'limit czasu',
  stopped: 'zatrzymany',
  error: 'błąd',
};

/** Co się zmienia między przejazdami: zakres, krok przy dodawaniu, wartości domyślne, opis. */
const KINDS: Record<
  ExperimentKind,
  { name: string; short: string; min: number; max: number; step: number; defaults: readonly number[]; format: (v: number) => string }
> = {
  beta: { name: 'Eksperyment β', short: 'beta', min: 0, max: 1, step: 0.05, defaults: EXPERIMENT_BETAS, format: (v) => v.toFixed(2) },
  speed: {
    name: 'Eksperyment prędkości',
    short: 'prędkość',
    min: MISSION_SPEED.min,
    max: MISSION_SPEED.max,
    step: 0.05,
    defaults: EXPERIMENT_SPEEDS,
    format: (v) => `${v.toFixed(2)} m/s`,
  },
};

const sec = (value: number | null) => (value === null ? '—' : `${value.toFixed(1).replace('.', ',')} s`);
const meters = (value: number | null) => (value === null ? '—' : `${value.toFixed(2).replace('.', ',')} m`);

function parseValue(text: string, kind: ExperimentKind): number | null {
  const value = Number(text.replace(',', '.'));
  const { min, max } = KINDS[kind];
  return text.trim() !== '' && Number.isFinite(value) && value >= min && value <= max ? value : null;
}

function runPhase(run: ExperimentRun, current: boolean, status: StatusInfo): string {
  if (run.status === 'pending') return 'czeka';
  if (run.status === 'skipped') return 'pominięty';
  if (run.status === 'running' && current) {
    if (status.phase === 'homing') return 'powrót na start';
    if (status.status === 'connecting') return 'wstawanie';
    return 'szukanie';
  }
  return run.outcome ? OUTCOME_LABEL[run.outcome] ?? run.outcome : 'koniec';
}

type Selected = { id: string; title: string; kind: ExperimentKind; run: ExperimentRun };

/** Eksperymenty na robocie (backend experiment.py): seria misji z jednego punktu startu, po każdej
 *  Spot sam wraca na start. Zmienia się beta albo prędkość; wyniki i mapy przejazdów zostają na dysku.
 *  status: ostatni status misji z App — strumień wysyła go tylko przy połączeniu i przy zmianie, więc
 *  ekran otwarty po połączeniu nie dostałby go z własnej subskrypcji. */
export function Experiments({ linkUp, status, onBack }: { linkUp: boolean; status: StatusInfo; onBack: () => void }) {
  const [exp, setExp] = useState<ExperimentState | null>(null);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [references, setReferences] = useState<ReferenceImage[] | null>(null);
  const [files, setFiles] = useState<ExperimentFile[]>([]);
  const [viewing, setViewing] = useState<SavedExperiment | null>(null);
  const [selected, setSelected] = useState<Selected | null>(null);

  const [title, setTitle] = useState('');
  const [kind, setKind] = useState<ExperimentKind>('beta');
  const [values, setValues] = useState<Record<ExperimentKind, string[]>>({
    beta: EXPERIMENT_BETAS.map((v) => v.toFixed(2)),
    speed: EXPERIMENT_SPEEDS.map((v) => v.toFixed(2)),
  });
  const [fixedBeta, setFixedBeta] = useState('0.84');
  const [repeats, setRepeats] = useState(1);
  const [limitMin, setLimitMin] = useState(10);
  const [pauseS, setPauseS] = useState(5);
  const [shuffle, setShuffle] = useState(false);
  const [speed, setSpeed] = useStoredNumber(MISSION_SPEED_KEY, MISSION_SPEED.initial, MISSION_SPEED.min, MISSION_SPEED.max);

  const [mapView, setMapView] = useState<MapViewKey>('map');
  const [busy, setBusy] = useState<'model' | 'start' | 'stop' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const runClock = useRef<{ key: string; at: number } | null>(null);
  const now = useNow(1000);

  const running = exp?.status === 'running';

  // Stan eksperymentu z backendu (przeżywa odświeżenie strony — eksperyment działa w backendzie).
  useEffect(() => {
    let alive = true;
    const poll = () =>
      api
        .experimentState()
        .then((state) => alive && setExp(state))
        .catch(() => undefined);
    poll();
    const timer = setInterval(poll, POLL_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, []);

  // Mapa na żywo (ten sam strumień co ekran misji).
  useEffect(
    () =>
      api.subscribe((event) => {
        if (event.type === 'snapshot') setSnapshot(event.snapshot);
      }),
    [],
  );

  useEffect(() => {
    api.listReferences().then(setReferences).catch(() => setReferences([]));
  }, []);

  // Lista zapisanych wyników: na wejściu i po każdym zakończonym przejeździe.
  const doneCount = exp?.runs.filter((r) => r.status === 'done').length ?? 0;
  useEffect(() => {
    api.experimentFiles().then(setFiles).catch(() => undefined);
  }, [doneCount, exp?.status]);

  const current = exp && exp.current !== null ? exp.runs[exp.current] : null;
  const clockKey = current ? `${exp?.id}-${current.index}-${status.phase ?? ''}` : null;
  if (clockKey && runClock.current?.key !== clockKey) runClock.current = { key: clockKey, at: Date.now() };
  if (!clockKey) runClock.current = null;

  const masked = references?.filter((r) => r.maskUrl).length ?? 0;
  const list = values[kind];
  const parsed = list.map((text) => parseValue(text, kind));
  const beta = parseValue(fixedBeta, 'beta');
  const settingsOk = list.length > 0 && parsed.every((v) => v !== null) && (kind === 'beta' || beta !== null);
  const visionOk = status.visionAvailable;
  const canStart = !running && busy === null && linkUp && visionOk && masked > 0 && settingsOk;

  const setList = (update: (items: string[]) => string[]) => setValues((all) => ({ ...all, [kind]: update(all[kind]) }));

  function addValue() {
    const { step, max, min } = KINDS[kind];
    const valid = parsed.filter((v): v is number => v !== null);
    const last = valid.length ? valid[valid.length - 1] : undefined;
    const next = last === undefined ? (min + max) / 2 : Math.min(max, last + step);
    setList((items) => [...items, next.toFixed(2)]);
  }

  async function start() {
    if (!canStart) return;
    setError(null);
    try {
      setBusy('model');
      await api.buildModel(); // model z obecnych zdjęć i masek — ten sam dla wszystkich przejazdów
      setBusy('start');
      setSnapshot(null);
      setViewing(null);
      setSelected(null);
      setExp(
        await api.startExperiment({
          title,
          kind,
          values: parsed as number[],
          beta: beta ?? 0.84,
          speed,
          repeats,
          shuffle,
          timeLimitS: limitMin * 60,
          pauseS,
        }),
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  // STOP zatrzymuje cały eksperyment razem z robotem — od razu, bez potwierdzenia.
  async function stop() {
    if (!running || busy === 'stop') return;
    setBusy('stop');
    try {
      await api.stopExperiment();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function openSaved(id: string) {
    setError(null);
    setSelected(null);
    try {
      setViewing(await api.experimentRuns(id));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  useConsoleKeys({
    onStop: running ? stop : undefined,
    onView: (view) => {
      if (view === 'map' || (isMapView(view) && visionOk)) setMapView(view);
    },
  });

  let chip: { label: string; tone: Tone };
  if (running && current) {
    const phaseLabel = runPhase(current, true, status);
    chip = { label: `${phaseLabel[0].toUpperCase()}${phaseLabel.slice(1)}`, tone: status.phase === 'homing' ? 'verify' : 'explore' };
  } else if (exp?.status === 'finished') chip = { label: 'Eksperyment zakończony', tone: 'found' };
  else if (exp?.status === 'error') chip = { label: 'Eksperyment przerwany', tone: 'err' };
  else if (exp?.status === 'stopped') chip = { label: 'Eksperyment zatrzymany', tone: 'muted' };
  else chip = { label: 'Eksperymenty', tone: 'wait' };

  // Tabela: otwarty zapisany eksperyment albo bieżący (z backendu).
  const table = viewing ?? (exp?.id ? { id: exp.id, title: exp.title, kind: exp.kind, runs: exp.runs } : null);
  const tableLive = !viewing && Boolean(exp?.id);
  const csvUrl = table?.id ? api.experimentCsvUrl(table.id) : null;

  return (
    <div className="console xp">
      <ConsoleBar>
        <button type="button" className="cbtn" onClick={onBack} disabled={running}>
          ‹ Wróć
        </button>
        <Chip tone={chip.tone} pulse={running}>
          {chip.label}
        </Chip>
        {running && current && exp ? (
          <Tele
            items={[
              ['przejazd', `${current.index}/${exp.runs.length}`],
              [KINDS[exp.kind].short, KINDS[exp.kind].format(current.value)],
              [status.phase === 'homing' ? 'powrót' : 'czas', formatDuration(runClock.current ? now - runClock.current.at : 0)],
            ]}
          />
        ) : null}
        <div className="cbar-end">{running ? <StopButton busy={busy === 'stop'} onStop={stop} /> : null}</div>
      </ConsoleBar>

      {!linkUp ? <Banner tone="err">Brak połączenia z serwerem</Banner> : null}
      {error ? <Banner tone="err">{error}</Banner> : null}
      {exp?.status === 'error' && exp.error ? <Banner tone="err">{exp.error}</Banner> : null}

      <SplitBody cols="minmax(0, 1fr) minmax(0, 1fr)">
        <Column>
          {!running ? (
            <section className="cpanel xp-panel" aria-label="Ustawienia">
              <span className="cpanel-ttl">Nowy eksperyment</span>
              <ol className="xp-check">
                <li className={linkUp ? 'ok' : 'bad'}>Połączenie z backendem</li>
                <li className={visionOk ? 'ok' : 'bad'}>Wykrywanie obiektu (VISION=on)</li>
                <li className={masked > 0 ? 'ok' : 'bad'}>
                  Zdjęcia przedmiotu z maskami: {references === null ? '…' : `${masked}/${references.length}`}
                  {masked > 0 ? ' — model zostanie zbudowany z tych masek' : ' — dodaj zdjęcia na ekranie startowym'}
                </li>
                <li className="note">
                  Ustaw Spota w miejscu startu i obiekt w stałym miejscu. Pozycja i orientacja robota na początku przejazdu 1
                  to punkt powrotu dla wszystkich kolejnych.
                </li>
              </ol>

              <label className="xp-field">
                Tytuł
                <input value={title} maxLength={120} placeholder="np. Sala 102, obiekt za szafą" onChange={(e) => setTitle(e.target.value)} />
              </label>

              <div className="xp-kind">
                <span>Co zmieniamy</span>
                <Segmented<ExperimentKind>
                  value={kind}
                  options={[
                    { value: 'beta', label: 'Beta' },
                    { value: 'speed', label: 'Prędkość' },
                  ]}
                  onChange={setKind}
                />
              </div>

              <fieldset className="xp-values">
                <legend>
                  {kind === 'beta' ? 'Wartości beta (0–1)' : `Prędkości [m/s] (${MISSION_SPEED.min.toFixed(2)}–${MISSION_SPEED.max.toFixed(2)})`} ·{' '}
                  {list.length}
                </legend>
                {list.map((text, k) => (
                  <span className="xp-value" key={`${kind}-${k}`}>
                    <input
                      inputMode="decimal"
                      value={text}
                      aria-label={`${KINDS[kind].short} ${k + 1}`}
                      aria-invalid={parsed[k] === null}
                      onChange={(e) => setList((items) => items.map((v, i) => (i === k ? e.target.value : v)))}
                    />
                    <button
                      type="button"
                      aria-label={`Usuń wartość ${k + 1}`}
                      disabled={list.length <= 1}
                      onClick={() => setList((items) => items.filter((_, i) => i !== k))}
                    >
                      ×
                    </button>
                  </span>
                ))}
                <button type="button" className="xp-add" disabled={list.length >= MAX_VALUES} onClick={addValue}>
                  + dodaj
                </button>
                <button type="button" className="xp-add" onClick={() => setList(() => KINDS[kind].defaults.map((v) => v.toFixed(2)))}>
                  domyślne
                </button>
              </fieldset>

              {kind === 'beta' ? (
                <div className="xp-speed">
                  <SpeedSlider
                    id="experiment-speed"
                    label="Stała prędkość"
                    value={speed}
                    min={MISSION_SPEED.min}
                    max={MISSION_SPEED.max}
                    step={MISSION_SPEED.step}
                    minLabel={MISSION_SPEED.min.toFixed(2)}
                    maxLabel={MISSION_SPEED.max.toFixed(2)}
                    display={`${speed.toFixed(2)} m/s`}
                    onChange={setSpeed}
                  />
                </div>
              ) : (
                <label className="xp-field xp-narrow">
                  Stała beta (0–1)
                  <input inputMode="decimal" value={fixedBeta} aria-invalid={beta === null} onChange={(e) => setFixedBeta(e.target.value)} />
                </label>
              )}

              <div className="xp-grid">
                <label>
                  Powtórzenia
                  <input type="number" min={1} max={10} value={repeats} onChange={(e) => setRepeats(Math.min(10, Math.max(1, Number(e.target.value) || 1)))} />
                </label>
                <label>
                  Limit szukania [min]
                  <input type="number" min={1} max={60} value={limitMin} onChange={(e) => setLimitMin(Math.min(60, Math.max(1, Number(e.target.value) || 1)))} />
                </label>
                <label>
                  Postój między przejazdami [s]
                  <input type="number" min={0} max={120} value={pauseS} onChange={(e) => setPauseS(Math.min(120, Math.max(0, Number(e.target.value) || 0)))} />
                </label>
                <label className="xp-inline">
                  <input type="checkbox" checked={shuffle} onChange={(e) => setShuffle(e.target.checked)} />
                  Losowa kolejność
                </label>
              </div>
              <p className="xp-summary">
                {list.length * repeats} przejazdów · do {formatDuration(list.length * repeats * limitMin * 60_000)} samego szukania
                (bez powrotów)
              </p>
              <button type="button" className="cbtn cbtn-primary xp-start" disabled={!canStart} onClick={start}>
                {busy === 'model' ? 'Budowanie modelu z masek…' : busy === 'start' ? 'Start…' : 'Zbuduj model i rozpocznij eksperyment'}
              </button>
            </section>
          ) : null}

          <section className="cpanel xp-panel xp-runs" aria-label="Przejazdy">
            <span className="cpanel-ttl">
              {table ? `${table.title || 'Bez tytułu'} · ${KINDS[table.kind].name} · ${table.id}` : 'Przejazdy'}
              {viewing && exp?.id ? (
                <button type="button" className="xp-link" onClick={() => setViewing(null)}>
                  bieżący eksperyment
                </button>
              ) : null}
              {csvUrl && table?.runs.some((r) => r.status === 'done') ? (
                <a className="xp-link" href={csvUrl} download>
                  pobierz CSV
                </a>
              ) : null}
            </span>
            {table && table.runs.length ? (
              <div className="xp-table-wrap">
                <table className="xp-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>{KINDS[table.kind].short}</th>
                      <th>stan</th>
                      <th>czas do znalezienia</th>
                      <th>czas szukania</th>
                      <th>trasa</th>
                      <th>powrót</th>
                      <th>mapy</th>
                    </tr>
                  </thead>
                  <tbody>
                    {table.runs.map((run) => {
                      const isCurrent = tableLive && exp?.current === run.index - 1;
                      const isSelected = selected?.id === table.id && selected.run.index === run.index;
                      const open = run.hasMaps ? () => setSelected({ id: table.id, title: table.title, kind: table.kind, run }) : undefined;
                      return (
                        <tr
                          key={run.index}
                          className={`${isCurrent ? 'cur' : ''} ${isSelected ? 'sel' : ''} ${open ? 'clickable' : ''} xp-${run.outcome ?? run.status}`}
                          title={run.error ?? (open ? 'Pokaż mapy tego przejazdu' : undefined)}
                          onClick={open}
                        >
                          <td>{run.index}</td>
                          <td className="num">{KINDS[table.kind].format(run.value)}</td>
                          <td>{runPhase(run, isCurrent, status)}</td>
                          <td className="num">{sec(run.tFoundS)}</td>
                          <td className="num">{sec(run.durationS)}</td>
                          <td className="num">{run.pathLengthM === null ? '—' : `${run.pathLengthM.toFixed(1).replace('.', ',')} m`}</td>
                          <td className="num">
                            {run.returnedHome === null ? '—' : run.returnedHome ? `${meters(run.homeErrorM)} od startu` : 'nieudany'}
                          </td>
                          <td>{run.hasMaps ? <span className="xp-maps-link">pokaż</span> : '—'}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="xp-empty">Jeszcze bez przejazdów.</p>
            )}
          </section>

          {files.length ? (
            <section className="cpanel xp-panel" aria-label="Zapisane eksperymenty">
              <span className="cpanel-ttl">Zapisane eksperymenty (backend/logs/experiments)</span>
              <ul className="xp-files">
                {files.map((file) => (
                  <li key={file.id} className={table?.id === file.id ? 'sel' : ''}>
                    <button type="button" onClick={() => openSaved(file.id)}>
                      <b>{file.title || 'Bez tytułu'}</b>
                      <span>
                        {KINDS[file.kind].name} · {file.id} · {file.rows} przejazdów
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
        </Column>

        <Column>
          {selected ? (
            <Zone
              kind="maps"
              title={`Przejazd ${selected.run.index} · ${KINDS[selected.kind].short} ${KINDS[selected.kind].format(selected.run.value)}`}
              hint={`${selected.title || selected.id} · koniec szukania: ${selected.run.outcome ? OUTCOME_LABEL[selected.run.outcome] : '—'}${
                selected.run.tFoundS !== null ? ` po ${sec(selected.run.tFoundS)}` : ''
              }`}
            >
              <div className="xp-maps">
                {(['map', 'belief'] as const).map((layer) => {
                  const url = api.experimentRunImageUrl(selected.id, selected.run.index, layer);
                  const label = layer === 'map' ? 'Mapa' : 'Mapa prawdopodobieństwa';
                  return (
                    <figure key={layer}>
                      {url ? <img src={url} alt={label} /> : <span className="xp-empty">Brak obrazu (mock)</span>}
                      <figcaption>{label}</figcaption>
                    </figure>
                  );
                })}
              </div>
              <button type="button" className="cbtn xp-back-live" onClick={() => setSelected(null)}>
                Mapa na żywo
              </button>
            </Zone>
          ) : (
            <Zone kind="maps" title="Mapy" hint={snapshot?.message ?? 'mapa bieżącego przejazdu · kliknij przejazd w tabeli, by zobaczyć jego mapy'}>
              <ViewTile view={mapView} main tools={visionOk ? <MapSwitch value={mapView} onChange={setMapView} /> : null}>
                <MapZoneView view={mapView} snapshot={snapshot} variant="live" />
              </ViewTile>
            </Zone>
          )}
        </Column>
      </SplitBody>
    </div>
  );
}
