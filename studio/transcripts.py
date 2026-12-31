"""Per-source local word cache and time-based progress for Studio."""

import hashlib
import json
import math
import re
import time
import uuid
from contextlib import suppress
from pathlib import Path

from clipagent.config import get_settings

from .accounts import Problem

MAX_BYTES = 256 * 1024**2
ENTRY = re.compile(r"words-([a-f0-9]{64})-(\d+)-(\d+)\.json")


def cache_dir(parent):
    folder = Path(parent) / ".clipsmelt-transcripts"
    if folder.is_symlink() or getattr(folder, "is_junction", lambda: False)():
        raise OSError("linked cache folder")
    return folder


def entries(folder):
    for path in folder.glob("words-*.json"):
        match = ENTRY.fullmatch(path.name)
        if match and not path.is_symlink() and path.is_file():
            yield path, match


def clear(parent):
    try:
        folder = cache_dir(parent)
        for path, _ in entries(folder):
            path.unlink(missing_ok=True)
    except OSError:
        raise Problem(
            "Transkript-Cache nicht erreichbar oder gesperrt. Videoordner prüfen."
        ) from None


def fingerprint(source):
    with source.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Cache:
    """Only reuse successful results from the same input and recognition settings."""

    def __init__(self, parent, source_hash, *, model, language, mode, duration):
        st = get_settings()
        self.model = model or st.whisper_model
        options = [
            1,
            source_hash,
            self.model,
            language,
            mode,
            st.whisper_device,
            st.whisper_compute,
            duration,
        ]
        self.key = hashlib.sha256(json.dumps(options).encode()).hexdigest()
        self.failed = False
        self.matches = []
        self.loaded = {}
        try:
            self.folder = cache_dir(parent)
            self.folder.mkdir(exist_ok=True)
            for path, match in entries(self.folder):
                if match[1] == self.key:
                    self.matches.append((int(match[2]), int(match[3]), path))
            self.matches.sort(key=lambda hit: hit[1] - hit[0])
        except OSError:
            self.failed = True

    def read(self, start, end):
        for left, right, path in self.matches:
            if left > round(start * 1000) or right < round(end * 1000):
                continue
            if path not in self.loaded:
                self.loaded[path] = None
                try:
                    if path.stat().st_size > MAX_BYTES:
                        continue
                    data = json.loads(path.read_bytes())
                    if (
                        data["name"] != path.name
                        or data["model"] != self.model
                        or not isinstance(data["words"], list)
                    ):
                        continue
                    if not all(
                        isinstance(w["w"], str)
                        and w["w"].strip()
                        and 0 <= w["s"] < w["e"] <= right / 1000 + 0.001
                        and w["s"] >= left / 1000 - 0.001
                        for w in data["words"]
                    ):
                        continue
                    self.loaded[path] = data["words"]
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    continue
            if self.loaded[path]:
                # Clip both ends so a word spanning adjacent cuts cannot leak twice
                # into the list of words for either clip.
                words = [
                    dict(w, s=max(start, w["s"]), e=min(end, w["e"]))
                    for w in self.loaded[path]
                    if w["s"] < end and w["e"] > start
                ]
                if words:
                    return words
        return None

    def save(self, start, end, words):
        if self.failed or not words:
            return
        path = (
            self.folder
            / f"words-{self.key}-{round(start * 1000)}-{round(end * 1000)}.json"
        )
        tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        try:
            with tmp.open("x", encoding="utf-8") as stream:
                json.dump(
                    {"name": path.name, "model": self.model, "words": words},
                    stream,
                    ensure_ascii=False,
                    allow_nan=False,
                )
            tmp.replace(path)
        except (OSError, ValueError):
            self.failed = True
        finally:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)

    def prune(self):
        if self.failed:
            return
        try:
            files = [(p.stat().st_mtime, p) for p, _ in entries(self.folder)]
            size = 0
            for _, path in sorted(files, reverse=True):
                size += path.stat().st_size
                if size > MAX_BYTES:
                    path.unlink(missing_ok=True)
        except OSError:
            self.failed = True


class Meter:
    """Report observed work in seconds of audio or completed clips, never a timer simulation."""

    def __init__(self, phase, total, *, cached=0):
        self.phase = phase
        self.total = total
        self.cached = cached
        self.done = cached
        self.started = time.monotonic()
        self.last = self.started

    def advance(self, done):
        if done > self.done:
            self.done = min(done, self.total)
            self.last = time.monotonic()

    def snapshot(self):
        now = time.monotonic()
        measured = self.done - self.cached
        remaining = self.total - self.done
        eta = None
        if remaining <= 0:
            eta = 0
        elif measured > 0:
            seconds = (self.last - self.started) * remaining / measured - (
                now - self.last
            )
            if seconds > 0:
                eta = math.ceil(seconds)
        return {
            "phase": self.phase,
            "done": round(self.done, 2),
            "total": round(self.total, 2),
            "percent": 100
            if remaining <= 0
            else min(99, int(100 * self.done / self.total)),
            "cached": round(self.cached, 2),
            "elapsed": int(now - self.started),
            "eta": eta,
        }
