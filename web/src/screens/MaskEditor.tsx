import { useRef, useState } from 'react';

import { api } from '../api';
import type { MaskPoint, ReferenceImage } from '../api/types';
import { Bar, MaskedImage, Spinner } from '../components/ui';

/** Edytor maski jak w panelu /debug: punkty obiektu i tła -> SAM -> podgląd -> zapis. */
export function MaskEditor({ reference, onClose }: { reference: ReferenceImage; onClose: () => void }) {
  const [label, setLabel] = useState<0 | 1>(1);
  const [points, setPoints] = useState<MaskPoint[]>([]);
  const [maskUrl, setMaskUrl] = useState<string | null>(reference.maskUrl);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const requestId = useRef(0);

  async function update(next: MaskPoint[]) {
    setPoints(next);
    setError(null);
    if (next.length === 0) {
      setMaskUrl(null);
      return;
    }
    const id = ++requestId.current;
    try {
      const url = await api.segment(reference.name, next);
      if (id === requestId.current) setMaskUrl(url);
    } catch (e) {
      if (id === requestId.current) setError((e as Error).message);
    }
  }

  function addPoint(event: { clientX: number; clientY: number }, pointLabel: 0 | 1) {
    const canvas = canvasRef.current;
    if (!canvas || !canvas.width) return;
    const rect = canvas.getBoundingClientRect();
    // canvas ma object-fit: contain — liczymy pozycję w narysowanym obrazie
    const fit = Math.min(rect.width / canvas.width, rect.height / canvas.height);
    const offX = (rect.width - canvas.width * fit) / 2;
    const offY = (rect.height - canvas.height * fit) / 2;
    const cx = (event.clientX - rect.left - offX) / fit;
    const cy = (event.clientY - rect.top - offY) / fit;
    if (cx < 0 || cy < 0 || cx > canvas.width || cy > canvas.height) return;
    const scale = Number(canvas.dataset.scale || 1);
    update([...points, [Math.round(cx / scale), Math.round(cy / scale), pointLabel]]);
  }

  async function save(empty: boolean) {
    if (!empty && points.length === 0) {
      onClose();
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.saveMask(reference.name, points, empty);
      onClose();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <div className="screen">
      <Bar title="Maska" onBack={busy ? undefined : onClose} />
      <div className="body editor-body">
        <div className="seg" role="tablist">
          <button type="button" className={label === 1 ? 'on' : ''} onClick={() => setLabel(1)}>
            Obiekt
          </button>
          <button type="button" className={label === 0 ? 'on' : ''} onClick={() => setLabel(0)}>
            Tło
          </button>
        </div>
        <div className="editor-img">
          <MaskedImage imageUrl={reference.imageUrl} maskUrl={maskUrl} fit="contain" canvasRef={canvasRef} points={points} />
          <div
            className="editor-hit"
            onClick={(e) => addPoint(e, label)}
            onContextMenu={(e) => {
              e.preventDefault();
              addPoint(e, 0);
            }}
          />
        </div>
        <div className="tools">
          <button type="button" className="btn btn-ghost" disabled={busy || points.length === 0} onClick={() => update(points.slice(0, -1))}>
            Cofnij
          </button>
          <button type="button" className="btn btn-ghost" disabled={busy || points.length === 0} onClick={() => update([])}>
            Wyczyść
          </button>
        </div>
        {error ? <p className="error">{error}</p> : null}
      </div>
      <footer className="foot">
        <button type="button" className="btn btn-primary" disabled={busy} onClick={() => save(false)}>
          {busy ? <Spinner /> : null}
          Zapisz
        </button>
        <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => save(true)}>
          Brak obiektu
        </button>
      </footer>
    </div>
  );
}
