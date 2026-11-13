/**
 * Prosta segmentacja po kolorze — tylko dla trybu mock (w prod maski liczy SAM w backendzie).
 * Pracuje na pomniejszonym obrazie: piksel należy do obiektu, gdy kolorem jest bliżej próbek obiektu
 * niż próbek tła; zostaje spójny obszar zawierający punkty obiektu, z wypełnionymi dziurami.
 */

import type { MaskPoint } from '../api/types';

type Pixels = { data: Uint8ClampedArray; w: number; h: number; scale: number };
type Rgb = [number, number, number];

const MAX_SIDE = 220;

export async function loadPixels(url: string): Promise<Pixels> {
  const img = await loadImage(url);
  const scale = Math.min(1, MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight));
  const w = Math.max(1, Math.round(img.naturalWidth * scale));
  const h = Math.max(1, Math.round(img.naturalHeight * scale));
  const canvas = document.createElement('canvas');
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d', { willReadFrequently: true })!;
  ctx.drawImage(img, 0, 0, w, h);
  return { data: ctx.getImageData(0, 0, w, h).data, w, h, scale };
}

export function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = reject;
    img.src = url;
  });
}

function colorAt(px: Pixels, x: number, y: number): Rgb {
  // średnia 3x3 — pojedynczy piksel bywa zaszumiony
  let r = 0;
  let g = 0;
  let b = 0;
  let n = 0;
  for (let dy = -1; dy <= 1; dy += 1) {
    for (let dx = -1; dx <= 1; dx += 1) {
      const xx = Math.min(px.w - 1, Math.max(0, x + dx));
      const yy = Math.min(px.h - 1, Math.max(0, y + dy));
      const i = (yy * px.w + xx) * 4;
      r += px.data[i];
      g += px.data[i + 1];
      b += px.data[i + 2];
      n += 1;
    }
  }
  return [r / n, g / n, b / n];
}

function dist2(a: Rgb, data: Uint8ClampedArray, i: number): number {
  const dr = a[0] - data[i];
  const dg = a[1] - data[i + 1];
  const db = a[2] - data[i + 2];
  return 0.3 * dr * dr + 0.59 * dg * dg + 0.11 * db * db;
}

function rgbDist2(a: Rgb, b: Rgb): number {
  return 0.3 * (a[0] - b[0]) ** 2 + 0.59 * (a[1] - b[1]) ** 2 + 0.11 * (a[2] - b[2]) ** 2;
}

/** Kilka reprezentatywnych kolorów z próbek (k-means, kilka iteracji). */
function clusters(samples: Rgb[], k: number): Rgb[] {
  if (samples.length <= k) return samples;
  let centers = Array.from({ length: k }, (_, i) => samples[Math.floor((i * samples.length) / k)]);
  for (let it = 0; it < 6; it += 1) {
    const sums = centers.map(() => [0, 0, 0, 0]);
    for (const s of samples) {
      let best = 0;
      let bestD = Infinity;
      centers.forEach((c, j) => {
        const d = rgbDist2(c, s);
        if (d < bestD) {
          bestD = d;
          best = j;
        }
      });
      sums[best][0] += s[0];
      sums[best][1] += s[1];
      sums[best][2] += s[2];
      sums[best][3] += 1;
    }
    centers = sums.map((s, j) => (s[3] ? ([s[0] / s[3], s[1] / s[3], s[2] / s[3]] as Rgb) : centers[j]));
  }
  return centers;
}

function borderSamples(px: Pixels): Rgb[] {
  const out: Rgb[] = [];
  const band = Math.max(2, Math.round(Math.min(px.w, px.h) * 0.05));
  const step = Math.max(2, Math.round(Math.min(px.w, px.h) / 40));
  for (let x = 0; x < px.w; x += step) {
    out.push(colorAt(px, x, Math.floor(band / 2)), colorAt(px, x, px.h - 1 - Math.floor(band / 2)));
  }
  for (let y = 0; y < px.h; y += step) {
    out.push(colorAt(px, Math.floor(band / 2), y), colorAt(px, px.w - 1 - Math.floor(band / 2), y));
  }
  return out;
}

function classify(px: Pixels, fg: Rgb[], bg: Rgb[]): Uint8Array {
  const mask = new Uint8Array(px.w * px.h);
  for (let p = 0; p < mask.length; p += 1) {
    const i = p * 4;
    let dFg = Infinity;
    for (const c of fg) dFg = Math.min(dFg, dist2(c, px.data, i));
    let dBg = Infinity;
    for (const c of bg) dBg = Math.min(dBg, dist2(c, px.data, i));
    mask[p] = dFg < dBg ? 1 : 0;
  }
  return mask;
}

/** Zostawia komponenty (4-sąsiedztwo) zawierające którykolwiek z ziaren, potem wypełnia dziury. */
function keepComponents(mask: Uint8Array, w: number, h: number, seeds: number[]): Uint8Array {
  const out = new Uint8Array(mask.length);
  const stack: number[] = [];
  for (const s of seeds) {
    if (mask[s] && !out[s]) {
      out[s] = 1;
      stack.push(s);
    }
  }
  while (stack.length) {
    const p = stack.pop()!;
    const x = p % w;
    const y = (p - x) / w;
    const next = [x > 0 ? p - 1 : -1, x < w - 1 ? p + 1 : -1, y > 0 ? p - w : -1, y < h - 1 ? p + w : -1];
    for (const q of next) {
      if (q >= 0 && mask[q] && !out[q]) {
        out[q] = 1;
        stack.push(q);
      }
    }
  }
  // dziury: tło nieosiągalne od krawędzi obrazu
  const outside = new Uint8Array(mask.length);
  for (let x = 0; x < w; x += 1) {
    for (const p of [x, (h - 1) * w + x]) if (!out[p] && !outside[p]) { outside[p] = 1; stack.push(p); }
  }
  for (let y = 0; y < h; y += 1) {
    for (const p of [y * w, y * w + w - 1]) if (!out[p] && !outside[p]) { outside[p] = 1; stack.push(p); }
  }
  while (stack.length) {
    const p = stack.pop()!;
    const x = p % w;
    const y = (p - x) / w;
    const next = [x > 0 ? p - 1 : -1, x < w - 1 ? p + 1 : -1, y > 0 ? p - w : -1, y < h - 1 ? p + w : -1];
    for (const q of next) {
      if (q >= 0 && !out[q] && !outside[q]) {
        outside[q] = 1;
        stack.push(q);
      }
    }
  }
  for (let p = 0; p < out.length; p += 1) if (!outside[p]) out[p] = 1;
  return out;
}

/** Automatyczna propozycja: obiekt w środkowej części kadru, tło przy krawędziach. */
export function autoMask(px: Pixels): Uint8Array {
  const bg = clusters(borderSamples(px), 6);
  const center: Rgb[] = [];
  const x0 = Math.round(px.w * 0.35);
  const x1 = Math.round(px.w * 0.65);
  const y0 = Math.round(px.h * 0.35);
  const y1 = Math.round(px.h * 0.65);
  const step = Math.max(1, Math.round((x1 - x0) / 12));
  for (let y = y0; y <= y1; y += step) for (let x = x0; x <= x1; x += step) center.push(colorAt(px, x, y));
  // kolory środka podobne do tła to tło, nie obiekt
  const fg = clusters(center, 5).filter((c) => bg.every((b) => rgbDist2(c, b) > 450));
  if (fg.length === 0) return new Uint8Array(px.w * px.h);
  const mask = classify(px, fg, bg);
  const seeds: number[] = [];
  for (let y = y0; y <= y1; y += step) for (let x = x0; x <= x1; x += step) seeds.push(y * px.w + x);
  return keepComponents(mask, px.w, px.h, seeds);
}

/** Maska z kliknięć (punkty w pikselach oryginalnego zdjęcia). */
export function pointsMask(px: Pixels, points: MaskPoint[]): Uint8Array {
  const toPx = (p: MaskPoint) => [
    Math.min(px.w - 1, Math.max(0, Math.round(p[0] * px.scale))),
    Math.min(px.h - 1, Math.max(0, Math.round(p[1] * px.scale))),
  ];
  const objectPts = points.filter((p) => p[2] === 1).map(toPx);
  if (objectPts.length === 0) return new Uint8Array(px.w * px.h);
  const fg = objectPts.map(([x, y]) => colorAt(px, x, y));
  const bgPts = points.filter((p) => p[2] === 0).map(toPx);
  const bg = [...bgPts.map(([x, y]) => colorAt(px, x, y)), ...clusters(borderSamples(px), 6)].filter(
    (b) => fg.every((f) => rgbDist2(f, b) > 120),
  );
  const mask = classify(px, fg, bg.length ? bg : [[127, 127, 127]]);
  return keepComponents(mask, px.w, px.h, objectPts.map(([x, y]) => y * px.w + x));
}

/** Maska -> PNG (biały = obiekt), tak jak /object-model/masks/{name}. */
export function maskToUrl(mask: Uint8Array, w: number, h: number): Promise<string> {
  const canvas = document.createElement('canvas');
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d')!;
  const img = ctx.createImageData(w, h);
  for (let p = 0; p < mask.length; p += 1) {
    const v = mask[p] ? 255 : 0;
    img.data[p * 4] = v;
    img.data[p * 4 + 1] = v;
    img.data[p * 4 + 2] = v;
    img.data[p * 4 + 3] = 255;
  }
  ctx.putImageData(img, 0, 0);
  return new Promise((resolve) => canvas.toBlob((blob) => resolve(URL.createObjectURL(blob!)), 'image/png'));
}
