"""Burned-in captions as .ass subtitles from word timestamps (plan §6.3).

2-4 words on screen, the active word highlighted, inside the 9:16 safe area (above the
platform UI at the bottom, below the top bar).
"""
from __future__ import annotations

import re
from pathlib import Path

PROFANITY = {"fuck", "fucking", "fucked", "shit", "bitch", "cunt", "motherfucker", "asshole", "dick"}

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,2,90,90,{margin_v},1
Style: Tag,{font},44,&H00FFFFFF,&H00FFFFFF,&H00000000,&H78000000,-1,0,0,0,100,100,0,0,3,3,0,8,60,60,150,1
Style: Word,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,9,4,5,0,0,0,1
Style: Mark,{font},34,&H90FFFFFF,&H90FFFFFF,&H90000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,3,50,50,330,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def ts(t: float) -> str:
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def ass_color(hex_rgb: str) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", " ")


PROFANE_ROOTS = ("fuck", "shit", "bitch", "cunt", "asshole")


def mask(word: str) -> str:
    core = re.sub(r"[^a-z]", "", word.lower())
    if (core in PROFANITY or any(r in core for r in PROFANE_ROOTS)) and len(word) > 2:
        return word[0] + "*" * (len(word) - 2) + word[-1]
    return word


def chunk_words(words: list[dict], max_words: int = 4, max_gap: float = 0.6,
                max_chars: int = 22, sentences: bool = False) -> list[list[dict]]:
    """sentences=True: a line never runs across the end of a sentence, so a short "Wow!" stands alone."""
    chunks: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        if cur and (len(cur) >= max_words or w["s"] - cur[-1]["e"] > max_gap
                    or len(" ".join(x["w"] for x in cur + [w])) > max_chars
                    or (sentences and cur[-1]["w"].rstrip("\"')”“").endswith((".", "!", "?", "…")))):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


WORD_SIZE = 92
# Every caption word is centred here in every clip (1080x1920), whatever is behind it: the lower middle, just above
# the low title and above the app's price box when that sits at the bottom.
CAPTION_X, CAPTION_Y = 540, 1180


def build(words: list[dict], clip_start: float, clip_end: float, path: Path, *,
          font: str = "Arial", size: int = 86, accent: str = "#FFD400", margin_v: int = 560,
          uppercase: bool = True, mask_profanity: bool = True, overlays: list[str] | None = None,
          watermark: str = "", words_per_caption: int = 1, safe_layout: bool = False,
          safe_y: int = 1250, sentences: bool = False, min_show: float = 0.0) -> Path:
    """Write an .ass file; times are relative to clip_start."""
    inside = [w for w in words if w["e"] > clip_start and w["s"] < clip_end]
    lines = [HEADER.format(font=font, size=size, margin_v=margin_v)]
    hl = ass_color(accent)
    if words_per_caption <= 1:          # reference look: one heavy white word, black outline
        size = WORD_SIZE
        lines[0] = HEADER.format(font=font if font != "Arial" else "Arial Black", size=size, margin_v=margin_v)
    chunks = chunk_words(inside, max_words=max(1, words_per_caption), sentences=sentences)
    for ci, chunk in enumerate(chunks):
        next_start = chunks[ci + 1][0]["s"] if ci + 1 < len(chunks) else None
        tokens = []
        for w in chunk:
            t = mask(w["w"]) if mask_profanity else w["w"]
            tokens.append(esc(t.upper() if uppercase else t))
        for k, w in enumerate(chunk):
            start = max(w["s"], clip_start) - clip_start
            end = (chunk[k + 1]["s"] if k + 1 < len(chunk) else w["e"] + 0.15)
            if k + 1 == len(chunk):             # a short interjection stays long enough to read
                end = max(end, max(chunk[0]["s"], clip_start) + min_show)
            if next_start is not None:          # never show two caption lines at once
                end = min(end, next_start)
            end = min(end, clip_end) - clip_start
            if end <= start:
                continue
            if safe_layout:
                # A stable baseline for one- and two-token captions. Leave the right rail clear.
                joined = " ".join(tokens)
                width = sum(1 if ch in "MW@%" else 0.38 if ch in " .,'!I" else 0.74 for ch in joined)
                pixels = min(size, int(800 / max(1, width)))
                text = "".join(
                    (r"{\c" + (hl if i == k else "&H00FFFFFF&") + "}" + tok)
                    + (" " if i + 1 < len(tokens) else "")
                    for i, tok in enumerate(tokens)
                )
                style = r"{\an5\pos(505," + str(int(safe_y)) + r")\fs" + str(pixels) + "}"
                lines.append(f"Dialogue: 0,{ts(start)},{ts(end)},Cap,,0,0,0,,{style}{text}\n")
                continue
            elif len(tokens) == 1:   # one word at a time, always in the same place
                text = f"{{\\pos({CAPTION_X},{CAPTION_Y})\\fscx112\\fscy112\\t(0,70,\\fscx100\\fscy100)}}{tokens[0]}"
                lines.append(f"Dialogue: 0,{ts(start)},{ts(end)},Word,,0,0,0,,{text}\n")
                continue
            else:
                text = " ".join(f"{{\\c{hl}}}{tok}{{\\c&H00FFFFFF&}}" if i == k else tok
                                for i, tok in enumerate(tokens))
            lines.append(f"Dialogue: 0,{ts(start)},{ts(end)},Cap,,0,0,0,,{text}\n")
    dur = clip_end - clip_start
    for i, line in enumerate(overlays or []):
        lines.append(f"Dialogue: 1,{ts(0)},{ts(dur)},Tag,,0,0,{150 + i * 70},,{esc(line)}\n")
    if watermark:
        lines.append(f"Dialogue: 1,{ts(0)},{ts(dur)},Mark,,0,0,0,,{esc(watermark)}\n")
    path.write_text("".join(lines), encoding="utf-8")
    return path
