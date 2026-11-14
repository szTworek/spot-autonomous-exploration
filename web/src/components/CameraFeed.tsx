import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';

import { api } from '../api';
import type { CameraSource } from '../api/types';

/** Obrót obrazu do pionu (jak ROTATION_ANGLE w przykładach Spot SDK: przednie kamery są zamontowane
 *  bokiem, prawa do góry nogami). Wartości w stopniach zgodnie z ruchem wskazówek zegara. */
const ROTATION: Record<CameraSource, number> = {
  frontleft: 78,
  frontright: 102,
  left: 0,
  right: 180,
  back: 0,
};

const RETRY_MS = 3000;

/** Podgląd jednej kamery (MJPEG). Bez obrazu — mock, kamera niesprawna albo jeszcze nie wystartowała —
 *  pokazuje placeholder i co kilka sekund próbuje ponownie.
 *  src: zamiast podglądu na żywo konkretny obraz (np. zrzut z końca misji); null = placeholder.
 *  upright: obraz już jest w pionie (zdjęcia z mocka) — bez obracania. */
export function CameraFeed({
  source,
  label,
  active,
  blind = false,
  main = false,
  src,
  upright = false,
  highlight = false,
  onSelect,
}: {
  source: CameraSource;
  label: string;
  active: boolean;
  blind?: boolean;
  main?: boolean;
  src?: string | null;
  upright?: boolean;
  highlight?: boolean;
  onSelect?: () => void;
}) {
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!failed) return;
    const timer = setTimeout(() => {
      setFailed(false);
      setAttempt((a) => a + 1);
    }, RETRY_MS);
    return () => clearTimeout(timer);
  }, [failed]);

  const live = src === undefined;
  const url = live ? (active && !blind ? api.cameraUrl(source) : null) : src;
  const rotation = upright ? 0 : ROTATION[source];
  const sideways = Math.abs(rotation - 90) < 45;
  const className = `feed ${main ? 'feed-main' : 'feed-thumb'} ${url && !failed ? '' : 'feed-ph'} ${highlight ? 'feed-hl' : ''}`;

  const content = (
    <>
      {url && !failed ? (
        <img
          src={live ? `${url}?r=${attempt}` : url}
          alt=""
          className={sideways ? 'sideways' : ''}
          style={{ transform: `translate(-50%, -50%) rotate(${rotation}deg)` }}
          onError={() => setFailed(true)}
        />
      ) : (
        <span className="feed-ph-label">{blind ? `${label} · niesprawna` : label}</span>
      )}
      <span className="feed-cap">{label}</span>
    </>
  );

  if (!onSelect) return <figure className={className}>{content}</figure>;
  return (
    <button type="button" className={className} onClick={onSelect} aria-label={`Pokaż kamerę ${label} na dużym ekranie`}>
      {content}
    </button>
  );
}

/** Kamera powiększona w oknie dialogowym (zamykanie: tło, ✕, Esc). */
export function CameraDialog({
  source,
  label,
  active = true,
  blind = false,
  src,
  upright,
  onClose,
}: {
  source: CameraSource;
  label: string;
  active?: boolean;
  blind?: boolean;
  src?: string | null;
  upright?: boolean;
  onClose: () => void;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return createPortal(
    <div className="scrim scrim-center" onClick={onClose}>
      <div className="cam-dialog" role="dialog" aria-modal="true" aria-label={`Kamera ${label}`} onClick={(e) => e.stopPropagation()}>
        <header>
          <h2>{label}</h2>
          <button type="button" className="back" onClick={onClose} aria-label="Zamknij" autoFocus>
            ✕
          </button>
        </header>
        <div className="cam-dialog-view">
          <CameraFeed source={source} label={label} active={active} blind={blind} src={src} upright={upright} main />
        </div>
      </div>
    </div>,
    document.body,
  );
}
