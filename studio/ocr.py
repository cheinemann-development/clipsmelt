"""Read the burned-in text back from the finished MP4. Local model, no network."""

import logging
import re
import unicodedata
from difflib import SequenceMatcher
from functools import cache

import cv2
import numpy as np

from . import rework


@cache
def engine():
    """RapidOCR ships its recognition model inside the package."""
    try:
        from rapidocr import RapidOCR

        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        return RapidOCR(params={"Global.log_level": "error"})
    except Exception:  # noqa: BLE001 - optional component, reported as an open check
        return None


def fold(text):
    text = unicodedata.normalize("NFKD", text.casefold().replace("ß", "ss"))
    return re.sub(r"[^a-z0-9]", "", text)


def lines(image, several=False):
    result = engine()(image, use_det=several, use_cls=False)
    return " ".join(result.txts or ()) if result is not None else ""


def isolate(image):
    """Bright lettering as dark text on white. Helps on busy footage."""
    b, g, r = cv2.split(image.astype(np.int16))
    white = np.minimum(np.minimum(b, g), r) > 195
    lime = (g > 162) & (g - r > 24) & (g - b > 65)
    mask = np.where(white | lime, 0, 255).astype(np.uint8)
    return cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR)


def closeness(a, b):
    return SequenceMatcher(None, fold(a), fold(b)).ratio()


def spans(path):
    """Distinct caption lines with start and end on screen."""
    groups = []
    for line in path.read_text("utf-8").splitlines():
        if not line.startswith("Dialogue: 0,"):
            continue
        fields = line.split(",", 9)
        start, end = (
            sum(float(v) * 60**i for i, v in enumerate(reversed(t.split(":"))))
            for t in fields[1:3]
        )
        text = re.sub(r"\{[^}]*\}", "", fields[9])
        if groups and groups[-1][2] == text and start - groups[-1][1] < 0.02:
            groups[-1][1] = end
        else:
            groups.append([start, end, text])
    return [(a, b, text) for a, b, text in groups if b - a >= 0.07]


def captions(path):
    return [((a + b) / 2, text) for a, b, text in spans(path)]


def misspelt(text, job):
    """A readable spelling close to a confirmed name, as it is burned into the picture."""
    for token in text.split():
        hit = rework.near(token, job.get("rules", {}).get("terms", []))
        if hit and hit[1] < 1.0 and rework.certain(token, hit):
            return [re.sub(r"\W", "", token).upper(), hit[0]]
    return None


def read(path, job, fps, cap_area, hook_area):
    if engine() is None:
        return None
    wanted = [
        (t, text, cap_area, False) for t, text in captions(path.parent / "captions.ass")
    ]
    if job.get("hook"):
        wanted.append((1.0, job["hook"], hook_area, True))
    wanted.sort(key=lambda w: w[0])
    terms = {fold(t) for t in job.get("rules", {}).get("terms", []) if len(fold(t)) > 3}
    unreadable = []
    video = cv2.VideoCapture(str(path))
    try:
        at = -1
        frame = None
        for t, text, area, several in wanted:
            if not fold(text):
                continue
            target = round(t * fps)
            while at < target:
                if not video.grab():
                    break
                at += 1
                frame = None
            if frame is None:
                ok, frame = video.retrieve()
                if not ok:
                    frame = None
                    continue
            image = frame[area]
            best, score, all_seen = "", -1.0, []
            for variant in (image, isolate(image)):
                seen = lines(variant, several)
                all_seen.append(seen)
                ratio = closeness(seen, text)
                if ratio > score:
                    best, score = seen, ratio
                if score > 0.95:
                    break
            names = [n for n in terms if n in fold(text)]
            if score < 0.72 or any(n not in fold(best) for n in names):
                unreadable.append(
                    {"t": round(t, 2), "expected": text, "read": best[:80]}
                )
                # Two independent readings with the same wrong name are evidence, not noise.
                wrong = [misspelt(v, job) for v in all_seen]
                if len(wrong) > 1 and wrong[0] and wrong[0] == wrong[1]:
                    unreadable[-1]["name"] = wrong[0]
    finally:
        video.release()
    return {"count": len(wanted), "unreadable": unreadable}
