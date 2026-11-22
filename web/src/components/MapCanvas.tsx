import { useEffect, useRef } from 'react';

import type { Point, Snapshot } from '../api/types';
import { formatMeters, OCCUPIED, UNKNOWN } from '../lib/grid';

/** Dodatkowy punkt na mapie (odom), np. znane położenie obiektu w nagraniu kalibracji. */
export type MapMarker = { x: number; y: number; label: string; /** promień okręgu [m], np. ślad obiektu (m = 1) */ radiusM?: number };

type Props = {
  snapshot: Snapshot | null;
  /** live = w trakcie misji (ścieżka i cel), result = podsumowanie (linia start -> przedmiot). */
  variant: 'live' | 'result';
  markers?: MapMarker[];
};

const C = {
  unknown: [195, 201, 206],
  free: [248, 249, 247],
  occupied: [43, 48, 54],
  accent: '#1f5fd1',
  trail: 'rgba(31, 95, 209, 0.7)',
  trailDone: 'rgba(31, 95, 209, 0.45)',
  verify: '#e08a00',
  found: '#0d8a5c',
  ink: '#151a1f',
  marker: '#8e3fd1',
};

const MIN_VIEW_M = 6; // najmniejszy kadr, żeby pierwsza klatka nie była przybliżona do kilku komórek
const MARGIN_M = 0.6;

type Bounds = { c0: number; c1: number; r0: number; r1: number };

/** Kadr komórek: obszar znany + trajektoria; tylko rośnie, żeby mapa nie skakała. */
function knownBounds(s: Snapshot): Bounds | null {
  let c0 = Infinity;
  let c1 = -Infinity;
  let r0 = Infinity;
  let r1 = -Infinity;
  for (let r = 0; r < s.rows; r += 1) {
    const row = r * s.cols;
    for (let c = 0; c < s.cols; c += 1) {
      if (s.cells[row + c] !== UNKNOWN) {
        if (c < c0) c0 = c;
        if (c > c1) c1 = c;
        if (r < r0) r0 = r;
        if (r > r1) r1 = r;
      }
    }
  }
  return Number.isFinite(c0) ? { c0, c1, r0, r1 } : null;
}

function union(a: Bounds | null, b: Bounds | null): Bounds | null {
  if (!a) return b;
  if (!b) return a;
  return { c0: Math.min(a.c0, b.c0), c1: Math.max(a.c1, b.c1), r0: Math.min(a.r0, b.r0), r1: Math.max(a.r1, b.r1) };
}

export function MapCanvas({ snapshot, variant, markers = [] }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const boundsRef = useRef<{ bounds: Bounds | null; iteration: number }>({ bounds: null, iteration: 0 });
  const snapRef = useRef(snapshot);
  snapRef.current = snapshot;
  const markersRef = useRef(markers);
  markersRef.current = markers;

  const draw = () => {
    const canvas = canvasRef.current;
    const s = snapRef.current;
    if (!canvas) return;
    const box = canvas.parentElement!.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const W = Math.max(1, Math.round(box.width * dpr));
    const H = Math.max(1, Math.round(box.height * dpr));
    if (canvas.width !== W || canvas.height !== H) {
      canvas.width = W;
      canvas.height = H;
    }
    const g = canvas.getContext('2d')!;
    g.fillStyle = `rgb(${C.unknown.join(',')})`;
    g.fillRect(0, 0, W, H);
    if (!s) return;

    // nowa misja (iteracja od początku) -> nowy kadr
    const memo = boundsRef.current;
    if (s.iteration < memo.iteration) memo.bounds = null;
    memo.iteration = s.iteration;
    memo.bounds = union(memo.bounds, knownBounds(s));
    const res = s.resolution;
    const minX = s.originXY[0] - s.halfExtent;
    const minY = s.originXY[1] - s.halfExtent;

    let x0: number;
    let x1: number;
    let y0: number;
    let y1: number;
    if (memo.bounds) {
      x0 = minX + memo.bounds.c0 * res;
      x1 = minX + (memo.bounds.c1 + 1) * res;
      y0 = minY + memo.bounds.r0 * res;
      y1 = minY + (memo.bounds.r1 + 1) * res;
    } else {
      const rx = s.robot?.x ?? s.originXY[0];
      const ry = s.robot?.y ?? s.originXY[1];
      x0 = x1 = rx;
      y0 = y1 = ry;
    }
    const extra: Point[] = [...s.trajectory];
    if (s.search?.target) extra.push(s.search.target);
    for (const m of markersRef.current) extra.push([m.x, m.y]);
    for (const [px, py] of extra) {
      x0 = Math.min(x0, px);
      x1 = Math.max(x1, px);
      y0 = Math.min(y0, py);
      y1 = Math.max(y1, py);
    }
    x0 -= MARGIN_M;
    x1 += MARGIN_M;
    y0 -= MARGIN_M;
    y1 += MARGIN_M;
    const growX = Math.max(0, MIN_VIEW_M - (x1 - x0)) / 2;
    const growY = Math.max(0, MIN_VIEW_M - (y1 - y0)) / 2;
    x0 -= growX;
    x1 += growX;
    y0 -= growY;
    y1 += growY;

    const pad = 8 * dpr;
    const scale = Math.min((W - 2 * pad) / (x1 - x0), (H - 2 * pad) / (y1 - y0));
    const ox = (W - (x1 - x0) * scale) / 2;
    const oy = (H - (y1 - y0) * scale) / 2;
    const X = (x: number) => ox + (x - x0) * scale;
    const Y = (y: number) => oy + (y1 - y) * scale; // +y w górę, jak w aplikacji Expo i /map.png

    // komórki w kadrze
    const c0 = Math.max(0, Math.floor((x0 - minX) / res));
    const c1 = Math.min(s.cols - 1, Math.ceil((x1 - minX) / res));
    const r0 = Math.max(0, Math.floor((y0 - minY) / res));
    const r1 = Math.min(s.rows - 1, Math.ceil((y1 - minY) / res));
    const w = c1 - c0 + 1;
    const h = r1 - r0 + 1;
    if (w > 0 && h > 0) {
      const img = new ImageData(w, h);
      for (let r = r0; r <= r1; r += 1) {
        const dst = (r1 - r) * w; // odwrócenie osi y
        for (let c = c0; c <= c1; c += 1) {
          const v = s.cells[r * s.cols + c];
          const col = v === UNKNOWN ? C.unknown : v === OCCUPIED ? C.occupied : C.free;
          const i = (dst + (c - c0)) * 4;
          img.data[i] = col[0];
          img.data[i + 1] = col[1];
          img.data[i + 2] = col[2];
          img.data[i + 3] = 255;
        }
      }
      const off = document.createElement('canvas');
      off.width = w;
      off.height = h;
      off.getContext('2d')!.putImageData(img, 0, 0);
      g.imageSmoothingEnabled = false;
      g.drawImage(off, X(minX + c0 * res), Y(minY + (r1 + 1) * res), w * res * scale, h * res * scale);
    }

    g.lineJoin = 'round';
    g.lineCap = 'round';

    // przejechana trasa
    if (s.trajectory.length > 1) {
      g.strokeStyle = variant === 'result' ? C.trailDone : C.trail;
      g.lineWidth = 2.2 * dpr;
      g.beginPath();
      s.trajectory.forEach(([x, y], i) => (i ? g.lineTo(X(x), Y(y)) : g.moveTo(X(x), Y(y))));
      g.stroke();
    }

    // zaplanowana ścieżka A* i cel
    if (variant === 'live' && s.path.length > 1) {
      g.setLineDash([5 * dpr, 4 * dpr]);
      g.strokeStyle = C.accent;
      g.lineWidth = 1.6 * dpr;
      g.beginPath();
      s.path.forEach(([x, y], i) => (i ? g.lineTo(X(x), Y(y)) : g.moveTo(X(x), Y(y))));
      g.stroke();
      g.setLineDash([]);
    }
    if (variant === 'live' && s.goal) {
      g.fillStyle = '#fff';
      g.strokeStyle = C.accent;
      g.lineWidth = 1.6 * dpr;
      g.beginPath();
      g.arc(X(s.goal[0]), Y(s.goal[1]), 3.5 * dpr, 0, Math.PI * 2);
      g.fill();
      g.stroke();
    }

    const start = s.trajectory[0] ?? null;
    const target = s.search?.target ?? null;
    const found = s.search?.mode === 'FOUND';

    // odległość start -> przedmiot (w linii prostej)
    if (variant === 'result' && found && start && target) {
      g.setLineDash([6 * dpr, 5 * dpr]);
      g.strokeStyle = C.ink;
      g.lineWidth = 1.5 * dpr;
      g.beginPath();
      g.moveTo(X(start[0]), Y(start[1]));
      g.lineTo(X(target[0]), Y(target[1]));
      g.stroke();
      g.setLineDash([]);
      const label = formatMeters(Math.hypot(target[0] - start[0], target[1] - start[1]));
      const mx = X((start[0] + target[0]) / 2);
      const my = Y((start[1] + target[1]) / 2);
      g.font = `500 ${12 * dpr}px "IBM Plex Mono", monospace`;
      const tw = g.measureText(label).width;
      g.fillStyle = C.ink;
      g.beginPath();
      g.roundRect(mx - tw / 2 - 6 * dpr, my - 10 * dpr, tw + 12 * dpr, 20 * dpr, 5 * dpr);
      g.fill();
      g.fillStyle = '#fff';
      g.textAlign = 'center';
      g.textBaseline = 'middle';
      g.fillText(label, mx, my + 0.5 * dpr);
    }

    // podejrzane / znalezione miejsce (search.target)
    if (target && (s.search?.mode === 'VERIFY' || found)) {
      const color = found ? C.found : C.verify;
      g.fillStyle = found ? 'rgba(13, 138, 92, 0.22)' : 'rgba(224, 138, 0, 0.22)';
      g.beginPath();
      g.arc(X(target[0]), Y(target[1]), 13 * dpr, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = color;
      g.strokeStyle = '#fff';
      g.lineWidth = 2 * dpr;
      g.beginPath();
      g.arc(X(target[0]), Y(target[1]), 6 * dpr, 0, Math.PI * 2);
      g.fill();
      g.stroke();
    }

    // znane położenie obiektu (kalibracja): okrąg śladu, romb i odległość od robota
    for (const m of markersRef.current) {
      const mx = X(m.x);
      const my = Y(m.y);
      if (m.radiusM) {
        g.setLineDash([4 * dpr, 3 * dpr]);
        g.strokeStyle = C.marker;
        g.lineWidth = 1.5 * dpr;
        g.beginPath();
        g.arc(mx, my, Math.max(4 * dpr, m.radiusM * scale), 0, Math.PI * 2);
        g.stroke();
        g.setLineDash([]);
      }
      const d = 7 * dpr;
      g.fillStyle = C.marker;
      g.strokeStyle = '#fff';
      g.lineWidth = 2 * dpr;
      g.beginPath();
      g.moveTo(mx, my - d);
      g.lineTo(mx + d, my);
      g.lineTo(mx, my + d);
      g.lineTo(mx - d, my);
      g.closePath();
      g.fill();
      g.stroke();
      const label = s.robot ? `${m.label} · ${formatMeters(Math.hypot(m.x - s.robot.x, m.y - s.robot.y))}` : m.label;
      g.font = `500 ${11 * dpr}px "IBM Plex Mono", monospace`;
      const tw = g.measureText(label).width;
      const lx = mx + d + 4 * dpr;
      g.fillStyle = C.marker;
      g.beginPath();
      g.roundRect(lx, my - 9 * dpr, tw + 10 * dpr, 18 * dpr, 4 * dpr);
      g.fill();
      g.fillStyle = '#fff';
      g.textAlign = 'left';
      g.textBaseline = 'middle';
      g.fillText(label, lx + 5 * dpr, my + 0.5 * dpr);
    }

    // start
    if (start) {
      g.fillStyle = '#fff';
      g.strokeStyle = C.ink;
      g.lineWidth = 2.2 * dpr;
      g.beginPath();
      g.arc(X(start[0]), Y(start[1]), 5 * dpr, 0, Math.PI * 2);
      g.fill();
      g.stroke();
    }

    // Spot z kierunkiem (yaw)
    if (s.robot) {
      const R = 6.5 * dpr;
      g.save();
      g.translate(X(s.robot.x), Y(s.robot.y));
      g.rotate(-s.robot.yaw);
      g.fillStyle = 'rgba(31, 95, 209, 0.18)';
      g.beginPath();
      g.moveTo(0, 0);
      g.arc(0, 0, R * 3.2, -0.55, 0.55);
      g.closePath();
      g.fill();
      g.fillStyle = C.accent;
      g.strokeStyle = '#fff';
      g.lineWidth = 2 * dpr;
      g.beginPath();
      g.arc(0, 0, R, 0, Math.PI * 2);
      g.fill();
      g.stroke();
      g.fillStyle = '#fff';
      g.beginPath();
      g.moveTo(R * 0.75, 0);
      g.lineTo(-R * 0.25, -R * 0.42);
      g.lineTo(-R * 0.25, R * 0.42);
      g.closePath();
      g.fill();
      g.restore();
    }
  };

  useEffect(() => {
    draw();
  });

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas?.parentElement) return;
    const observer = new ResizeObserver(() => draw());
    observer.observe(canvas.parentElement);
    return () => observer.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return <canvas ref={canvasRef} className="map-canvas" />;
}
