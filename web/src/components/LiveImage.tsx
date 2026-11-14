import { useEffect, useState } from 'react';

import { Placeholder } from './ui';

/** Adres obrazu z backendu odświeżany co `intervalMs` (np. mapa P(obiekt), zdjęcie z nakładką).
 *  Zwraca adres dopiero wczytanej klatki, więc podmiana nie miga. null = jeszcze nic (mock albo brak
 *  danych — backend odpowiada 409 przed pierwszym cyklem kamer). intervalMs = 0: wczytaj raz. */
export function usePolledImage(url: string | null, intervalMs = 1500): string | null {
  const [src, setSrc] = useState<string | null>(null);

  useEffect(() => {
    setSrc(null);
    if (!url) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const load = () => {
      const next = `${url}${url.includes('?') ? '&' : '?'}t=${Date.now()}`;
      const img = new Image();
      img.onload = () => {
        if (cancelled) return;
        setSrc(next);
        if (intervalMs > 0) timer = setTimeout(load, intervalMs);
      };
      img.onerror = () => {
        if (cancelled) return;
        if (intervalMs > 0) timer = setTimeout(load, Math.max(intervalMs, 2000));
      };
      img.src = next;
    };
    load();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [url, intervalMs]);

  return src;
}

/** Obraz z usePolledImage; bez obrazu placeholder z `label`. */
export function LiveImage({
  url,
  label,
  intervalMs = 1500,
  className = '',
  alt = '',
}: {
  url: string | null;
  label: string;
  intervalMs?: number;
  className?: string;
  alt?: string;
}) {
  const src = usePolledImage(url, intervalMs);
  if (!src) return <Placeholder label={label} className={className} />;
  return (
    <div className={`live-img ${className}`}>
      <img src={src} alt={alt} />
    </div>
  );
}

/** Czy pasuje media query (np. układ desktopowy) — reaguje na zmianę rozmiaru okna. */
export function useMedia(query: string): boolean {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const list = window.matchMedia(query);
    const onChange = () => setMatches(list.matches);
    onChange();
    list.addEventListener('change', onChange);
    return () => list.removeEventListener('change', onChange);
  }, [query]);
  return matches;
}
