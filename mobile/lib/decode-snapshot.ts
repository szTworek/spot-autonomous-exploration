import { fromByteArray, toByteArray } from 'base64-js';
import { deflate, inflate } from 'pako';

import type { GridPayload, Point, SnapshotMessage } from '@/types/exploration';

type Pixel = {
  x: number;
  y: number;
};

const COLORS: Record<number, [number, number, number, number]> = {
  0: [97, 97, 107, 255], // UNKNOWN
  1: [224, 237, 219, 255], // FREE
  2: [31, 31, 36, 255], // OCCUPIED
};

const PNG_SIGNATURE = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);
const CRC_TABLE = makeCrcTable();

function makeCrcTable(): Uint32Array {
  const table = new Uint32Array(256);

  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) {
      c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    table[n] = c >>> 0;
  }

  return table;
}

function crc32(bytes: Uint8Array): number {
  let crc = 0xffffffff;

  for (let i = 0; i < bytes.length; i += 1) {
    crc = CRC_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
  }

  return (crc ^ 0xffffffff) >>> 0;
}

function writeUint32(target: Uint8Array, offset: number, value: number): void {
  target[offset] = (value >>> 24) & 0xff;
  target[offset + 1] = (value >>> 16) & 0xff;
  target[offset + 2] = (value >>> 8) & 0xff;
  target[offset + 3] = value & 0xff;
}

function asciiBytes(value: string): Uint8Array {
  const out = new Uint8Array(value.length);
  for (let i = 0; i < value.length; i += 1) {
    out[i] = value.charCodeAt(i);
  }
  return out;
}

function pngChunk(type: string, data: Uint8Array): Uint8Array {
  const typeBytes = asciiBytes(type);
  const chunk = new Uint8Array(12 + data.length);
  writeUint32(chunk, 0, data.length);
  chunk.set(typeBytes, 4);
  chunk.set(data, 8);

  const crcInput = new Uint8Array(typeBytes.length + data.length);
  crcInput.set(typeBytes, 0);
  crcInput.set(data, typeBytes.length);
  writeUint32(chunk, 8 + data.length, crc32(crcInput));

  return chunk;
}

function concatBytes(parts: Uint8Array[]): Uint8Array {
  const length = parts.reduce((sum, part) => sum + part.length, 0);
  const out = new Uint8Array(length);
  let offset = 0;

  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }

  return out;
}

function encodeRgbaPng(data: Uint8Array, width: number, height: number): Uint8Array {
  const ihdr = new Uint8Array(13);
  writeUint32(ihdr, 0, width);
  writeUint32(ihdr, 4, height);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // color type: truecolor with alpha
  ihdr[10] = 0; // compression
  ihdr[11] = 0; // filter
  ihdr[12] = 0; // interlace

  const stride = width * 4;
  const scanlines = new Uint8Array((stride + 1) * height);
  for (let row = 0; row < height; row += 1) {
    const targetOffset = row * (stride + 1);
    scanlines[targetOffset] = 0; // filter type: none
    scanlines.set(data.subarray(row * stride, (row + 1) * stride), targetOffset + 1);
  }

  const idat = deflate(scanlines);

  return concatBytes([
    PNG_SIGNATURE,
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', idat),
    pngChunk('IEND', new Uint8Array(0)),
  ]);
}

export type DecodedMapImage = {
  dataUri: string;
  rows: number;
  cols: number;
  extent: [number, number, number, number] | null;
};

export function decodeGrid(grid: GridPayload): Uint8Array {
  if (grid.encoding !== 'zlib+base64' || grid.dtype !== 'uint8') {
    throw new Error(`Nieobsługiwany format siatki: ${grid.encoding}/${grid.dtype}`);
  }

  const compressed = toByteArray(grid.data);
  const inflated = inflate(compressed);
  const expectedLength = grid.rows * grid.cols;

  if (inflated.length !== expectedLength) {
    throw new Error(`Zły rozmiar siatki: ${inflated.length}, oczekiwano ${expectedLength}`);
  }

  return inflated;
}

export function gridToPngDataUri(cells: Uint8Array, rows: number, cols: number): string {
  const rgba = new Uint8Array(rows * cols * 4);

  for (let sourceRow = 0; sourceRow < rows; sourceRow += 1) {
    const targetRow = rows - 1 - sourceRow;

    for (let col = 0; col < cols; col += 1) {
      const cell = cells[sourceRow * cols + col];
      const color = COLORS[cell] ?? COLORS[0];
      const outIndex = (targetRow * cols + col) * 4;
      rgba[outIndex] = color[0];
      rgba[outIndex + 1] = color[1];
      rgba[outIndex + 2] = color[2];
      rgba[outIndex + 3] = color[3];
    }
  }

  const pngBytes = encodeRgbaPng(rgba, cols, rows);

  return `data:image/png;base64,${fromByteArray(pngBytes)}`;
}

export function decodeSnapshotMap(snapshot: SnapshotMessage): DecodedMapImage | null {
  if (!snapshot.grid) {
    return null;
  }

  const cells = decodeGrid(snapshot.grid);
  return {
    dataUri: gridToPngDataUri(cells, snapshot.grid.rows, snapshot.grid.cols),
    rows: snapshot.grid.rows,
    cols: snapshot.grid.cols,
    extent: snapshot.extent,
  };
}

export function worldToPixel(
  point: Point,
  extent: [number, number, number, number],
  rows: number,
  cols: number
): Pixel {
  const [minX, maxX, minY, maxY] = extent;
  const xNorm = (point[0] - minX) / (maxX - minX);
  const yNorm = (point[1] - minY) / (maxY - minY);

  return {
    x: xNorm * cols,
    y: (1 - yNorm) * rows,
  };
}

export function pointsToSvg(points: Point[], extent: [number, number, number, number], rows: number, cols: number) {
  return points.map((point) => {
    const pixel = worldToPixel(point, extent, rows, cols);
    return `${pixel.x},${pixel.y}`;
  }).join(' ');
}
