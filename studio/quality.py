"""Measure the active MP4, not just flags in the job. Text recognition runs locally."""

import re
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np

from clipagent.media import ffmpeg as ff

from . import briefing, hearing, media, ocr, polish, rework
from .accounts import Problem


def sound(path, length):
    data = subprocess.run(
        [
            ff._bin("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(path),
            "-t",
            str(length),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "8000",
            "-f",
            "s16le",
            "-",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    ).stdout
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768


def audible(signal):
    return len(signal) >= 800 and np.mean(signal**2) > 1e-7


def voice_present(audio, voice):
    audio = audio[:80800]
    reference = sound(voice, 10)
    if not audible(reference) or len(audio) < len(reference):
        return False
    # Match the waveform even if AAC encoding added a small delay.
    match = cv2.matchTemplate(audio[None, :], reference[None, :], cv2.TM_CCORR_NORMED)
    return float(match.max()) > 0.35


def notice_level(audio, voice, offset):
    """Is the spoken notice clearly above the conversation at its place? None without a reference."""
    reference = sound(voice, 10)
    start = max(0, round(offset * 8000) - 800)
    part = audio[start : start + len(reference) + 1600]
    if not audible(reference) or len(part) < len(reference):
        return None
    match = cv2.matchTemplate(part[None, :], reference[None, :], cv2.TM_CCORR_NORMED)
    at = int(match.argmax())
    window = part[at : at + len(reference)]
    gain = float(window @ reference) / float(reference @ reference)
    said, rest = gain * reference, window - gain * reference
    return 10 * np.log10((np.mean(said**2) + 1e-12) / (np.mean(rest**2) + 1e-12))


def notice_place(audio, voice):
    """Where the spoken notice really sits in the finished mix: (start, end) of its sound."""
    reference = sound(voice, 10)
    head = audio[: 8000 * 12]
    if not audible(reference) or len(head) < len(reference):
        return None
    match = cv2.matchTemplate(head[None, :], reference[None, :], cv2.TM_CCORR_NORMED)
    if float(match.max()) <= 0.35:
        return None
    at = int(match.argmax()) / 8000
    said = hearing.audible(voice) or (0.0, len(reference) / 8000)
    return round(at + said[0], 2), round(at + said[1], 2)


_spoken = {}


def speech(path, job):
    """Recognise the finished sound again and compare it with the captions on screen.

    The render plan alone cannot show a second start that the first recognition
    dropped. None: nothing to compare. „open“: no local speech model, so a person
    has to listen.
    """
    # Delivered captions are compared as well: they say nothing about a second
    # start that is still in the sound.
    if job.get("demo") or job.get("profile") == "rap" or not job.get("timeline"):
        return None
    key = job.get("base_hash") or str(path)
    try:
        if key not in _spoken:
            if len(_spoken) > 8:
                _spoken.clear()
            _spoken[key] = media.hear_all(path, job)
        words, model = _spoken[key]
    except media.SILENT:
        return {"open": "Lokales Sprachmodell nicht verfügbar."}
    span = job.get("voice_span")
    ignore = [(span[0] - 0.15, span[1] + 0.15)] if span else []
    talk = [
        w for w in words if not any(a <= (w["s"] + w["e"]) / 2 <= b for a, b in ignore)
    ]
    if not talk:
        # Captions without a single recognised word of the conversation prove nothing.
        return {"open": "Im fertigen Ton wurde kein Gespräch erkannt."}
    lines = ocr.spans(path.parent / "captions.ass")
    result = {
        "model": model,
        "words": len(talk),
        "issues": hearing.compare(words, lines, job["timeline"], ignore),
    }
    # The aim for single amounts is stricter than the fault. Small deviations are only noted.
    near = [i for i in hearing.leads(talk, job["timeline"]) if abs(i["lead"]) <= 0.5]
    if near:
        result["leads"] = near
    return result


def intact(path):
    """Decode every picture and every sound once. A cut off or damaged file fails here."""
    done = subprocess.run(
        [
            ff._bin("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(path),
            "-map",
            "0",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        timeout=600,
    )
    return done.returncode == 0 and not done.stderr.strip()


def streams(info):
    """Start and length of both tracks, for the synchronicity check."""
    found = {}
    for entry in info.raw["streams"]:
        kind = entry.get("codec_type")
        if kind in ("video", "audio") and kind not in found:
            found[kind] = (
                float(entry.get("start_time") or 0),
                float(entry.get("duration") or info.duration),
            )
    return found


def empty_zooms(path, segments, rate=5):
    """Look at every zoom several times per second. Short misses count as well."""
    root = Path(cv2.data.haarcascades)
    detectors = [
        cv2.CascadeClassifier(str(root / f"haarcascade_{k}.xml"))
        for k in ("frontalface_default", "profileface")
    ]
    video, found = cv2.VideoCapture(str(path)), []
    try:
        fps = video.get(cv2.CAP_PROP_FPS) or 30
        for a, b in segments:
            seen, missed = 0, []
            count = max(2, round((b - a) * rate))
            for i in range(count):
                t = a + (b - a) * (i + 0.5) / count
                video.set(cv2.CAP_PROP_POS_FRAMES, round(t * fps))
                ok, frame = video.read()
                if not ok:
                    continue
                gray = cv2.cvtColor(cv2.resize(frame, (360, 640)), cv2.COLOR_BGR2GRAY)
                hit = any(
                    len(d.detectMultiScale(image, 1.12, 4, minSize=(30, 30)))
                    for d, image in (
                        (detectors[0], gray),
                        (detectors[1], gray),
                        (detectors[1], cv2.flip(gray, 1)),
                    )
                )
                seen += hit
                if not hit:
                    missed.append(t)
            if missed and seen < 0.6 * count:
                found.append(
                    {
                        "start": round(a, 2),
                        "end": round(b, 2),
                        "seen": seen,
                        "samples": count,
                    }
                )
    finally:
        video.release()
    return found


def logo_present(frame, logo, position):
    h, w = logo.shape[:2]
    x = (1080 - w) // 2
    y = briefing.POSITIONS[position]
    alpha = logo[:, :, 3].astype(np.float32) / 255
    # Pixels must fall in the range attainable after alpha compositing.
    mask = alpha > max(0.15, alpha.max() * 0.8)
    if not mask.any():
        return False
    lower = logo[:, :, :3] * alpha[:, :, None]
    upper = lower + (1 - alpha[:, :, None]) * 255
    for dx in (0, -1):
        region = frame[y : y + h, x + dx : x + dx + w].astype(np.float32)
        diff = np.maximum(lower - region, region - upper)
        if np.mean(np.maximum(diff[mask], 0)) < 26:
            return True
    return False


def caption_samples(path):
    def seconds(value):
        h, m, s = value.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)

    times = []
    previous_end = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Dialogue: 0,"):
            _, start, end, *_ = line.split(",", 4)
            if seconds(start) < previous_end:
                raise ValueError("Überlappende Untertitel")
            previous_end = seconds(end)
            if seconds(end) - seconds(start) >= 0.07:
                times.append((seconds(start) + seconds(end)) / 2)
    if not times:
        return []
    return sorted({times[round(i * (len(times) - 1) / 2)] for i in range(3)})


def lime(region):
    b, g, r = cv2.split(region.astype(np.int16))
    return (g > 162) & (g - r > 24) & (g - b > 65)


def reference(subtitles, times, hook, top=350):
    """Render only the sampled ASS glyphs over black, without the source video."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "expected.ass").write_bytes(subtitles.read_bytes())
        pts = "+".join(f"eq(N,{i})*{round(t * 1000)}" for i, t in enumerate(times))
        filters = f"settb=1/1000,setpts='{pts}',subtitles=expected.ass"
        if hook:
            (root / "title.ass").write_text(
                polish.hook_ass(hook, top), encoding="utf-8"
            )
            filters += ",subtitles=title.ass"
        data = subprocess.run(
            [
                ff._bin("ffmpeg"),
                "-v",
                "error",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                "color=black:s=1080x1920",
                "-vf",
                filters,
                "-frames:v",
                str(len(times)),
                "-fps_mode",
                "passthrough",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "bgr24",
                "-",
            ],
            cwd=directory,
            check=True,
            capture_output=True,
            timeout=30,
        ).stdout
    return np.frombuffer(data, np.uint8).reshape(len(times), 1920, 1080, 3)


def matches(actual, expected, region, green=True):
    ref = expected[region]
    image = actual[region]
    if green:
        pixels = lime(ref)
        found = lime(image)
    else:
        pixels = ref.min(axis=2) > 205
        found = image.min(axis=2) > 165
    # Require both the lettering and the dark edge around it, so a solid
    # background of the same colour cannot pass for text.
    border = (cv2.dilate(pixels.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0) & (
        ref.max(axis=2) < 60
    )
    return (
        pixels.sum() >= 12
        and found[pixels].mean() > 0.68
        and border.any()
        and (image[border].max(axis=1) < 105).mean() > 0.5
    )


def inspect(path, job, logo_path=None):
    checks, errors = [], []

    def record(ok, label, error):
        (checks if ok else errors).append(label if ok else error)

    info = ff.probe(path)
    if (
        (info.width, info.height) != (1080, 1920)
        or not info.has_audio
        or not info.fps
        or not job["low"] - 0.1 <= info.duration <= job["high"] + 0.1
    ):
        return {"checks": [], "errors": ["Format, Länge oder Tonspur fehlerhaft."]}
    checks.append("1080 × 1920 · Tonspur")
    if not intact(path):
        return {
            "checks": checks,
            "errors": [
                "Die Videodatei ist beschädigt oder unvollständig. Bitte neu rendern."
            ],
        }
    checks.append("Datei vollständig dekodiert")
    tracks = streams(info)
    record(
        abs(tracks["video"][0] - tracks["audio"][0]) <= 0.1,
        "Bild und Ton beginnen gemeinsam",
        "Bild und Ton beginnen nicht gleichzeitig.",
    )
    audio = sound(path, info.duration)
    record(
        len(audio) >= (info.duration - 0.25) * 8000 and audible(audio),
        "Tonpegel",
        "Ton stumm oder unvollständig.",
    )
    if job.get("voice_error"):
        errors.append(job["voice_error"])
    elif job.get("voice_mixed"):
        record(
            voice_present(audio, path.parent / "voice.wav"),
            "Werbespur im Mix",
            "Werbespur im Mix nicht nachweisbar.",
        )
    notice = placed = None
    if job.get("voice_mixed") and not job.get("lead"):
        level = notice_level(
            audio, path.parent / "voice.wav", job.get("voice_offset", 0)
        )
        notice = "weak" if level is None or level < 3 else "clear"
    if job.get("voice_mixed"):
        # Measured on the finished mix, not taken from the plan.
        placed = notice_place(audio, path.parent / "voice.wav")
        busy = sorted(
            [tuple(v) for v in job.get("voiced") or []]
            + [(w["s"], w["e"]) for w in job.get("timeline") or []]
        )
        if placed and any(
            min(b, placed[1]) - max(a, placed[0]) > 0.05 for a, b in busy
        ):
            notice = "covered"
        elif placed and placed[1] > 10.0:
            notice = "late"
        elif placed and notice is None:
            # Alone in the still opening: found in the mix and free of any speech.
            notice = "clear"
    if (
        job.get("auto_voice")
        and not job.get("voice_mixed")
        and not job.get("voice_error")
    ):
        errors.append("Automatischer Werbehinweis fehlt.")
    times = caption_samples(path.parent / "captions.ass")
    logo = None
    if job.get("logo"):
        logo = cv2.imdecode(
            np.frombuffer(logo_path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED
        )
        if logo is None or logo.ndim != 3 or logo.shape[2] != 4:
            raise ValueError
    # The sound may be a few milliseconds longer than the picture.
    shown = next(
        (
            float(v["duration"])
            for v in info.raw["streams"]
            if v.get("codec_type") == "video" and v.get("duration")
        ),
        info.duration,
    )
    if info.duration - shown > 0.25:
        errors.append("Bild endet deutlich vor dem Ton.")
    start, middle, last = 0.1, info.duration / 2, min(shown, info.duration) - 0.12
    summary = [start, middle, last]
    hook_times = [start, 1.8] if job.get("hook") else []
    samples = sorted(set(summary + times + hook_times))
    place = job.get("layout") or {"caption": 1250, "hook": 350}
    cap_area = np.s_[place["caption"] - 80 : place["caption"] + 80, 75:935]
    hook_area = np.s_[place["hook"] : place["hook"] + 260, 60:1020]
    expected = reference(
        path.parent / "captions.ass", samples, job.get("hook"), place["hook"]
    )
    video = cv2.VideoCapture(str(path))
    try:
        cap_hits = mark_hits = hook_hits = ad_hits = 0
        for t, target in zip(samples, expected, strict=True):
            video.set(cv2.CAP_PROP_POS_FRAMES, round(t * info.fps))
            ok, frame = video.read()
            if not ok or frame.shape[:2] != (1920, 1080):
                raise ValueError
            if t in times and matches(frame, target, cap_area):
                cap_hits += 1
            if t in hook_times and matches(frame, target, hook_area):
                hook_hits += 1
            if t in summary:
                if logo is not None and logo_present(
                    frame, logo, job["rules"]["position"]
                ):
                    mark_hits += 1
                if matches(frame, target, np.s_[145:215, 307:773], green=False):
                    ad_hits += 1
        record(
            bool(times) and cap_hits == len(times),
            "Untertitel",
            "Untertitel in Stichprobe nicht erkannt.",
        )
        if hook_times:
            record(
                hook_hits == len(hook_times),
                "Einstieg",
                "Einstieg im Video nicht erkannt.",
            )
        if logo is not None:
            record(mark_hits == 3, "Logo", "Logo in Stichprobe nicht erkannt.")
        if job["campaign"]["id"] != "local":
            record(ad_hits == 3, "Werbeeinblendung", "Werbeeinblendung nicht erkannt.")
    finally:
        video.release()
    if re.search(r"(?:^|\s)[.,]\d+|[$€£]\s+\d", job["text"]):
        errors.append("Getrennte Zahl im Transkript. Untertitel korrigieren.")
    reading = ocr.read(path, job, info.fps, cap_area, hook_area)
    if reading and not reading["unreadable"]:
        checks.append(f"Text gelesen · {reading['count']} Stellen")
    heard = speech(path, job)
    if heard and not heard.get("open") and not heard["issues"]:
        checks.append(f"Ton und Untertitel stimmen überein · {heard['words']} Wörter")
    zooms = []
    if job.get("speaker_zoom") and not job.get("demo"):
        zooms = empty_zooms(path, zoomed(job))
    if zoomed(job) and not zooms:
        checks.append("Nahaufnahmen zeigen ein Gesicht")
    points = [0.0, *samples, info.duration]
    return {
        "checks": checks,
        "errors": errors,
        "reading": reading,
        "notice": notice,
        "notice_at": placed,
        "speech": heard,
        "zooms": zooms,
        # Single pictures, not a proof for the time in between.
        "coverage": {
            "pictures": [round(t, 2) for t in samples],
            "texts": (reading or {}).get("count", 0),
            "longest_gap": round(
                max(b - a for a, b in zip(points, points[1:], strict=False)), 2
            ),
        },
    }


def zoomed(job):
    """Close-ups of the finished file, chosen automatically or by hand."""
    if not job.get("landscape") or not job.get("scene"):
        return []
    if job.get("plan"):
        parts, lead = rework.parts_of(job["plan"]), job["plan"]["lead"] / rework.FPS
    else:
        # Clips of earlier versions carry no stored cut list.
        removed = [
            (c["start"], c["end"])
            for c in job.get("suggestions") or []
            if c.get("applied")
        ]
        parts, lead = rework.keep(job["scene"], removed), job.get("lead", 0)
    merged = rework.merge_framing(
        [tuple(s) for s in job.get("framed") or []], job.get("shots") or []
    )
    return [(a, b) for a, b, _ in rework.move_segments(merged, parts, lead)]


def audit(path, job, root):
    try:
        logo = briefing.logo_path(root, job["logo"]) if job.get("logo") else None
        return inspect(path, job, logo)
    except (
        OSError,
        ValueError,
        Problem,
        KeyError,
        cv2.error,
        ff.FFmpegError,
        subprocess.SubprocessError,
    ):
        return {
            "checks": [],
            "errors": ["MP4-Prüfung unvollständig. Dateien und FFmpeg prüfen."],
        }
