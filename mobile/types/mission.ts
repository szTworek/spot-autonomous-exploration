/** Tryb misji wybierany na ekranie startowym. */
export type MissionMode = 'explore' | 'find-object';

/** Zdjęcie przedmiotu, którego Spot ma szukać (tryb "find-object"). */
export type TargetPhoto = {
  uri: string;
  fileName: string;
  /** Rozmiar w bajtach; null gdy platforma go nie podaje (np. część przeglądarek). */
  fileSize: number | null;
  width: number;
  height: number;
};

export const MISSION_MODE_LABELS: Record<MissionMode, string> = {
  explore: 'Eksploracja terenu',
  'find-object': 'Znajdź obiekt',
};
