"""Access to the original recording after the first run.

By default the working copy is deleted. A person may keep it for some days with its
size on display or select the same file again, which is compared by checksum.
"""

import errno
import hashlib
import shutil
import time

from .accounts import Problem

DAYS = (0, 1, 7, 30)


class Missing(Problem):
    """Exactly this file is needed to continue."""


def explain(exc):
    """Different causes need different next steps."""
    if exc.errno in (errno.ENOSPC, errno.EDQUOT) or getattr(exc, "winerror", None) in (
        39,
        112,
    ):
        return "Der Datenträger ist voll. Speicher freigeben oder einen anderen Videoordner wählen."
    if exc.errno in (errno.EACCES, errno.EPERM):
        return "Zugriff verweigert oder Datei gesperrt. Berechtigungen prüfen und andere Programme schließen."
    return "Laufwerk oder Ordner nicht erreichbar. Datenträger anschließen und erneut versuchen."


def reachable(folder):
    try:
        folder.parent.stat()
        return True
    except OSError:
        return False


def describe(row):
    name = row.get("name") or "die ursprüngliche Aufnahme"
    size = row.get("bytes")
    return f"„{name}“" + (f" ({size / 1048576:.0f} MB)" if size else "")


def copy(stream, target, *, limit=4096 * 1024**2):
    """Stream to disk and hash in one pass. Returns checksum and size."""
    sha, size = hashlib.sha256(), 0
    temp = target.with_name(target.name + ".part")
    try:
        with temp.open("wb") as out:
            while chunk := stream.read(1024**2):
                size += len(chunk)
                if size > limit:
                    raise Problem("Die Datei ist größer als erlaubt.")
                sha.update(chunk)
                out.write(chunk)
        temp.replace(target)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        raise Problem(explain(exc)) from None
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return sha.hexdigest(), size


def relink(stream, folder, row):
    """Accept only the identical file. A different cut or a new download is a different source."""
    if not reachable(folder):
        raise Problem(
            "Das Laufwerk des Videoordners ist nicht erreichbar. Datenträger anschließen."
        )
    try:
        folder.mkdir(exist_ok=True)
        free = shutil.disk_usage(folder).free
    except OSError as exc:
        raise Problem(explain(exc)) from None
    if row.get("bytes") and free < row["bytes"]:
        raise Problem(
            "Der Datenträger ist voll. Speicher freigeben oder einen anderen Videoordner wählen."
        )
    candidate = folder / "source.check"
    try:
        sha, _ = copy(stream, candidate)
        if sha != row["sha"]:
            raise Problem(
                f"Das ist nicht die ursprüngliche Datei. Erwartet wird {describe(row)}."
            )
        candidate.replace(folder / "source.mp4")
    finally:
        candidate.unlink(missing_ok=True)
    return folder / "source.mp4"


def expiry(days, now=None):
    if days not in DAYS:
        raise Problem("Aufbewahrung für 0, 1, 7 oder 30 Tage wählen.")
    return (now or time.time()) + days * 86400 if days else None
