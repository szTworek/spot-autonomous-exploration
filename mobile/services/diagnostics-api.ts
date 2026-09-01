import { API_BASE_URL } from '@/constants/api';

async function fetchWithDiagnostics(url: string, init?: RequestInit): Promise<Response> {
  console.log(`[diagnostics-api] ${init?.method ?? 'GET'} ${url}`);
  try {
    const response = await fetch(url, init);
    console.log(`[diagnostics-api] ${response.status} ${url}`);
    return response;
  } catch (error) {
    console.error(`[diagnostics-api] Network error for ${url}`, error);
    const message = error instanceof Error ? error.message : 'Network request failed';
    throw new Error(`${message}\nURL: ${url}`);
  }
}

async function parseJson(response: Response): Promise<Record<string, unknown>> {
  const data = await response.json().catch(() => null);

  if (!response.ok) {
    const detail = typeof data?.detail === 'string' ? data.detail : 'Błąd połączenia z backendem';
    throw new Error(detail);
  }

  return data ?? {};
}

export async function pingBackend(): Promise<string> {
  const response = await fetchWithDiagnostics(`${API_BASE_URL}/diagnostics/ping`);
  const data = await parseJson(response);
  return typeof data.message === 'string' ? data.message : 'pong';
}

export async function runHelloSpot(): Promise<string> {
  const response = await fetchWithDiagnostics(`${API_BASE_URL}/diagnostics/hello-spot`, {
    method: 'POST',
    headers: {
      Accept: 'application/json',
    },
  });
  const data = await parseJson(response);
  return typeof data.message === 'string' ? data.message : 'Hello Spot wykonany.';
}
