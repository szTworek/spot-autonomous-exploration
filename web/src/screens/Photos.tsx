import { useCallback, useEffect, useState } from 'react';

import { api } from '../api';
import type { ReferenceImage } from '../api/types';
import { Bar, MaskedImage, Spinner } from '../components/ui';

type Busy = 'upload' | 'propose' | 'prepare' | null;

/** Zdjęcia przedmiotu -> maski -> model. Potem misja (`onReady` ją startuje) albo tryb manualny z szukaniem. */
export function Photos({
  startLabel = 'Szukaj obiektu',
  onBack,
  onEdit,
  onReady,
}: {
  startLabel?: string;
  onBack: () => void;
  onEdit: (ref: ReferenceImage) => void;
  /** Model przedmiotu zbudowany — dalszy krok (błąd wraca na ten ekran). */
  onReady: () => Promise<void>;
}) {
  const [refs, setRefs] = useState<ReferenceImage[]>([]);
  const [busy, setBusy] = useState<Busy>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const list = await api.listReferences();
    setRefs(list);
    return list;
  }, []);

  const proposeIfNeeded = useCallback(
    async (list: ReferenceImage[]) => {
      if (list.length < 2 || list.every((r) => r.maskUrl)) return;
      setBusy('propose');
      try {
        await api.proposeMasks();
        await refresh();
      } finally {
        setBusy(null);
      }
    },
    [refresh],
  );

  useEffect(() => {
    refresh()
      .then(proposeIfNeeded)
      .catch((e: Error) => setError(e.message));
  }, [refresh, proposeIfNeeded]);

  async function add(files: FileList | null) {
    if (!files || files.length === 0) return;
    setError(null);
    setBusy('upload');
    try {
      await api.uploadReferences(Array.from(files));
      const list = await refresh();
      await proposeIfNeeded(list);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function remove(name: string) {
    setError(null);
    try {
      await api.deleteReference(name);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function search() {
    setError(null);
    setBusy('prepare');
    try {
      await api.buildModel();
      await onReady();
    } catch (e) {
      setError((e as Error).message);
      setBusy(null);
    }
  }

  const withMask = refs.filter((r) => r.maskUrl).length;
  const locked = busy !== null;

  return (
    <div className="screen">
      <Bar title="Zdjęcia obiektu" onBack={locked ? undefined : onBack} />
      <div className="body">
        <div className="count">
          <span className="label">Zdjęcia</span>
          <span className="n">{refs.length}</span>
        </div>
        <div className={`thumbs ${busy === 'prepare' ? 'dim' : ''}`}>
          {refs.map((ref) => (
            <div key={ref.name} className="thumb">
              <button type="button" className="thumb-open" onClick={() => onEdit(ref)} disabled={locked} aria-label={`Maska: ${ref.name}`}>
                <MaskedImage imageUrl={ref.imageUrl} maskUrl={ref.maskUrl} fit="cover" />
              </button>
              {!ref.maskUrl && busy === 'propose' ? (
                <span className="thumb-busy">
                  <Spinner />
                </span>
              ) : null}
              {locked ? null : (
                <button type="button" className="x" onClick={() => remove(ref.name)} aria-label="Usuń zdjęcie">
                  ✕
                </button>
              )}
            </div>
          ))}
          {locked ? null : (
            <label className="thumb add">
              <input id="photo-input" type="file" accept="image/*" multiple hidden onChange={(e) => { add(e.target.files); e.target.value = ''; }} />
              <span>
                <b>+</b>Dodaj
              </span>
            </label>
          )}
          {busy === 'upload' ? (
            <div className="thumb add">
              <Spinner />
            </div>
          ) : null}
        </div>
        {error ? <p className="error">{error}</p> : null}
      </div>
      <footer className="foot">
        <button type="button" className="btn btn-primary" disabled={locked || withMask < 2} onClick={search}>
          {busy === 'prepare' ? <Spinner /> : null}
          {busy === 'prepare' ? 'Przygotowanie modelu' : startLabel}
        </button>
      </footer>
    </div>
  );
}
