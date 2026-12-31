"""Speech to word-level timestamps with faster-whisper (plan §6.2 step 2).

Output format (JSON, cached next to the asset):
  {"language": "en", "words": [{"w": "Hello", "s": 0.12, "e": 0.40}, ...],
   "segments": [{"text": "...", "s": 0.1, "e": 3.2}, ...]}
A campaign-provided transcript (.srt/.vtt) can be used instead; words are spread evenly
across each cue in that case.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..config import get_settings


class TranscriptionUnavailable(RuntimeError):
    pass


def transcribe(media: Path, model_size: str | None = None, log=print,
               language: str | None = None, vad: bool = True, *,
               focus_mix: bool = False, allow_fallback: bool = True,
               window: tuple[float, float] | None = None, models: dict | None = None,
               on_segment=None, on_stage=None) -> dict:
    """vad=False for speech under loud music: the voice filter drops it as non-speech."""
    st = get_settings()
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:  # pragma: no cover
        raise TranscriptionUnavailable(
            "faster-whisper is not installed: pip install -e .[whisper], or supply a transcript file") from e

    # Decode each requested span independently. Never join unrelated speech.
    if on_stage:
        on_stage("Audio lesen")
    opts = {"window": window} if window is not None else {}
    if focus_mix:
        opts["focus_mix"] = True
    audio = _decode_16k_mono(media, **opts)
    if models is None:
        models = {}
    sizes = [model_size or st.whisper_model]
    if allow_fallback:
        for fallback in ("base", "tiny"):
            if fallback not in sizes:
                sizes.append(fallback)
    last_err: Exception | None = None
    for size in sizes:
        try:
            log(f"transcribing with faster-whisper '{size}' on {st.whisper_device}/{st.whisper_compute}")
            key = (size, st.whisper_device, st.whisper_compute)
            if key not in models:
                if on_stage:
                    on_stage(f"Modell {size} laden")
                models[key] = WhisperModel(size, device=st.whisper_device, compute_type=st.whisper_compute)
            model = models[key]
            if on_stage:
                on_stage(f"Whisper {size}")
            segments, info = model.transcribe(audio, word_timestamps=True, vad_filter=vad,
                                              language=language, condition_on_previous_text=vad)
            words, segs = [], []
            for seg in segments:
                if on_segment:
                    on_segment(seg.end)
                if not vad and getattr(seg, "no_speech_prob", 0) > 0.6 and seg.avg_logprob < -1.0:
                    continue                    # music the model guessed words for
                segs.append({"text": seg.text.strip(), "s": round(seg.start, 3), "e": round(seg.end, 3)})
                for w in seg.words or []:
                    token = w.word.strip()
                    if token:
                        words.append({"w": token, "s": round(w.start, 3), "e": round(w.end, 3),
                                      "p": round(getattr(w, "probability", 1.0) or 1.0, 3)})
            return {"language": info.language, "model": size, "words": words, "segments": segs,
                    "fallback": size != sizes[0]}
        except Exception as e:  # noqa: BLE001 - try the next smaller model
            last_err = e
            log(f"  '{size}' failed: {e}")
    raise TranscriptionUnavailable(f"all whisper models failed: {last_err}")


def _decode_16k_mono(media: Path, *, focus_mix: bool = False,
                     window: tuple[float, float] | None = None):
    """Decode with ffmpeg (not PyAV) into the float32 16 kHz mono array Whisper expects."""
    import subprocess

    import numpy as np

    from .ffmpeg import _bin
    # This filter only touches the mono recognition buffer, never the published audio.
    filters = ["-af", "highpass=f=110:p=2,equalizer=f=2500:t=q:w=1:g=3,"
               "lowpass=f=7400,dynaudnorm=f=120:g=9:m=8:p=0.9"] if focus_mix else []
    seek, limit = [], []
    if window is not None:
        start, end = window
        if not 0 <= start < end:
            raise ValueError("invalid transcription window")
        seek = ["-ss", f"{start:.3f}"]
        limit = ["-t", f"{end - start:.3f}"]
    proc = subprocess.run([_bin("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
                           *seek, "-i", str(media), *limit, "-vn", *filters, "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                          capture_output=True)
    if proc.returncode != 0:
        raise TranscriptionUnavailable(f"ffmpeg could not decode audio: {proc.stderr[-300:]!r}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


_TS = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{3})")


def _secs(m: re.Match) -> float:
    h, mi, s, ms = (int(x) for x in m.groups())
    return h * 3600 + mi * 60 + s + ms / 1000


def load_subtitles(path: Path, language: str | None = None) -> dict:
    """Parse .srt / .vtt into the transcript format."""
    text = path.read_text(encoding="utf-8", errors="replace")
    words, segs = [], []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        lines = [ln for ln in block.strip().split("\n") if ln.strip()]
        ts_line = next((ln for ln in lines if "-->" in ln), None)
        if not ts_line:
            continue
        stamps = list(_TS.finditer(ts_line))
        if len(stamps) < 2:
            continue
        s, e = _secs(stamps[0]), _secs(stamps[1])
        body = " ".join(lines[lines.index(ts_line) + 1:])
        body = re.sub(r"<[^>]+>", "", body).strip()
        if not body:
            continue
        segs.append({"text": body, "s": s, "e": e})
        toks = body.split()
        step = (e - s) / max(len(toks), 1)
        for i, tok in enumerate(toks):
            words.append({"w": tok, "s": round(s + i * step, 3), "e": round(s + (i + 1) * step, 3), "p": 1.0})
    return {"language": language, "model": "subtitles", "words": words, "segments": segs}


def save(transcript: dict, path: Path) -> None:
    path.write_text(json.dumps(transcript, ensure_ascii=False), encoding="utf-8")


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))
