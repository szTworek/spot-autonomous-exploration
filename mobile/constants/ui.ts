/** Paleta interfejsu misji — zgodna z kolorami mapy w lib/decode-snapshot.ts. */
export const UI = {
  background: '#111827',
  surface: '#1b2433',
  surfaceRaised: '#232e40',
  border: '#2f3b4f',
  divider: '#212c3d',

  text: '#f1f5f9',
  textMuted: '#94a3b8',
  textFaint: '#64748b',
  textDisabled: '#4b5563',

  start: '#16a34a',
  stop: '#dc2626',
  disabledFill: '#1f2937',

  // Tryb "eksploracja terenu"
  exploreBg: '#14311f',
  exploreBorder: '#1f5133',
  exploreText: '#86efac',
  exploreAccent: '#4ade80',

  // Tryb "znajdź obiekt" — fuksja z markera robota na mapie
  findBg: '#3b1347',
  findBorder: '#6b2a7d',
  findPanelBg: '#1a1526',
  findText: '#f0abfc',
  findAccent: '#e879f9',
  findBody: '#d8b4e8',

  mock: '#f59e0b',
  danger: '#fca5a5',
  dangerBg: '#1e1618',
  dangerBorder: '#3f2a2a',

  mapUnknown: '#61616b',
} as const;

export const MONO = 'monospace';
