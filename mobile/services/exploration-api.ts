import { API_BASE_URL } from '@/constants/api';
import type { GoalStrategy, StatusMessage } from '@/types/exploration';

async function fetchWithDiagnostics(url: string, init: RequestInit): Promise<Response> {
  console.log(`[exploration-api] ${init.method ?? 'GET'} ${url}`);
  try {
    const response = await fetch(url, init);
    console.log(`[exploration-api] ${response.status} ${url}`);
    return response;
  } catch (error) {
    console.error(`[exploration-api] Network error for ${url}`, error);
    const message = error instanceof Error ? error.message : 'Network request failed';
    throw new Error(`${message}\nURL: ${url}`);
  }
}

async function parseResponse(response: Response): Promise<StatusMessage> {
  const data = await response.json().catch(() => null);

  if (!response.ok) {
    const detail = typeof data?.detail === 'string' ? data.detail : 'Błąd połączenia z backendem';
    throw new Error(detail);
  }

  return {
    type: 'status',
    status: data.status,
    running: Boolean(data.running),
    iteration: Number(data.iteration ?? 0),
    error: data.error ?? null,
    mode: data.mode === 'mock' || data.mode === 'real' ? data.mode : undefined,
    vision: data.vision === 'on' || data.vision === 'off' ? data.vision : undefined,
    blind_cameras: Array.isArray(data.blind_cameras) ? data.blind_cameras : undefined,
  };
}

export async function startExploration(goalStrategy: GoalStrategy = 'frontier'): Promise<StatusMessage> {
  const response = await fetchWithDiagnostics(`${API_BASE_URL}/exploration/start`, {
    method: 'POST',
    headers: {
      Accept: 'application/json',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ goal_strategy: goalStrategy }),
  });
  return parseResponse(response);
}

export async function stopExploration(): Promise<StatusMessage> {
  const response = await fetchWithDiagnostics(`${API_BASE_URL}/exploration/stop`, {
    method: 'POST',
    headers: {
      Accept: 'application/json',
    },
  });
  return parseResponse(response);
}
