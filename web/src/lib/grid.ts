import { inflate } from 'pako';

import type { Point } from '../api/types';

export const UNKNOWN = 0;
export const FREE = 1;
export const OCCUPIED = 2;

export function base64ToBytes(data: string): Uint8Array {
  const binary = atob(data);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}

/** Siatka z backendu: {encoding: "zlib+base64", data} (snapshot.py::encode_grid). */
export function decodeGrid(data: string): Uint8Array {
  return inflate(base64ToBytes(data));
}

/** Ta sama decymacja trajektorii co snapshot.py::_decimate (max 600 punktów). */
export function decimate(points: Point[], maxPoints = 600): Point[] {
  const n = points.length;
  if (n <= maxPoints) return points;
  const step = Math.ceil(n / maxPoints);
  const out: Point[] = [];
  for (let i = 0; i < n; i += step) out.push(points[i]);
  const last = points[n - 1];
  if (out[out.length - 1] !== last) out.push(last);
  return out;
}

export function polylineLength(points: Point[]): number {
  let total = 0;
  for (let i = 1; i < points.length; i += 1) {
    total += Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
  }
  return total;
}

export function formatMeters(value: number): string {
  return `${value.toFixed(1).replace('.', ',')} m`;
}

export function formatDuration(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}
