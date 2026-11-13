"""Nagrywa prawdziwą misję ze strumienia /exploration/stream do formatu mocka (web/public/mock/session.json).

Uruchom przed startem misji i zostaw włączone; zapis kończy się sam, gdy misja się skończy
(status finished / stopped / error). Mock odtworzy potem dokładnie to, co widziała aplikacja.

Użycie (z katalogu Inzynierka-app, backend musi działać):
    backend\\venv\\Scripts\\python.exe web\\tools\\record_stream.py --backend ws://localhost:8000 [--out plik.json]
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
import zlib
from pathlib import Path

import numpy as np
import websockets

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "public" / "mock" / "session.json"
TERMINAL = {"finished", "stopped", "error"}


def b64_zlib(raw: bytes) -> str:
    return base64.b64encode(zlib.compress(raw, 9)).decode("ascii")


async def record(url: str) -> tuple[list[tuple[float, dict]], dict]:
    frames: list[tuple[float, dict]] = []
    final: dict = {}
    t0 = None
    async with websockets.connect(url, max_size=None) as ws:
        print(f"Połączono z {url}. Czekam na start misji...")
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("type") == "status":
                st = msg.get("status")
                if st == "running" and t0 is None:
                    t0 = time.monotonic()
                    print("Misja ruszyła — nagrywam.")
                if t0 is not None and st in TERMINAL:
                    final = msg
                    print(f"Koniec misji: {st}.")
                    break
            elif msg.get("type") == "snapshot" and t0 is not None and msg.get("grid"):
                frames.append((round(time.monotonic() - t0, 3), msg))
    return frames, final


def convert(frames: list[tuple[float, dict]], final: dict) -> dict:
    first = frames[0][1]
    grid = first["grid"]
    prev = None
    out = []
    for i, (t, msg) in enumerate(frames):
        cells = np.frombuffer(zlib.decompress(base64.b64decode(msg["grid"]["data"])), dtype=np.uint8)
        changed = np.flatnonzero(cells != 0) if prev is None else np.flatnonzero(cells != prev)
        prev = cells
        robot = msg.get("robot") or {"x": 0.0, "y": 0.0, "yaw": 0.0}
        # trajektoria ze strumienia jest zdecymowana — pełną odtwarzamy z kolejnych pozycji robota
        tail = (msg.get("trajectory") or []) if i == 0 else [[robot["x"], robot["y"]]]
        out.append({
            "t": t,
            "iteration": msg["iteration"],
            "status": msg["status"],
            "robot": robot,
            "trajectory_tail": tail,
            "path": msg.get("path") or [],
            "goal": msg.get("goal"),
            "path_inflation_cells": msg.get("path_inflation_cells", 0),
            "message": msg.get("message"),
            "search": msg.get("search"),
            "grid_diff": b64_zlib(changed.astype(np.uint32).tobytes() + cells[changed].tobytes()) if changed.size else None,
            "grid_diff_count": int(changed.size),
        })
    return {
        "version": 1,
        "description": "Nagranie prawdziwej misji (web/tools/record_stream.py).",
        "resolution": first["resolution"],
        "half_extent": first["half_extent"],
        "origin_xy": first["origin_xy"],
        "extent": first.get("extent"),
        "rows": grid["rows"],
        "cols": grid["cols"],
        "final_status": final.get("status", "finished"),
        "error": final.get("error"),
        "frames": out,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", default="ws://localhost:8000")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    frames, final = asyncio.run(record(args.backend.rstrip("/") + "/exploration/stream"))
    if not frames:
        raise SystemExit("Brak klatek — nic nie zapisano.")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(convert(frames, final), separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    print(f"Zapisano {len(frames)} klatek do {args.out}.")


if __name__ == "__main__":
    main()
