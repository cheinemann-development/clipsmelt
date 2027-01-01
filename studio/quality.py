"""Measure the active MP4, not just flags in the job. Text recognition runs locally."""

import re
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np

from clipagent.media import ffmpeg as ff

from . import briefing, ocr, polish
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
    return {"checks": checks, "errors": errors, "reading": reading}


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
