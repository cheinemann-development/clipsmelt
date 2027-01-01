"""Keep captions, hook and logo away from faces and from the YouTube controls."""

import subprocess
from pathlib import Path

import cv2
import numpy as np

from clipagent.media import ffmpeg as ff
from clipagent.media import render

CAPTIONS = (1250, 1400, 1110)
HOOKS = (350, 600, 820)
LOGO_HEIGHT = 114
# YouTube covers the lower 380 pixels and the column on the right.
SAFE_BOTTOM = 1540
SCALE = 0.5


def faces(path, rf, width, height, duration):
    """Faces in the final 9:16 picture as [time, x, y, w, h]."""
    fps = 2 if duration <= 60 else 1
    graph = render.video_filter(rf, width, height, None).replace(
        "[0:v]", f"[0:v]fps={fps},", 1
    )
    graph = graph.removesuffix("[v]") + f",fps={fps},scale=540:960,format=gray[v]"
    raw = subprocess.run(
        [
            ff._bin("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-filter_complex",
            graph,
            "-map",
            "[v]",
            "-f",
            "rawvideo",
            "-",
        ],  # fmt: skip
        check=True,
        capture_output=True,
        timeout=300,
    ).stdout
    detector = cv2.CascadeClassifier(
        str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml")
    )
    found = []
    for i, frame in enumerate(np.frombuffer(raw, np.uint8).reshape(-1, 960, 540)):
        for x, y, w, h in detector.detectMultiScale(frame, 1.12, 6, minSize=(48, 48)):
            found.append([i / fps, *(float(v) / SCALE for v in (x, y, w, h))])
    # A single hit without a neighbour in time is usually a pattern in the background.
    return [
        f
        for f in found
        if any(
            0 < abs(o[0] - f[0]) <= 1.01 and abs(o[1] - f[1]) + abs(o[2] - f[2]) < f[3]
            for o in found
        )
    ]


def covered(top, bottom, boxes):
    """Share of detected faces that a text band would hide noticeably."""
    if not boxes:
        return 0.0
    hit = sum(
        min(bottom, y + h) - max(top, y) > 0.18 * h and x < 935 and x + w > 75
        for _, x, y, w, h in boxes
    )
    return hit / len(boxes)


def shared(a, b):
    """Overlap of two rectangles (x, y, w, h) as a share of the smaller one."""
    width = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    height = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    return width * height / min(a[2] * a[3], b[2] * b[3])


def elements(place, *, logo=None, notice=False, hook=False):
    """Rectangles that are really used in the 1080 × 1920 picture."""
    found = {"Untertitel": (75, place["caption"] - 80, 860, 160)}
    if notice:
        found["Werbehinweis"] = (307, 145, 466, 70)
    if hook:
        found["Einstieg"] = (60, place["hook"], 960, 230)
    if logo:
        found["Logo"] = tuple(logo)
    return found


def collisions(found):
    """Pairs of fixed elements that cover each other."""
    names = list(found)
    return [
        (a, b)
        for i, a in enumerate(names)
        for b in names[i + 1 :]
        if shared(found[a], found[b]) > 0.02
    ]


def choose(boxes, logo_top=None, lead=0.0):
    def free(top, bottom):
        return logo_top is None or bottom <= logo_top or top >= logo_top + LOGO_HEIGHT

    captions = [y for y in CAPTIONS if free(y - 80, y + 80) and y + 80 <= SAFE_BOTTOM]
    caption = min(captions, key=lambda y: covered(y - 80, y + 80, boxes))
    early = [b for b in boxes if b[0] < 2.1 + lead]
    hooks = [y for y in HOOKS if free(y, y + 230)]
    hook = min(hooks, key=lambda y: covered(y, y + 230, early))
    return {
        "caption": caption,
        "hook": hook,
        "caption_hidden": round(covered(caption - 80, caption + 80, boxes), 2),
        "hook_hidden": round(covered(hook, hook + 230, early), 2),
    }
