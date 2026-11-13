import { useEffect, useState, type FormEvent } from 'react';

import { api } from '../api';
import { Bar, Spinner } from '../components/ui';

export function Connect({ onConnected }: { onConnected: (hostname: string) => void }) {
  const [hostname, setHostname] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [hasPassword, setHasPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .getConnection()
      .then((info) => {
        setHostname(info.hostname);
        setUsername(info.username);
        setHasPassword(info.hasPassword);
      })
      .catch((e: Error) => setError(e.message));
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.connect({ hostname, username, password });
      onConnected(hostname);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="screen" onSubmit={submit}>
      <Bar title="Połączenie ze Spotem" />
      <div className="body narrow">
        <label className="field">
          <span className="label">Adres robota</span>
          <input id="hostname" className="input mono" value={hostname} onChange={(e) => setHostname(e.target.value)} autoComplete="off" inputMode="url" />
        </label>
        <label className="field">
          <span className="label">Użytkownik</span>
          <input id="username" className="input" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" />
        </label>
        <label className="field">
          <span className="label">Hasło</span>
          <input
            id="password"
            className="input"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder={hasPassword ? '••••••••••' : ''}
            autoComplete="current-password"
          />
        </label>
        {error ? <p className="error">{error}</p> : null}
      </div>
      <footer className="foot narrow">
        <button type="submit" className="btn btn-primary" disabled={busy || !hostname.trim()}>
          {busy ? <Spinner /> : null}
          {busy ? 'Łączenie' : 'Połącz'}
        </button>
      </footer>
    </form>
  );
}
