import os
import threading
import webbrowser
from pathlib import Path

import uvicorn

from .app import ORIGIN, build

if __name__ == "__main__":
    root = Path(os.environ["LOCALAPPDATA"]) / "ClipSmelt" / "Studio"
    os.environ.setdefault("RENDER_PRESET", "veryfast")
    app = build(root)
    print(f"Studio unter {ORIGIN} · Dateien in {root}")
    # Continues interrupted orders and runs approved appointments.
    app.state.studio.run_forever()
    threading.Timer(1.5, webbrowser.open, args=[ORIGIN]).start()
    uvicorn.run(app, host="127.0.0.1", port=8765, access_log=False, proxy_headers=False)
