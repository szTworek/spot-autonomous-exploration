import { Bar } from '../components/ui';

export function Start({
  hostname,
  linkUp,
  onNext,
  onManual,
}: {
  hostname: string;
  linkUp: boolean;
  onNext: () => void;
  onManual: () => void;
}) {
  return (
    <div className="screen">
      <Bar title="Spot" />
      <div className="body narrow">
        <div className="conn">
          <span className={`dot ${linkUp ? '' : 'dot-off'}`} />
          {linkUp ? `Połączono · ${hostname}` : 'Brak połączenia z serwerem'}
        </div>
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
        <button type="button" className="btn btn-ghost" onClick={onManual}>
          Tryb manualny — steruj Spotem
        </button>
      </footer>
    </div>
  );
}
