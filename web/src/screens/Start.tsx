import { useState } from 'react';

import { Bar } from '../components/ui';

export function Start({
  hostname,
  linkUp,
  visionAvailable,
  onNext,
  onManual,
  onExperiments,
  onCalibration,
  notice = null,
}: {
  hostname: string;
  linkUp: boolean;
  /** Backend z VISION=on — tylko wtedy pytamy o szukanie przedmiotu w trybie manualnym. */
  visionAvailable: boolean;
  onNext: () => void;
  /** search = sterowanie z szukaniem przedmiotu (najpierw zdjęcia przedmiotu). */
  onManual: (search: boolean) => void;
  /** Eksperyment z parametrem beta: seria misji z jednego punktu startu. */
  onExperiments: () => void;
  /** Nagrywanie danych do estymacji P_fa i P_d detektora. */
  onCalibration: () => void;
  /** Krótki komunikat na górze (np. „Sesja ręczna zakończona · 06:40”). */
  notice?: string | null;
}) {
  const [ask, setAsk] = useState(false);

  return (
    <div className="screen">
      <Bar title="Spot" />
      <div className="body narrow">
        <div className="conn">
          <span className={`dot ${linkUp ? '' : 'dot-off'}`} />
          {linkUp ? `Połączono · ${hostname}` : 'Brak połączenia z serwerem'}
        </div>
        {notice ? (
          <p className="notice" role="status">
            {notice}
          </p>
        ) : null}
        <div className="start-hero">
          <div className="mark" aria-hidden="true">
            <svg width="34" height="34" viewBox="0 0 34 34" fill="none" stroke="currentColor" strokeWidth="2.2">
              <circle cx="15" cy="15" r="9" />
              <path d="M22 22l7 7" strokeLinecap="round" />
            </svg>
          </div>
          <h2>Poszukiwanie przedmiotu</h2>
        </div>
      </div>
      <footer className="foot narrow">
        <button type="button" className="btn btn-primary" onClick={onNext}>
          Prześlij zdjęcia i rozpocznij poszukiwania
        </button>
        <button type="button" className="btn btn-ghost" onClick={() => (visionAvailable ? setAsk(true) : onManual(false))}>
          Tryb manualny — steruj Spotem
        </button>
        <button type="button" className="btn btn-ghost" onClick={onExperiments}>
          Eksperymenty — porównanie wartości beta
        </button>
        <button type="button" className="btn btn-ghost" onClick={onCalibration}>
          Kalibracja detektora — dane do P_fa i P_d
        </button>
      </footer>

      {ask ? (
        <div className="scrim" onClick={() => setAsk(false)}>
          <div className="sheet" role="dialog" aria-modal="true" aria-labelledby="ask-search" onClick={(e) => e.stopPropagation()}>
            <h2 id="ask-search">Czy chcesz szukać przedmiotu?</h2>
            <p className="sheet-text">
              Sterujesz Spotem sam, a aplikacja na bieżąco liczy prawdopodobieństwo i zaznacza znaleziony przedmiot
              na mapie. Najpierw prześlesz zdjęcia przedmiotu.
            </p>
            <button type="button" className="btn btn-primary" onClick={() => onManual(true)}>
              Tak — prześlij zdjęcia przedmiotu
            </button>
            <button type="button" className="btn btn-ghost" onClick={() => onManual(false)}>
              Nie — samo sterowanie
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
