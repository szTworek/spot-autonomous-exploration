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

const FRAME_RETRY_MS = 3000;

/** Podgląd kamery na żywo: kolejne klatki JPEG z backendu (`url` = .../frame.jpg), co ~periodMs.
 *  Krótkie zapytania zamiast strumienia MJPEG — strumień trzymałby na stałe jedno z 6 połączeń
 *  HTTP/1.1 do serwera i przy 5 kamerach na ekranie zagłodziłby inne obrazy (P(obiekt), mapa).
 *  Zwraca adres blob ostatniej klatki; null = brak podglądu (backend 404 — ponawia co 3 s). */
export function useLiveFrame(url: string | null, periodMs = 150): string | null {
  const [src, setSrc] = useState<string | null>(null);

  useEffect(() => {
    setSrc(null);
    if (!url) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let seq: string | null = null;
    // Adres wyświetlanej klatki i poprzedniej (zwalniana dopiero przy następnej — <img> mógł jej
    // jeszcze nie podmienić).
    const shown: string[] = [];
    const controller = new AbortController();

    const show = (blob: Blob) => {
      shown.push(URL.createObjectURL(blob));
      while (shown.length > 2) URL.revokeObjectURL(shown.shift()!);
      setSrc(shown[shown.length - 1]);
    };

    const tick = async () => {
      let delay = periodMs;
      try {
        const query = seq ? `${url.includes('?') ? '&' : '?'}after=${seq}` : '';
        const response = await fetch(url + query, { cache: 'no-store', signal: controller.signal });
        if (response.status === 200) {
          seq = response.headers.get('X-Frame-Seq');
          const blob = await response.blob();
          if (cancelled) return;
          show(blob);
        } else if (response.status !== 204) {
          // Brak podglądu (sesja jeszcze nie wystartowała albo już się skończyła) — bez starej klatki.
          seq = null;
          setSrc(null);
          delay = FRAME_RETRY_MS;
        }
      } catch {
        if (cancelled) return;
        delay = FRAME_RETRY_MS;
      }
      if (!cancelled) timer = setTimeout(tick, delay);
    };
    tick();

    return () => {
      cancelled = true;
      controller.abort();
      if (timer) clearTimeout(timer);
      shown.forEach((u) => URL.revokeObjectURL(u));
    };
  }, [url, periodMs]);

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
