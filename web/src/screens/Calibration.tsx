import { useEffect, useState } from 'react';

import { api } from '../api';
import type {
  CalibrationFile,
  CalibrationScenario,
  CalibrationState,
  CalibrationStats,
  ReferenceImage,
  StatusInfo,
} from '../api/types';
import { Banner, Chip, Column, ConsoleBar, Panel, Segmented, SplitBody } from '../components/Console';
import type { MapMarker } from '../components/MapCanvas';
import { formatDuration } from '../lib/grid';
import { Manual } from './Manual';
import './experiments.css';
import './calibration.css';

const POLL_MS = 1000;
/** Promień śladu obiektu na siatce [m] — jak object_radius_m w backendzie (komórki z m = 1). */
const OBJECT_RADIUS_M = 0.15;
/** Bez cyklu kamer dłużej niż tyle sekund = dane nie płyną (robot nie wstał, kamery stoją). */
const STALE_S = 5;
/** Orientacyjne progi liczby spojrzeń w koszu: tło (P_fa ~ 1e-5, skorelowane klatki) i obiekt (P_d). */
const LEVELS = { fa: { low: 500, ok: 3000 }, pd: { low: 10, ok: 40 } } as const;

const pct = (k: number, n: number) => (n > 0 ? `${((100 * k) / n).toFixed(2).replace('.', ',')}%` : '—');
const pct0 = (k: number, n: number) => (n > 0 ? `${Math.round((100 * k) / n)}%` : '—');
const thousands = (n: number) => (n >= 10_000 ? `${Math.round(n / 1000)}k` : n >= 1000 ? `${(n / 1000).toFixed(1).replace('.', ',')}k` : String(n));
const edge = (value: number | null, digits: number) => (value === null ? '∞' : value.toFixed(digits).replace('.', ','));
const parseMeters = (text: string, min: number, max: number) => {
  const value = Number(text.replace(',', '.'));
  return text.trim() !== '' && Number.isFinite(value) && value >= min && value <= max ? value : null;
};

/** Tabela pokrycia: wiersze = odległość r [m] (do 3,5 m — dalej mapa nie bierze głębi), kolumny = kąt a = θ/θ_half.
 *  fa: liczba spojrzeń tła + ile z p > 0,5; pd: spojrzenia na obiekt + odsetek wykryć. */
function Coverage({ stats, mode }: { stats: CalibrationStats; mode: 'fa' | 'pd' }) {
  const { rEdges, aEdges } = stats.coverage;
  const looks = mode === 'pd' ? stats.object?.looks ?? [] : stats.coverage.looks;
  const hits = mode === 'pd' ? stats.object?.hits ?? [] : stats.coverage.hits;
  if (!looks.length) return null;
  const level = LEVELS[mode];
  const shown = looks.slice(0, 7); // 0–3,5 m
  const aLabels = ['środek', 'pośrodku', 'brzeg'];
  return (
    <table className="cal-cov">
      <thead>
        <tr>
          <th>r [m]</th>
          {shown[0].map((_, j) => (
            <th key={j} title={`a = θ/θ_half w [${edge(aEdges[j], 2)}; ${edge(aEdges[j + 1], 2)})`}>
              {aLabels[j] ?? `a${j}`}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {shown.map((row, i) => (
          <tr key={i}>
            <th>
              {edge(rEdges[i], 1)}–{edge(rEdges[i + 1], 1)}
            </th>
            {row.map((n, j) => (
              <td
                key={j}
                className={n >= level.ok ? 'ok' : n >= level.low ? 'mid' : n > 0 ? 'low' : 'none'}
                title={`${n} spojrzeń, ${hits[i][j]} z p > 0,5 (${pct(hits[i][j], n)})`}
              >
                {n ? (mode === 'pd' ? n : thousands(n)) : '·'}
                {mode === 'pd' && n ? <i>{pct0(hits[i][j], n)}</i> : null}
                {mode === 'fa' && hits[i][j] ? <i>{hits[i][j]}</i> : null}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Totals({ stats }: { stats: CalibrationStats }) {
  const object = stats.object;
  return (
    <dl className="cal-totals">
      <div>
        <dt>cykle</dt>
        <dd>{stats.cycles}</dd>
      </div>
      <div>
        <dt>spojrzenia</dt>
        <dd>{thousands(stats.rows)}</dd>
      </div>
      {object ? (
        <div>
          <dt>komórki obiektu</dt>
          <dd>
            {object.cellHits}/{object.cellLooks} · {pct0(object.cellHits, object.cellLooks)}
          </dd>
        </div>
      ) : (
        <div>
          <dt>komórki</dt>
          <dd>{thousands(stats.cells)}</dd>
        </div>
      )}
      <div>
        <dt>{object ? 'p > 0,5 (wszystkie)' : 'p > 0,5'}</dt>
        <dd>
          {stats.hits} · {pct(stats.hits, stats.rows)}
        </dd>
      </div>
    </dl>
  );
}

/** Panel obok joysticka podczas nagrywania. */
function LivePanel({ cal }: { cal: CalibrationState | null }) {
  const stats = cal?.stats;
  const stale = cal?.active && (cal.lastCycleAgeS === null || cal.lastCycleAgeS > STALE_S);
  const withObject = cal?.scenario === 'object';
  return (
    <Panel title={cal?.active ? `Nagrywanie · ${cal.id}` : 'Nagrywanie'} flex={0}>
      {cal?.error ? <p className="cal-warn">Błąd zapisu: {cal.error}</p> : null}
      {withObject && !cal?.object ? (
        <p className="cal-warn">
          <b>Nie ruszaj robotem</b> — czekam na pierwszy cykl kamer, żeby ustalić pozycję obiektu przed Spotem.
        </p>
      ) : null}
      {withObject && cal?.object ? (
        <p className="cal-ok">
          Obiekt ustalony w cyklu {cal.object.cycle}: ({cal.object.xy[0][0].toFixed(2).replace('.', ',')};{' '}
          {cal.object.xy[0][1].toFixed(2).replace('.', ',')}) m w odom — możesz jechać.
        </p>
      ) : null}
      {stale && !(withObject && !cal?.object) ? (
        <p className="cal-warn">
          {cal?.lastCycleAgeS === null ? 'Czekam na pierwszy cykl kamer z modelem obiektu…' : `Brak cyklu kamer od ${Math.round(cal!.lastCycleAgeS!)} s.`}
        </p>
      ) : null}
      {stats ? (
        <>
          <Totals stats={stats} />
          {withObject ? (
            <>
              <Coverage stats={stats} mode="pd" />
              <p className="cal-hint">
                Obiekt w kadrze (bez zasłonięcia): liczba spojrzeń kamer i odsetek z p &gt; 0,5 przy obiekcie. Zielone ≥ {LEVELS.pd.ok}.
              </p>
            </>
          ) : (
            <>
              <Coverage stats={stats} mode="fa" />
              <p className="cal-hint">Liczba = spojrzenia kamer na komórkę, kursywa = ile z nich z p &gt; 0,5. Zielone ≥ {thousands(LEVELS.fa.ok)}.</p>
            </>
          )}
        </>
      ) : null}
    </Panel>
  );
}

const HOWTO: Record<CalibrationScenario, string[]> = {
  no_object: [
    'Jedź powoli (≤ 0,3 m/s) po całym docelowym otoczeniu; zatrzymuj się i obracaj w miejscu, żeby te same miejsca trafiały na środek i na brzeg kadru.',
    'Podjeżdżaj do ścian i mebli na 0,5–1 m i oddalaj się na ok. 3,5 m (dalej mapa nie bierze głębi).',
    'Pokaż kamerom przedmioty podobne do szukanego (kolor, kształt) — to one dają fałszywe alarmy.',
    'Zrób kilka krótszych nagrań (różne pomieszczenia, pory dnia) zamiast jednego długiego: przedział ufności liczy się bootstrapem po nagraniach.',
  ],
  object: [
    'Ustaw Spota prosto i postaw obiekt dokładnie przed nim. Zmierz taśmą odległość od przedniej ściany korpusu (kamery przednie) do środka obiektu i wpisz ją powyżej.',
    'Po starcie NIE ruszaj robotem, dopóki panel nie pokaże „Obiekt ustalony” — pozycja obiektu liczy się z pozy robota w pierwszym cyklu.',
    'Potem stacje: ok. 0,5 / 1 / 1,5 / 2 / 2,5 / 3 / 3,5 m od obiektu; na każdej powoli obróć się w miejscu (30–60 s), żeby obiekt przeszedł przez cały kadr i różne kamery.',
    'Obiektu nie ruszaj do końca nagrania. Inne ustawienie obiektu (miejsce, ułożenie, światło) = nowe nagranie.',
    'Tabela pokazuje, ile razy obiekt był w kadrze w danym koszu i jak często detektor go wykrył — uzupełniaj czerwone i puste kosze.',
  ],
};

/** Kalibracja detektora: sterowanie ręczne z szukaniem + zapis każdego spojrzenia na komórkę do CSV
 *  (backend calibration_log.py). Bez obiektu: każde p > 0,5 to fałszywy alarm (P_fa). Z obiektem
 *  przed Spotem: komórki obiektu dostają m = 1, a osobny CSV zapisuje obiekt w każdej kamerze (P_d). */
export function Calibration({ linkUp, status, onBack }: { linkUp: boolean; status: StatusInfo; onBack: () => void }) {
  const [phase, setPhase] = useState<'setup' | 'driving'>('setup');
  const [cal, setCal] = useState<CalibrationState | null>(null);
  const [files, setFiles] = useState<CalibrationFile[]>([]);
  const [references, setReferences] = useState<ReferenceImage[] | null>(null);
  const [scenario, setScenario] = useState<CalibrationScenario>('object');
  const [title, setTitle] = useState('');
  const [notes, setNotes] = useState('');
  const [ahead, setAhead] = useState('1.00');
  const [lateral, setLateral] = useState('0.00');
  const [size, setSize] = useState('0.20');
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState<'model' | 'start' | 'stop' | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    const poll = () =>
      api
        .calibrationState()
        .then((state) => alive && setCal(state))
        .catch(() => undefined);
    poll();
    const timer = setInterval(poll, POLL_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    api.listReferences().then(setReferences).catch(() => setReferences([]));
  }, []);

  const refreshFiles = () => api.calibrationFiles().then(setFiles).catch(() => undefined);
  useEffect(() => {
    refreshFiles();
  }, [phase]);

  const withObject = scenario === 'object';
  const aheadM = parseMeters(ahead, 0, 5);
  const lateralM = parseMeters(lateral, -3, 3);
  const sizeM = parseMeters(size, 0.01, 2);
  const objectOk = !withObject || (aheadM !== null && lateralM !== null && sizeM !== null);
  const masked = references?.filter((r) => r.maskUrl).length ?? 0;
  const visionOk = status.visionAvailable;
  const recording = Boolean(cal?.active);
  const canStart = !recording && busy === null && linkUp && visionOk && masked > 0 && confirmed && objectOk && !status.running;

  async function start() {
    if (!canStart) return;
    setError(null);
    try {
      setBusy('model');
      await api.buildModel(); // model z obecnych zdjęć i masek — ten, który kalibrujemy
      setBusy('start');
      setCal(
        await api.startCalibration({
          title,
          notes,
          scenario,
          ...(withObject ? { objectAheadM: aheadM!, objectLateralM: lateralM!, objectSizeM: sizeM! } : {}),
        }),
      );
      setPhase('driving');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function stopRecording() {
    setBusy('stop');
    try {
      if ((await api.calibrationState()).active) await api.stopCalibration();
      setCal(await api.calibrationState());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
      refreshFiles();
    }
  }

  // Koniec sesji sterowania (STOP albo „Wróć” po błędzie) kończy też nagranie.
  async function finishDriving() {
    await stopRecording();
    setPhase('setup');
  }

  if (phase === 'driving') {
    const markers: MapMarker[] = (cal?.object?.xy ?? []).map(([x, y]) => ({ x, y, label: 'obiekt', radiusM: OBJECT_RADIUS_M }));
    return (
      <Manual search aside={<LivePanel cal={cal} />} mapMarkers={markers} onExit={finishDriving} onFinished={finishDriving} />
    );
  }

  const last = cal?.last;
  return (
    <div className="console xp cal">
      <ConsoleBar>
        <button type="button" className="cbtn" onClick={onBack} disabled={busy !== null}>
          ‹ Wróć
        </button>
        <Chip tone={recording ? 'explore' : 'wait'} pulse={recording}>
          {recording ? 'Nagrywanie trwa' : 'Kalibracja detektora'}
        </Chip>
      </ConsoleBar>

      {!linkUp ? <Banner tone="err">Brak połączenia z serwerem</Banner> : null}
      {error ? <Banner tone="err">{error}</Banner> : null}
      {recording ? (
        <Banner tone="err">
          Nagrywanie {cal?.id} nadal trwa (np. po odświeżeniu strony).{' '}
          <button type="button" className="xp-link" onClick={stopRecording} disabled={busy === 'stop'}>
            zakończ nagrywanie
          </button>
        </Banner>
      ) : null}

      <SplitBody cols="minmax(0, 1fr) minmax(0, 1fr)">
        <Column>
          <section className="cpanel xp-panel" aria-label="Nowe nagranie">
            <span className="cpanel-ttl">Nowe nagranie</span>
            <ol className="xp-check">
              <li className={linkUp ? 'ok' : 'bad'}>Połączenie z backendem</li>
              <li className={visionOk ? 'ok' : 'bad'}>Wykrywanie obiektu (VISION=on)</li>
              <li className={masked > 0 ? 'ok' : 'bad'}>
                Zdjęcia przedmiotu z maskami: {references === null ? '…' : `${masked}/${references.length}`}
                {masked > 0 ? ' — model zostanie zbudowany z tych masek' : ' — dodaj zdjęcia na ekranie startowym'}
              </li>
              <li className={status.running ? 'bad' : 'ok'}>{status.running ? 'Trwa misja — zakończ ją' : 'Robot wolny (brak misji)'}</li>
            </ol>

            <div className="xp-kind">
              <span>Co mierzymy</span>
              <Segmented<CalibrationScenario>
                value={scenario}
                options={[
                  { value: 'object', label: 'Z obiektem (P_d)' },
                  { value: 'no_object', label: 'Bez obiektu (P_fa)' },
                ]}
                onChange={(value) => {
                  setScenario(value);
                  setConfirmed(false);
                }}
              />
            </div>

            <label className="xp-field">
              Tytuł
              <input
                value={title}
                maxLength={120}
                placeholder={withObject ? 'np. Pd, sala 102, obiekt 1,00 m przed Spotem' : 'np. Sala 102, bez obiektu, światło dzienne'}
                onChange={(e) => setTitle(e.target.value)}
              />
            </label>

            {withObject ? (
              <div className="xp-grid">
                <label>
                  Przód Spota → środek obiektu [m]
                  <input inputMode="decimal" value={ahead} aria-invalid={aheadM === null} onChange={(e) => setAhead(e.target.value)} />
                </label>
                <label>
                  W bok [m] (+ = w lewo)
                  <input inputMode="decimal" value={lateral} aria-invalid={lateralM === null} onChange={(e) => setLateral(e.target.value)} />
                </label>
                <label>
                  Rozmiar obiektu [m]
                  <input inputMode="decimal" value={size} aria-invalid={sizeM === null} onChange={(e) => setSize(e.target.value)} />
                </label>
              </div>
            ) : null}

            <label className="xp-field">
              Notatki ({withObject ? 'obiekt, ułożenie, oświetlenie' : 'otoczenie, oświetlenie, przedmioty mylące'})
              <textarea value={notes} maxLength={2000} rows={3} onChange={(e) => setNotes(e.target.value)} />
            </label>
            <label className="xp-inline cal-confirm">
              <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
              {withObject ? (
                <span>
                  Obiekt stoi <b>dokładnie przed Spotem</b> w zmierzonej odległości, a robot nie ruszy się, dopóki aplikacja nie ustali pozycji
                  obiektu
                </span>
              ) : (
                <span>
                  Szukanego przedmiotu <b>nie ma</b> w otoczeniu — każda komórka dostaje m = 0
                </span>
              )}
            </label>
            <button type="button" className="cbtn cbtn-primary xp-start" disabled={!canStart} onClick={start}>
              {busy === 'model' ? 'Budowanie modelu z masek…' : busy === 'start' ? 'Start…' : 'Zbuduj model, nagrywaj i steruj Spotem'}
            </button>
          </section>

          {files.length ? (
            <section className="cpanel xp-panel" aria-label="Zapisane nagrania">
              <span className="cpanel-ttl">Zapisane nagrania (backend/logs/calibration)</span>
              <ul className="xp-files cal-files">
                {files.map((file) => {
                  const csv = api.calibrationFileUrl(file.id, 'csv');
                  const objectCsv = file.hasObjectCsv ? api.calibrationFileUrl(file.id, 'object') : null;
                  const json = api.calibrationFileUrl(file.id, 'json');
                  const object = file.object;
                  const objectLooks = object ? object.looks.flat().reduce((a, b) => a + b, 0) : 0;
                  const objectHits = object ? object.hits.flat().reduce((a, b) => a + b, 0) : 0;
                  return (
                    <li key={file.id}>
                      <div>
                        <b>{file.title || 'Bez tytułu'}</b>
                        <span>
                          {file.id} · {file.scenario === 'no_object' ? 'bez obiektu' : 'z obiektem'} ·{' '}
                          {file.rows === null
                            ? 'niezamknięte'
                            : object
                              ? `${file.cycles} cykli, obiekt w kadrze ${objectLooks}×, wykryty ${pct0(objectHits, objectLooks)}`
                              : `${thousands(file.rows)} spojrzeń, ${file.cycles} cykli, p > 0,5: ${pct(file.hits ?? 0, file.rows)}`}{' '}
                          · {file.sizeKb >= 1024 ? `${(file.sizeKb / 1024).toFixed(1).replace('.', ',')} MB` : `${file.sizeKb} kB`}
                        </span>
                      </div>
                      {csv ? (
                        <a className="xp-link" href={csv} download>
                          CSV
                        </a>
                      ) : null}
                      {objectCsv ? (
                        <a className="xp-link" href={objectCsv} download>
                          obiekt
                        </a>
                      ) : null}
                      {json ? (
                        <a className="xp-link" href={json} download>
                          JSON
                        </a>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </section>
          ) : null}
        </Column>

        <Column>
          {last ? (
            <Panel title={`Ostatnie nagranie · ${last.title || last.id}`} flex={0}>
              <Totals stats={last} />
              <Coverage stats={last} mode={last.object ? 'pd' : 'fa'} />
              <p className="cal-hint">Czas ~{formatDuration(last.cycles * 1000)} przy 1 cyklu/s. Puste i czerwone kosze uzupełnij w kolejnym nagraniu.</p>
            </Panel>
          ) : null}
          <Panel title={withObject ? 'Jak nagrywać · P_d' : 'Jak nagrywać · P_fa'} flex={0}>
            <ul className="cal-howto">
              {HOWTO[scenario].map((line) => (
                <li key={line}>{line}</li>
              ))}
              <li>Model obiektu (maski) musi być ten sam co w misjach — inaczej kalibrujesz inny detektor.</li>
            </ul>
          </Panel>
        </Column>
      </SplitBody>
    </div>
  );
}
