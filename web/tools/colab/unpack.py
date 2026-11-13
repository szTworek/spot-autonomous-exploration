"""Rozpakowuje colab_output.zip (wynik notebooka spot_demo.ipynb) do web/public/mock/demo/.

Mock używa stamtąd: masek zdjęć przedmiotu (rozpoznawanych po rozmiarze pliku przy dodawaniu zdjęć)
i found.jpg jako zdjęcia znalezionego przedmiotu na ekranie wyniku.

Użycie (z katalogu Inzynierka-app):
    python web\\tools\\colab\\unpack.py C:\\Users\\...\\Downloads\\colab_output.zip
"""

from __future__ import annotations

import json
import shutil
import sys
import zipfile
from pathlib import Path

TARGET = Path(__file__).resolve().parents[2] / "public" / "mock" / "demo"


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Podaj ścieżkę do colab_output.zip")
    shutil.rmtree(TARGET, ignore_errors=True)
    TARGET.mkdir(parents=True)
    zipfile.ZipFile(sys.argv[1]).extractall(TARGET)
    manifest = json.loads((TARGET / "manifest.json").read_text(encoding="utf-8"))
    print(f"{TARGET}: {len(manifest['references'])} masek, zdjęcie przedmiotu: {manifest['found'] or 'brak'}")


if __name__ == "__main__":
    main()
