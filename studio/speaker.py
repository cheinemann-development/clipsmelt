"""Conservative shot selection for landscape conversations, without identity tracking."""

import statistics
import subprocess
from pathlib import Path

import cv2
import numpy as np

from clipagent.media import ffmpeg as ff
from clipagent.media.reframe import Reframe

RATE = 4
WIDTH = 512


def faces(frame, frontal, profile):
    def detect(image, cascade):
        return cascade.detectMultiScale(image, 1.12, 5, minSize=(22, 22))

    boxes = list(detect(frame, frontal))
    # Profile views are frequent in side-by-side podcast shots.
    if not boxes or max(b[2] for b in boxes) < WIDTH * 0.15:
        boxes.extend(detect(frame, profile))
        for x, y, w, h in detect(cv2.flip(frame, 1), profile):
            boxes.append((WIDTH - x - w, y, w, h))
    unique = []
    for x, y, w, h in sorted(boxes, key=lambda b: -int(b[2])):
        cx = int(x + w / 2)
        if y + h / 2 > frame.shape[0] * 0.76 or any(
            abs(cx - a) < w * 0.7 for a, _, _ in unique
        ):
            continue
        face = cv2.resize(frame[y : y + h, x : x + w], (40, 40))
        unique.append((cx, face, w))
    return unique


def focus(current, previous):
    if not current:
        return None
    if len(current) == 1:
        x, _, _ = current[0]
        # At a table one profile may be missed. Never punch in on an isolated
        # tiny face at the edge, especially while the other guest is talking.
        if abs(x / WIDTH - 0.5) > 0.25:
            return None
        return x / WIDTH
    scores = []
    for x, face, _ in current:
        old = next((f for cx, f, _ in previous if abs(x - cx) < 20), None)
        if old is None:
            return None
        delta = cv2.absdiff(face, old)
        # Discount camera/head movement and keep the wide shot when ambiguous.
        score = delta[25:36, 7:33].mean() - delta[7:22, 7:33].mean()
        scores.append((score, x))
    scores.sort(reverse=True)
    if scores[0][0] >= 3 and scores[0][0] - scores[1][0] >= 2:
        return scores[0][1] / WIDTH
    return None


def shots(samples, duration):
    """Vote per second. Require consistent evidence before changing framing."""
    result = []
    for i in range(0, len(samples), RATE):
        window = [x for x in samples[i : i + RATE] if x is not None]
        if len(window) < 2:
            continue
        center = statistics.median(window)
        if sum(abs(x - center) < 0.09 for x in window) < 2:
            continue
        a, b = i / RATE, min(duration, i / RATE + 1)
        if b <= a:
            continue
        if result and result[-1][1] == a and abs(result[-1][2] - center) < 0.085:
            result[-1][1] = b
        else:
            result.append([a, b, round(center, 4)])
    return tuple(tuple(s) for s in result if s[1] - s[0] >= 1)


def choose(source, start, end, width, height):
    if width <= height:
        return Reframe(
            "vertical" if width / height <= 0.573 else "blurfit",
            reason="Hochformat beibehalten",
        )
    try:
        root = Path(cv2.data.haarcascades)
        detectors = [
            cv2.CascadeClassifier(str(root / f"haarcascade_{kind}.xml"))
            for kind in ("frontalface_default", "profileface")
        ]
        if any(c.empty() for c in detectors):
            return Reframe("blurfit", reason="Gesichtsmodelle fehlen · Gesamtbild")
        h = round(height * WIDTH / width)
        cmd = [
            ff._bin("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-ss",
            str(start),
            "-t",
            str(end - start),
            "-i",
            str(source),
            "-an",
            "-vf",
            f"fps={RATE},scale={WIDTH}:{h},format=gray",
            "-f",
            "rawvideo",
            "-",
        ]
        raw = subprocess.run(cmd, check=True, capture_output=True, timeout=180).stdout
        samples, previous = [], []
        for frame in np.frombuffer(raw, np.uint8).reshape(-1, h, WIDTH):
            current = faces(frame, *detectors)
            samples.append(focus(current, previous))
            previous = current
        segments = shots(samples, end - start)
        if segments:
            return Reframe(
                "speaker",
                reason=f"Sprecherzoom · {len(segments)} Ausschnitte",
                segments=segments,
            )
        return Reframe("blurfit", reason="Keine eindeutige Person · Gesamtbild")
    except (AttributeError, cv2.error, ValueError, OSError, subprocess.SubprocessError):
        return Reframe("blurfit", reason="Zoom nicht verfügbar · Gesamtbild")
