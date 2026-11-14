import { useEffect, useState } from 'react';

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
 *  pokazuje placeholder i co kilka sekund próbuje ponownie. */
export function CameraFeed({
  source,
  label,
  active,
  blind = false,
  main = false,
  onSelect,
}: {
  source: CameraSource;
  label: string;
  active: boolean;
  blind?: boolean;
  main?: boolean;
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

  const url = active && !blind ? api.cameraUrl(source) : null;
  const rotation = ROTATION[source];
  const sideways = Math.abs(rotation - 90) < 45;
  const className = `feed ${main ? 'feed-main' : 'feed-thumb'} ${url && !failed ? '' : 'feed-ph'}`;

  const content = (
    <>
      {url && !failed ? (
        <img
          src={`${url}?r=${attempt}`}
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
