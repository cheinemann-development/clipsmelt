"""Cut, reframe to 9:16, caption, overlay, loudness-normalise and encode (plan §6.3)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import captions
from . import ffmpeg as ff
from .reframe import Reframe

OUT_W, OUT_H, FPS = 1080, 1920, 30
TARGET_LUFS, TARGET_TP, TARGET_LRA = -14.0, -1.5, 11.0


@dataclass
class RenderResult:
    path: Path
    duration: float
    reframe: str
    loudness_in: dict


def video_filter(rf: Reframe, src_w: int, src_h: int, subs: str | None) -> str:
    if rf.mode == "speaker" and rf.segments:
        side = min(src_w, src_h) // 2 * 2
        # The unzoomed layer stays available for ambiguous shots and reactions.
        intervals, offsets = [], []
        for a, b, center in rf.segments:
            on = f"gte(t,{a:.3f})*lt(t,{b:.3f})"
            x = max(0, min(src_w - side, round(center * src_w - side / 2)))
            intervals.append(on)
            offsets.append(f"{x}*{on}")
        chain = (f"[0:v]setpts=PTS-STARTPTS,split=3[bg][wide][close];"
                 f"[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                 f"boxblur=12:3,scale={OUT_W}:{OUT_H},setsar=1[blur];"
                 f"[wide]scale={OUT_W}:-2[full];[blur][full]overlay=0:(H-h)/2[scene];"
                 f"[close]crop={side}:{side}:'{'+'.join(offsets)}':0,scale={OUT_W}:{OUT_W}[zoom];"
                 f"[scene][zoom]overlay=0:(H-h)/2:enable='{'+'.join(intervals)}',setsar=1")
    elif rf.mode == "crop":
        cw = int(src_h * 9 / 16) // 2 * 2
        x = int(min(max(rf.center_x * src_w - cw / 2, 0), src_w - cw))
        chain = f"[0:v]crop={cw}:{src_h}:{x}:0,scale={OUT_W}:{OUT_H}:flags=lanczos,setsar=1"
    elif rf.mode == "square":
        # Centre square of a landscape source, full width, on a blurred background: the
        # subject is ~1.8x larger than the plain fit while the frame keeps some context.
        side = min(src_w, src_h) // 2 * 2
        x = int(min(max(rf.center_x * src_w - side / 2, 0), src_w - side))
        chain = (f"[0:v]split=2[bg][fg];"
                 f"[bg]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase,crop={OUT_W}:{OUT_H},"
                 f"boxblur=30:5[bgb];"
                 f"[fg]crop={side}:{side}:{x}:0,scale={OUT_W}:{OUT_W}:flags=lanczos[fgs];"
                 f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1")
    elif rf.mode == "stack":
        # Promo footage with the app's screen in a left panel. While the panel shows: panel on top
        # (centred on the card line), the footage beside it below. Otherwise: full-height 9:16 crop.
        half = OUT_H // 2
        cw = int(src_h * 9 / 16) // 2 * 2
        fx = int(min(max(rf.center_x * src_w - cw / 2, 0), src_w - cw))
        pw = int(src_w * rf.panel_frac) // 2 * 2
        ph = int(pw * half / OUT_W) // 2 * 2
        py = int(min(max(src_h * 0.5 - ph / 2, 0), src_h - ph))
        bh = src_h
        bw = min(int(bh * OUT_W / half) // 2 * 2, src_w - pw)
        bh = int(bw * half / OUT_W) // 2 * 2
        bx = pw + (src_w - pw - bw) // 2
        by = (src_h - bh) // 2
        full = f"[0:v]crop={cw}:{src_h}:{fx}:0,scale={OUT_W}:{OUT_H}:flags=lanczos,setsar=1"
        if not rf.segments:
            chain = full
        else:
            on = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in rf.segments)
            chain = (f"[0:v]split=3[fa][ta][ba];"
                     f"[fa]crop={cw}:{src_h}:{fx}:0,scale={OUT_W}:{OUT_H}:flags=lanczos,setsar=1[full];"
                     f"[ta]crop={pw}:{ph}:0:{py},scale={OUT_W}:{half}:flags=lanczos,setsar=1[top];"
                     f"[ba]crop={bw}:{bh}:{bx}:{by},scale={OUT_W}:{half}:flags=lanczos,setsar=1[bot];"
                     f"[top][bot]vstack[stk];"
                     f"[full][stk]overlay=0:0:enable='{on}'")
    elif rf.mode == "vertical":
        chain = (f"[0:v]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase:flags=lanczos,"
                 f"crop={OUT_W}:{OUT_H},setsar=1")
    else:  # blurred-background fit; blurring a small copy looks the same and is several times faster
        chain = (f"[0:v]split=2[bg][fg];"
                 f"[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                 f"boxblur=12:3,scale={OUT_W}:{OUT_H},setsar=1[bgb];"
                 f"[fg]scale={OUT_W}:-2:flags=lanczos[fgs];"
                 f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1")
    return f"{chain},fps={FPS}" + (f",subtitles={subs}" if subs else "") + "[v]"


def render(src: Path, start: float, end: float, words: list[dict], out_dir: Path, rf: Reframe,
           src_w: int, src_h: int, rules: dict, has_audio: bool = True, burn_captions: bool = True,
           out_name: str = "clip.mp4", *, logo: Path | None = None, logo_y: int = 222) -> RenderResult:
    """Render one clip into out_dir/clip.mp4. ffmpeg runs with cwd=out_dir so the
    subtitles filter gets a plain relative path (no Windows drive-letter escaping)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    overlays = list(rules.get("required_on_screen_text") or [])
    dur = end - start
    cut = ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src.resolve())]
    if burn_captions:
        captions.build(words, start, end, out_dir / "captions.ass",
                       font=rules.get("caption_font", "Arial"),
                       accent=rules.get("caption_accent", "#FFD400"),
                       mask_profanity=rules.get("mask_profanity", True),
                       overlays=overlays, watermark=rules.get("watermark", ""),
                       words_per_caption=int(rules.get("caption_words", 1)),
                       safe_layout=rules.get("safe_layout", False),
                       safe_y=int(rules.get("caption_y", 1250)),
                       sentences=bool(rules.get("caption_sentences", False)),
                       min_show=0.5 if rules.get("caption_sentences") else 0.0)

    measured: dict = {}
    af: list[str] = []
    if has_audio:
        chain, measured = loudness_chain(cut)
        af = ["-af", f"{chain},aresample=48000"]

    vf = video_filter(rf, src_w, src_h, "captions.ass" if burn_captions else None)
    if logo is not None:
        cut += ["-i", str(logo.resolve())]
        vf = vf.removesuffix("[v]") + (
            f"[base];[base][1:v]overlay=x=(W-w)/2:y={int(logo_y)}:eof_action=repeat:repeatlast=1[v]"
        )
    args = [*cut, "-filter_complex", vf, "-map", "[v]"]
    if has_audio:
        args += ["-map", "0:a:0", *af, "-c:a", "aac", "-b:a", "160k", "-ar", "48000"]
    args += ["-c:v", "libx264", "-profile:v", "high", "-preset", os.environ.get("RENDER_PRESET", "medium"), "-crf", "20",
             "-pix_fmt", "yuv420p", "-r", str(FPS), "-fps_mode", "cfr", "-movflags", "+faststart", out_name]
    ff.ffmpeg(*args, cwd=out_dir)
    out = out_dir / out_name
    return RenderResult(out, ff.probe(out).duration, rf.mode, measured)


def _measure(cut: list[str], chain: str | None) -> dict:
    af = (chain + "," if chain else "") + \
        f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}:print_format=json"
    proc = ff.ffmpeg(*cut, "-vn", "-af", af, "-f", "null", "-")
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", proc.stderr, re.DOTALL)
    return json.loads(m.group(0)) if m else {}


def _lufs(d: dict) -> float | None:
    try:
        v = float(d.get("input_i"))
        return None if v == float("-inf") else v
    except (TypeError, ValueError):
        return None


def loudness_chain(cut: list[str], tolerance: float = 1.0, max_iter: int = 4) -> tuple[str, dict]:
    """Audio filter that lands the clip at TARGET_LUFS with true peak <= TARGET_TP.

    1. Natural two-pass linear loudnorm (keeps dynamics) when it reaches the target.
    2. Otherwise (very peaky audio that loudnorm can't lift under the peak ceiling): light
       compression + gain + limiter, re-measuring and correcting the gain each pass.
    """
    first = _measure(cut, None)
    li = _lufs(first)
    if li is None:
        return f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}", first
    natural = (f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}"
               f":measured_I={first['input_i']}:measured_TP={first['input_tp']}"
               f":measured_LRA={first['input_lra']}:measured_thresh={first['input_thresh']}"
               f":offset={first['target_offset']}:linear=true")
    got = _lufs(_measure(cut, natural))
    if got is not None and abs(got - TARGET_LUFS) <= tolerance:
        return natural, {**first, "method": "loudnorm", "result_i": got}
    gain = TARGET_LUFS - li
    chain = natural
    for _ in range(max_iter):
        chain = (f"acompressor=threshold=-30dB:ratio=6:attack=1:release=120:knee=4,"
                 f"volume={gain:.2f}dB,alimiter=limit=0.79:attack=2:release=60:level=false")
        got = _lufs(_measure(cut, chain))
        if got is None:
            break
        if abs(got - TARGET_LUFS) <= tolerance:
            break
        gain += TARGET_LUFS - got
    return chain, {**first, "method": "compress+limit", "gain_db": round(gain, 2), "result_i": got}


def thumbnail(clip: Path, out: Path, at: float = 1.0) -> Path:
    ff.ffmpeg("-ss", f"{at:.2f}", "-i", str(clip), "-frames:v", "1", "-vf", "scale=270:-2", str(out))
    return out


def level(video, tolerance: float = 1.0) -> float:
    """Bring a video back to the target loudness, picture untouched. Cutting the quiet parts makes the average louder,
    the final step plays one-channel sound on both speakers (3 dB more), and added sounds can raise it too.
    Returns the change in dB."""
    now = ff.loudness(video).get("integrated")
    if now is None or now < -50 or abs(TARGET_LUFS - now) <= tolerance:
        return 0.0
    gain = TARGET_LUFS - now
    out = video.with_name(video.stem + "_level.mp4")
    ff.ffmpeg("-y", "-i", str(video), "-map", "0:v", "-map", "0:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
              "-af", f"volume={gain:.2f}dB" + (",alimiter=limit=0.79:attack=2:release=60:level=false" if gain > 0 else ""),
              "-movflags", "+faststart", str(out))
    out.replace(video)
    return gain
