import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';

import { api } from '../api';
import { useLiveFrame, usePolledImage } from './LiveImage';
import { CAMERAS } from './ui';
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

/** Podgląd jednej kamery na żywo (kolejne klatki z backendu, useLiveFrame). Bez obrazu — mock, kamera
 *  niesprawna albo podgląd jeszcze nie wystartował — pokazuje placeholder i co kilka sekund próbuje ponownie.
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
  const live = src === undefined;
  const frame = useLiveFrame(live && active && !blind ? api.cameraUrl(source) : null);
  // Zepsuty obraz z `src` (np. zrzut, którego już nie ma) — placeholder do zmiany adresu.
  const [brokenSrc, setBrokenSrc] = useState<string | null>(null);

  const url = live ? frame : src && src !== brokenSrc ? src : null;
  const rotation = upright ? 0 : ROTATION[source];
  const sideways = Math.abs(rotation - 90) < 45;
  const className = `feed ${main ? 'feed-main' : 'feed-thumb'} ${url ? '' : 'feed-ph'} ${highlight ? 'feed-hl' : ''}`;

  const content = (
    <>
      {url ? (
        <img
          src={url}
          alt=""
          className={sideways ? 'sideways' : ''}
          style={{ transform: `translate(-50%, -50%) rotate(${rotation}deg)` }}
          onError={live ? undefined : () => setBrokenSrc(url)}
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

/** Kamera powiększona w oknie dialogowym (zamykanie: tło, ✕, Esc).
 *  probabilityUrl (misja z wykrywaniem): przełącznik na ostatnie zdjęcie z mapą cieplną P(obiekt),
 *  odświeżane co sekundę; null = mock (placeholder). probabilitySrc: gotowy obraz P(obiekt) (zrzut). */
export function CameraDialog({
  source,
  label,
  active = true,
  blind = false,
  src,
  upright,
  probabilityUrl,
  probabilitySrc,
  initialLayer = 'photo',
  onClose,
}: {
  source: CameraSource;
  label: string;
  active?: boolean;
  blind?: boolean;
  src?: string | null;
  upright?: boolean;
  probabilityUrl?: string | null;
  probabilitySrc?: string | null;
  initialLayer?: 'photo' | 'prob';
  onClose: () => void;
}) {
  const hasProbability = probabilityUrl !== undefined || probabilitySrc !== undefined;
  const [layer, setLayer] = useState<'photo' | 'prob'>(hasProbability ? initialLayer : 'photo');
  const polled = usePolledImage(layer === 'prob' && probabilityUrl ? probabilityUrl : null, 1000);
  const probability = probabilitySrc !== undefined ? probabilitySrc : polled;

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
        {hasProbability ? (
          <div className="seg cam-dialog-seg">
            <button type="button" className={layer === 'photo' ? 'on' : ''} onClick={() => setLayer('photo')}>
              Obraz
            </button>
            <button type="button" className={layer === 'prob' ? 'on' : ''} onClick={() => setLayer('prob')}>
              P(obiekt)
            </button>
          </div>
        ) : null}
        <div className="cam-dialog-view">
          {layer === 'prob' ? (
            <CameraFeed
              key="prob"
              source={source}
              label={probabilitySrc !== undefined || probability ? `${label} · P(obiekt)` : `${label} · P(obiekt) — czekam na dane`}
              active
              src={probability}
              upright={upright}
              main
            />
          ) : (
            <CameraFeed key="photo" source={source} label={label} active={active} blind={blind} src={src} upright={upright} main />
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}

/** Kafelki wszystkich kamer (ekran misji): obraz na żywo w pionie; onSelect = powiększenie. */
export function CameraTiles({
  active,
  blind = [],
  onSelect,
}: {
  active: boolean;
  blind?: string[];
  onSelect?: (source: CameraSource) => void;
}) {
  return (
    <div className="cams">
      {CAMERAS.map(({ source, label }) => (
        <CameraFeed
          key={source}
          source={source}
          label={label}
          active={active}
          blind={blind.includes(source)}
          onSelect={onSelect ? () => onSelect(source) : undefined}
        />
      ))}
    </div>
  );
}
