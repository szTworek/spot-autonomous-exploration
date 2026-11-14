import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';

import { useLiveFrame, usePolledImage } from './LiveImage';
import { CAMERAS } from './ui';
import type { CameraSource } from '../api/types';

/** Podgląd jednej kamery na żywo (kolejne klatki z backendu, useLiveFrame). Bez obrazu — mock, kamera
 *  niesprawna albo podgląd jeszcze nie wystartował — pokazuje placeholder i co kilka sekund próbuje ponownie.
 *  src: zamiast podglądu na żywo konkretny obraz (np. zrzut z końca misji); null = placeholder.
 *  Backend wysyła wszystkie obrazy już w pionie (tak, jak widzi je model prawdopodobieństwa). */
export function CameraFeed({
  source,
  label,
  active,
  blind = false,
  main = false,
  src,
  highlight = false,
  onSelect,
}: {
  source: CameraSource;
  label: string;
  active: boolean;
  blind?: boolean;
  main?: boolean;
  src?: string | null;
  highlight?: boolean;
  onSelect?: () => void;
}) {
  const live = src === undefined;
  const frame = useLiveFrame(live && active && !blind ? source : null);
  // Zepsuty obraz z `src` (np. zrzut, którego już nie ma) — placeholder do zmiany adresu.
  const [brokenSrc, setBrokenSrc] = useState<string | null>(null);

  const url = live ? frame : src && src !== brokenSrc ? src : null;
  const className = `feed ${main ? 'feed-main' : 'feed-thumb'} ${url ? '' : 'feed-ph'} ${highlight ? 'feed-hl' : ''}`;

  const content = (
    <>
      {url ? (
        <img
          src={url}
          alt=""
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
 *  probabilityUrl (misja z wykrywaniem): przełącznik na ostatnie zdjęcie z mapą cieplną prawdopodobieństwa,
 *  odświeżane co sekundę; null = mock (placeholder). probabilitySrc: gotowy obraz prawdopodobieństwa (zrzut). */
export function CameraDialog({
  source,
  label,
  active = true,
  blind = false,
  src,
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
              Prawdopodobieństwo
            </button>
          </div>
        ) : null}
        <div className="cam-dialog-view">
          {layer === 'prob' ? (
            <CameraFeed
              key="prob"
              source={source}
              label={probabilitySrc !== undefined || probability ? `${label} · prawdopodobieństwo` : `${label} · prawdopodobieństwo — czekam na dane`}
              active
              src={probability}
              main
            />
          ) : (
            <CameraFeed key="photo" source={source} label={label} active={active} blind={blind} src={src} main />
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
