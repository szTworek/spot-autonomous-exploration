const DEFAULT_API_URL = 'http://192.168.0.80:8000';

function trimTrailingSlash(value: string): string {
  return value.replace(/\/+$/, '');
}

function toWebSocketUrl(httpUrl: string): string {
  if (httpUrl.startsWith('https://')) {
    return `wss://${httpUrl.slice('https://'.length)}`;
  }
  if (httpUrl.startsWith('http://')) {
    return `ws://${httpUrl.slice('http://'.length)}`;
  }
  return httpUrl;
}

export const API_BASE_URL = trimTrailingSlash(
  process.env.EXPO_PUBLIC_API_URL ?? process.env.API_URL ?? DEFAULT_API_URL
);

export const EXPLORATION_STREAM_URL = `${toWebSocketUrl(API_BASE_URL)}/exploration/stream`;
