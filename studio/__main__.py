import argparse
import os
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from . import store
from .accounts import Problem
from .app import ORIGIN, build


def main():
    options = argparse.ArgumentParser(prog="studio", description="ClipSmelt Studio")
    options.add_argument(
        "--sichern", action="store_true", help="Sicherung der Studio-Datenbank anlegen"
    )
    options.add_argument(
        "--wiederherstellen",
        metavar="DATEI",
        help="Sicherung einsetzen, die aktuelle Datenbank bleibt erhalten",
    )
    args = options.parse_args()
    root = Path(os.environ["LOCALAPPDATA"]) / "ClipSmelt" / "Studio"
    os.environ.setdefault("RENDER_PRESET", "veryfast")
    try:
        with store.single(root):
            if args.wiederherstellen:
                store.restore(root, Path(args.wiederherstellen))
                print("Sicherung eingesetzt. Studio jetzt normal starten.")
                return 0
            if args.sichern:
                opened = store.Store(root)
                print(f"Sicherung: {opened.backup('manuell')}")
                opened.close()
                return 0
            app = build(root)
            print(f"Studio unter {ORIGIN} · Dateien in {root}")
            # Continues interrupted orders and runs approved appointments.
            app.state.studio.run_forever()
            threading.Timer(1.5, webbrowser.open, args=[ORIGIN]).start()
            uvicorn.run(
                app, host="127.0.0.1", port=8765, access_log=False, proxy_headers=False
            )
    except Problem as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
