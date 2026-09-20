import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';

import type { MissionMode, TargetPhoto } from '@/types/mission';

type MissionContextValue = {
  mode: MissionMode;
  targetPhoto: TargetPhoto | null;
  /** Tryb "find-object" wymaga zdjęcia celu — bez niego nie da się wystartować misji. */
  canStart: boolean;
  selectMode: (mode: MissionMode) => void;
  setTargetPhoto: (photo: TargetPhoto | null) => void;
};

const MissionContext = createContext<MissionContextValue | null>(null);

export function MissionProvider({ children }: { children: ReactNode }) {
  const [mode, setMode] = useState<MissionMode>('explore');
  const [targetPhoto, setTargetPhoto] = useState<TargetPhoto | null>(null);

  const selectMode = useCallback((next: MissionMode) => {
    setMode(next);
    if (next === 'explore') {
      // Zdjęcie dotyczy wyłącznie trybu "znajdź obiekt" — porzucamy je przy powrocie do eksploracji.
      setTargetPhoto(null);
    }
  }, []);

  const value = useMemo<MissionContextValue>(
    () => ({
      mode,
      targetPhoto,
      canStart: mode === 'explore' || targetPhoto !== null,
      selectMode,
      setTargetPhoto,
    }),
    [mode, targetPhoto, selectMode]
  );

  return <MissionContext.Provider value={value}>{children}</MissionContext.Provider>;
}

export function useMission(): MissionContextValue {
  const context = useContext(MissionContext);
  if (context === null) {
    throw new Error('useMission musi być użyty wewnątrz <MissionProvider>.');
  }
  return context;
}
