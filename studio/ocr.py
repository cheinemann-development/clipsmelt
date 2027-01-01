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
        # Readable from the very first picture, not only in the middle of its time.
        wanted.append((0.0, job["hook"], hook_area, True))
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


# --- a finished MP4 without any project data --------------------------------------


def boxes(image):
    """Every text of a picture with its place: [(text, x, y, x2, y2)]."""
    result = engine()(image)
    if result is None or not result.txts:
        return []
    found = []
    for text, box in zip(result.txts, result.boxes, strict=False):
        xs, ys = [float(p[0]) for p in box], [float(p[1]) for p in box]
        found.append((text.strip(), min(xs), min(ys), max(xs), max(ys)))
    return sorted(found, key=lambda f: (round(f[2] / 40), f[1]))


def _grouped(readings, step):
    """Consecutive pictures with about the same text become one line with all its readings."""
    lines = []
    for t, text in readings:
        last = lines[-1] if lines else None
        if (
            last
            and t - last["end"] <= step * 1.6
            and max(closeness(text, v) for v in last["variants"]) >= 0.7
        ):
            last["end"] = t
            if text not in last["variants"]:
                last["variants"].append(text)
            last["count"][text] = last["count"].get(text, 0) + 1
        else:
            lines.append({"start": t, "end": t, "variants": [text], "count": {text: 1}})
    return [
        {
            "start": round(line["start"], 2),
            "end": round(line["end"] + step, 2),
            "text": max(line["count"], key=line["count"].get),
            "variants": line["variants"],
        }
        for line in lines
    ]


def timeline(path, step=0.1, opening=4.0, every=2.0):
    """Read the burned-in texts of an MP4 by time: captions, the opening and fixed overlays.

    Nothing but the file is used, so an export can be checked without its project.
    Captions are the large upper-case lines in the lower half, overlays are texts that
    stay in the upper part for the whole clip, the opening is a text there that goes away.
    """
    if engine() is None:
        return None
    video = cv2.VideoCapture(str(path))
    captions_read, tops, at, want, index = [], [], 0, 0.0, 0
    try:
        fps = video.get(cv2.CAP_PROP_FPS) or 30
        while video.grab():
            t = at / fps
            at += 1
            if t + 1e-6 < want:
                continue
            want += step
            ok, frame = video.retrieve()
            if not ok or frame.shape[0] < 1600:
                continue
            band = frame[1000:1560]
            found = [
                b
                for b in boxes(band)
                if b[4] - b[2] >= 40 and b[0] == b[0].upper() and fold(b[0])
            ]
            if found:
                captions_read.append((t, " ".join(b[0] for b in found)))
            if t < opening or index % max(1, round(every / step)) == 0:
                tops.append((t, boxes(frame[:960])))
            index += 1
        length = at / fps
    finally:
        video.release()
    seen = []  # [text, y, first, last, times, box]
    for t, items in tops:
        for text, x, y, x2, y2 in items:
            if not fold(text):
                continue
            hit = next(
                (
                    s
                    for s in seen
                    if abs(s["y"] - y) < 30 and closeness(s["text"], text) >= 0.7
                ),
                None,
            )
            if hit:
                hit["times"].append(t)
            else:
                seen.append({"text": text, "y": round(y), "box": [round(v) for v in (x, y, x2, y2)], "times": [t]})  # fmt: skip
    late = [t for t, _ in tops if t >= opening]
    static, passing = [], []
    for item in seen:
        later = [t for t in item["times"] if t >= opening]
        share = len(later) / len(late) if late else 1.0
        entry = {
            "text": item["text"],
            "y": item["y"],
            "box": item["box"],
            "first": round(item["times"][0], 2),
            "last": round(item["times"][-1], 2),
            "share": round(share, 2),
        }
        (static if share >= 0.8 else passing).append(entry)
    early = sum(1 for t, _ in tops if t < opening)
    for item in passing:
        item["samples"] = len([t for t in next(s for s in seen if s["text"] == item["text"] and s["y"] == item["y"])["times"] if t < opening])  # fmt: skip
    return {
        "step": step,
        "duration": round(length, 3),
        "captions": _grouped(captions_read, step),
        "static": static,
        "passing": [p for p in passing if p["first"] < opening and p["samples"] >= 3],
        "early_samples": early,
    }
