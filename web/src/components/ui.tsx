import { useEffect, useRef, useState, type ReactNode } from 'react';

import { api } from '../api';
import type { CameraSource } from '../api/types';
import { loadImage } from '../lib/segment';

export function Bar({ title, onBack, children }: { title?: ReactNode; onBack?: () => void; children?: ReactNode }) {
  return (
    <header className="bar">
      {onBack ? (
        <button type="button" className="back" onClick={onBack} aria-label="Wróć">
          ‹
        </button>
      ) : null}
      {title ? <h1 className="bar-title">{title}</h1> : null}
      {children}
    </header>
  );
}

export function Spinner() {
  return <span className="spinner" aria-hidden="true" />;
}

export function Placeholder({ label, className = '' }: { label: string; className?: string }) {
  return <div className={`ph ${className}`}>{label}</div>;
}

export const CAMERAS: { source: CameraSource; label: string }[] = [
  { source: 'frontleft', label: 'Przód L' },
  { source: 'frontright', label: 'Przód P' },
  { source: 'left', label: 'Lewa' },
  { source: 'right', label: 'Prawa' },
  { source: 'back', label: 'Tył' },
];

const CAMERA_RETRY_MS = 3000;

/** Podgląd kamer: w prod MJPEG z backendu, w mocku placeholdery. Kamera bez obrazu (jeszcze nie
 *  wystartowała, niesprawna) pokazuje placeholder i jest odpytywana ponownie co kilka sekund.
 *  onSelect: kliknięcie kafelka (np. powiększenie w oknie dialogowym). */
export function CameraTiles({
  active,
  blind = [],
  onSelect,
}: {
  active: boolean;
  blind?: string[];
  onSelect?: (source: CameraSource) => void;
}) {
  const [attempt, setAttempt] = useState<Record<string, number>>({});
  const [failed, setFailed] = useState<Record<string, boolean>>({});
  const timers = useRef<ReturnType<typeof setTimeout>[]>([]);

  useEffect(() => () => timers.current.forEach(clearTimeout), []);

  function onError(source: string) {
    setFailed((f) => ({ ...f, [source]: true }));
    timers.current.push(
      setTimeout(() => {
        setFailed((f) => ({ ...f, [source]: false }));
        setAttempt((a) => ({ ...a, [source]: (a[source] ?? 0) + 1 }));
      }, CAMERA_RETRY_MS),
    );
  }

  return (
    <div className="cams">
      {CAMERAS.map(({ source, label }) => {
        const base = active && !blind.includes(source) ? api.cameraUrl(source) : null;
        const tile = !base ? (
          <Placeholder label={label} className="cam-ph" />
        ) : (
          <figure className="cam">
            {failed[source] ? null : <img src={`${base}?r=${attempt[source] ?? 0}`} alt="" onError={() => onError(source)} />}
            <figcaption>{label}</figcaption>
          </figure>
        );
        if (!onSelect) return <div key={source}>{tile}</div>;
        return (
          <button
            key={source}
            type="button"
            className="cam-open"
            onClick={() => onSelect(source)}
            aria-label={`Powiększ kamerę ${label}`}
          >
            {tile}
          </button>
        );
      })}
    </div>
  );
}

/** Zdjęcie z nałożoną maską (biały w PNG maski = obiekt, rysowany na niebiesko). */
export function MaskedImage({
  imageUrl,
  maskUrl,
  fit,
  canvasRef,
  points,
}: {
  imageUrl: string;
  maskUrl: string | null;
  fit: 'cover' | 'contain';
  canvasRef?: React.RefObject<HTMLCanvasElement>;
  points?: [number, number, number][];
}) {
  const ownRef = useRef<HTMLCanvasElement>(null);
  const ref = canvasRef ?? ownRef;

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const img = await loadImage(imageUrl).catch(() => null);
      if (cancelled || !img || !ref.current) return;
      const canvas = ref.current;
      const maxSide = fit === 'cover' ? 360 : 1400;
      const scale = Math.min(1, maxSide / Math.max(img.naturalWidth, img.naturalHeight));
      canvas.width = Math.round(img.naturalWidth * scale);
      canvas.height = Math.round(img.naturalHeight * scale);
      canvas.dataset.scale = String(scale);
      const g = canvas.getContext('2d')!;
      g.drawImage(img, 0, 0, canvas.width, canvas.height);
      if (maskUrl) {
        const mask = await loadImage(maskUrl).catch(() => null);
        if (cancelled || !mask) return;
        const off = document.createElement('canvas');
        off.width = canvas.width;
        off.height = canvas.height;
        const o = off.getContext('2d', { willReadFrequently: true })!;
        o.drawImage(mask, 0, 0, off.width, off.height);
        const data = o.getImageData(0, 0, off.width, off.height);
        for (let i = 0; i < data.data.length; i += 4) {
          const on = data.data[i] > 127;
          data.data[i] = 31;
          data.data[i + 1] = 95;
          data.data[i + 2] = 209;
          data.data[i + 3] = on ? 120 : 0;
        }
        o.putImageData(data, 0, 0);
        g.drawImage(off, 0, 0);
      }
      for (const [x, y, label] of points ?? []) {
        const r = Math.max(6, canvas.width / 55);
        g.fillStyle = label === 1 ? '#18a058' : '#d2342b';
        g.strokeStyle = '#fff';
        g.lineWidth = r / 2.5;
        g.beginPath();
        g.arc(x * scale, y * scale, r, 0, Math.PI * 2);
        g.fill();
        g.stroke();
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [imageUrl, maskUrl, fit, ref, points]);

  return <canvas ref={ref} className={`masked masked-${fit}`} />;
}

export function ConfirmSheet({
  title,
  confirmLabel,
  onConfirm,
  onCancel,
}: {
  title: string;
  confirmLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <div className="scrim" onClick={onCancel}>
      <div className="sheet" role="dialog" aria-modal="true" onClick={(e) => e.stopPropagation()}>
        <h2>{title}</h2>
        <button type="button" className="btn btn-stop" onClick={onConfirm}>
          {confirmLabel}
        </button>
        <button type="button" className="btn btn-ghost" onClick={onCancel}>
          Anuluj
        </button>
      </div>
    </div>
  );
}
