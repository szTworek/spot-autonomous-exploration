import { useEffect, useState } from 'react';

/**
 * Licznik rosnący co `intervalMs`, dopóki `enabled` — do odświeżania obrazków z backendu
 * (dokleja się go do URL-a). Po wyłączeniu zostaje ostatnia wartość, więc ostatni obraz zostaje.
 */
export function usePolling(enabled: boolean, intervalMs: number): number {
  const [tick, setTick] = useState(0);

  useEffect(() => {
    if (!enabled) {
      return;
    }
    setTick((value) => value + 1);
    const id = setInterval(() => setTick((value) => value + 1), intervalMs);
    return () => clearInterval(id);
  }, [enabled, intervalMs]);

  return tick;
}
