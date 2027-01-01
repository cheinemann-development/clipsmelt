"""Edit decisions of one clip: words, removed passages and framing.

A clean copy of the chosen passage (scene.mp4) and edit.json stay in the clip
folder. Every correction is rendered from these two files, so neither the
original recording nor another Whisper run is needed.
"""

import json
import re
import unicodedata
import uuid
from difflib import SequenceMatcher

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from clipagent.media import tighten

from .accounts import Problem

FPS = 30
MARGIN = 0.04
FILLERS = {"um", "uh", "äh", "ähm", "hm", "hmm", "like", "also", "so"}
# A speaker who corrects himself must keep the correction.
CORRECTIONS = {
    "no", "sorry", "actually", "rather", "mean", "correction", "wait", "not",
    "nein", "sorry", "eigentlich", "vielmehr", "meine", "korrektur", "quatsch", "nicht", "moment",
}  # fmt: skip
QUALIFIERS = {
    "over", "under", "about", "around", "nearly", "almost", "than", "least", "most", "roughly",
    "über", "unter", "etwa", "rund", "fast", "als", "mindestens", "höchstens", "knapp", "circa",
}  # fmt: skip
NUMBER_WORDS = re.compile(
    r"\d|^(?:one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand|million|billion"
    r"|eins|zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn|hundert|tausend|millionen|milliarden?)$"
)


class Word(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False, extra="ignore")
    w: str = Field(min_length=1, max_length=80)
    s: float = Field(ge=0, le=200)
    e: float = Field(gt=0, le=200)


class Shot(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False, extra="forbid")
    start: float = Field(ge=0, le=200)
    end: float = Field(gt=0, le=200)
    x: float | None = Field(default=None, ge=0, le=1)


def plain(token):
    text = unicodedata.normalize("NFKC", token).casefold().replace("’", "'")
    return re.sub(r"[^\w$€£%']", "", text)


def load(folder):
    try:
        data = json.loads((folder / "edit.json").read_text("utf-8"))
        if not (folder / data.get("scene_file", "scene.mp4")).is_file():
            raise FileNotFoundError
        return data
    except (OSError, ValueError):
        raise Problem(
            "Schnittdaten fehlen. Dieser Clip stammt aus einer älteren Version oder wurde bereinigt. Bitte neu schneiden."
        ) from None


def store(folder, edit):
    temp = folder / "edit.tmp"
    temp.write_text(json.dumps(edit, ensure_ascii=False), encoding="utf-8")
    temp.replace(folder / "edit.json")


def words_from(raw, duration):
    try:
        words = [w.model_dump() for w in TypeAdapter(list[Word]).validate_python(raw)]
    except ValidationError:
        raise Problem(
            "Untertitel ungültig. Texte und Zeiten der Wörter prüfen."
        ) from None
    words.sort(key=lambda w: w["s"])
    for i, word in enumerate(words):
        word["w"] = " ".join(word["w"].split())
        if re.search(r"[{}<>\\\x00-\x1f]", word["w"]) or not word["w"]:
            raise Problem(
                "Untertitel dürfen keine Steuer- oder Formatzeichen enthalten."
            )
        if word["e"] <= word["s"] or word["e"] > duration + 0.25:
            raise Problem(f"Zeitangabe bei „{word['w']}“ liegt außerhalb des Clips.")
        if i and word["s"] < words[i - 1]["e"] - 0.02:
            raise Problem(
                f"„{words[i - 1]['w']}“ und „{word['w']}“ überschneiden sich zeitlich."
            )
    if not words or len(words) > 2000:
        raise Problem("Mindestens ein Untertitel ist erforderlich.")
    return words


def shots_from(raw, duration):
    try:
        shots = [s.model_dump() for s in TypeAdapter(list[Shot]).validate_python(raw)]
    except ValidationError:
        raise Problem("Bildausschnitt ungültig. Zeiten und Position prüfen.") from None
    shots.sort(key=lambda s: s["start"])
    for i, shot in enumerate(shots):
        shot["end"] = min(shot["end"], duration)
        if shot["end"] <= shot["start"] or (
            i and shot["start"] < shots[i - 1]["end"] - 1e-6
        ):
            raise Problem("Bildausschnitte überschneiden sich oder sind leer.")
    if len(shots) > 100:
        raise Problem("Höchstens 100 Bildausschnitte pro Clip.")
    return shots


# --- timeline -----------------------------------------------------------------


def keep(duration, removed):
    """Remaining parts on whole video frames."""
    parts, at = [], 0.0
    for a, b in sorted(removed):
        a, b = round(a * FPS) / FPS, round(b * FPS) / FPS
        if a - at > 1 / FPS:
            parts.append((at, a))
        at = max(at, b)
    if duration - at > 1 / FPS:
        parts.append((at, duration))
    return parts


def moved(t, parts):
    return sum(min(max(t - a, 0.0), b - a) for a, b in parts)


def unmoved(t, parts):
    """Inverse of `moved`: position in the uncut scene for a position in the clip."""
    for a, b in parts:
        if t <= b - a:
            return a + max(0.0, t)
        t -= b - a
    return parts[-1][1] if parts else 0.0


def move_words(words, parts, lead=0.0):
    result = []
    for word in words:
        middle = (word["s"] + word["e"]) / 2
        if not any(a <= middle <= b for a, b in parts):
            continue
        s, e = moved(word["s"], parts) + lead, moved(word["e"], parts) + lead
        if e - s >= 0.03:
            result.append(dict(word, s=round(s, 3), e=round(e, 3)))
    return result


def move_segments(segments, parts, lead=0.0):
    result = []
    for a, b, x in segments:
        s, e = moved(a, parts) + lead, moved(b, parts) + lead
        if e - s > 0.2:
            result.append((round(s, 3), round(e, 3), x))
    return tuple(result)


def merge_framing(auto, manual):
    """A manual decision always wins inside its interval, including the wide shot."""
    result = []
    for a, b, x in auto:
        pieces = [(a, b)]
        for shot in manual:
            pieces = [
                piece
                for s, e in pieces
                for piece in ((s, min(e, shot["start"])), (max(s, shot["end"]), e))
                if piece[1] - piece[0] > 0.2
            ]
        result.extend((s, e, x) for s, e in pieces)
    result.extend((s["start"], s["end"], s["x"]) for s in manual if s["x"] is not None)
    return tuple(sorted(result))


def active_cuts(edit):
    return [(c["start"], c["end"]) for c in edit["cuts"] if c["applied"]]


def length(edit):
    return sum(b - a for a, b in keep(edit["duration"], active_cuts(edit)))


# --- suggestions --------------------------------------------------------------


def _entry(kind, start, end, text, reason, clear):
    return {
        "id": uuid.uuid4().hex[:12],
        "kind": kind,
        "start": round(start, 3),
        "end": round(end, 3),
        "text": text,
        "reason": reason,
        "clear": clear,
        "applied": False,
    }


def _tokens(words):
    """Grouped amounts such as „$4 million“ count as several spoken words."""
    out = []
    for i, word in enumerate(words):
        out.extend((i, t) for t in (plain(p) for p in word["w"].split()) if t)
    return out


def repetitions(words):
    """Repeated starts. Never removes a self-correction or the qualifier of an amount."""
    tokens = _tokens(words)
    result, i = [], 0
    while i < len(tokens):
        found = None
        for n in range(min(8, (len(tokens) - i) // 2), 1, -1):
            first = [t for _, t in tokens[i : i + n]]
            for gap in range(4):
                j = i + n + gap
                if [t for _, t in tokens[j : j + n]] != first:
                    continue
                between = [t for _, t in tokens[i + n : j]]
                a, b = tokens[i][0], tokens[j][0]
                last, final = tokens[i + n - 1][0], tokens[j + n - 1][0]
                # Only cut between whole caption words.
                if last >= b or (i and tokens[i - 1][0] == a):
                    continue
                if b and tokens[j - 1][0] == b:
                    continue
                qualifier = any(t in QUALIFIERS for t in between)
                if not all(t in FILLERS or t in QUALIFIERS for t in between):
                    continue
                if words[b]["s"] - words[last]["e"] > 1.5:
                    continue
                found = (n, a, b, last, final, between, qualifier, first, j)
                break
            if found:
                break
        if not found:
            i += 1
            continue
        n, a, b, last, final, between, qualifier, first, j = found
        before = tokens[i - 1][1] if i else ""
        number = any(NUMBER_WORDS.search(t) for t in first)
        ended = re.search(r"[.,!?;:]$", words[last]["w"])
        keep_first = before in QUALIFIERS and not qualifier
        if keep_first:
            start, end = words[last]["e"] + 0.02, words[final]["e"] + 0.02
        else:
            start = words[a]["s"] - MARGIN
            if a:
                start = max(start, words[a - 1]["e"])
            end = words[b]["s"] - MARGIN
            if qualifier:
                # Keep the later phrase together with its qualifier.
                q = next(i2 for i2, t in tokens[i + n : j] if t in QUALIFIERS)
                end = words[q]["s"] - MARGIN
        if end - start > 0.1:
            clear = n >= 3 and not number and not ended and not keep_first
            phrase = " ".join(w["w"] for w in words[a : last + 1])
            result.append(
                _entry(
                    "repeat",
                    max(0, start),
                    end,
                    phrase,
                    f"„{phrase}“ wird zweimal angesetzt."
                    + (
                        f" Der Zusatz „{before}“ bleibt erhalten." if keep_first else ""
                    ),
                    clear,
                )
            )
        i = j
    return result


def pauses(words, duration, heard):
    """A silent gap may still show a reaction. Therefore only ever a suggestion."""
    result = []
    for left, right in zip(words, words[1:]):
        a, b = left["e"], right["s"]
        if b - a < 1.0 or any(min(b, e) - max(a, s) > 0.15 for s, e in heard):
            continue
        result.append(
            _entry(
                "pause",
                a + 0.25,
                b - 0.2,
                f"Pause nach „{left['w']}“",
                f"{b - a:.1f} s ohne Sprache. Im Bild auf Reaktionen achten.",
                False,
            )
        )
    return result


def uncaptioned(words, duration, heard, limit=0.3):
    """Audible voice without a caption, for example a short reaction."""
    spans = [(w["s"] - 0.15, w["e"] + 0.2) for w in words]
    result = []
    for a, b in heard:
        rest = [(a, b)]
        for s, e in spans:
            rest = [
                p
                for x, y in rest
                for p in ((x, min(y, s)), (max(x, e), y))
                if p[1] - p[0] > 0
            ]
        result.extend(
            (round(x, 2), round(min(y, duration), 2)) for x, y in rest if y - x >= limit
        )
    return result


def listen(path):
    """Passages with a voice that is about as loud as the conversation."""
    sound = tighten._sound(path)
    spans = tighten.voices(sound)
    return tighten.heard(sound, spans) if spans else []


def suggest(words, duration, heard, low, rap=False, auto=True):
    if rap:
        return []
    found = repetitions(words) + pauses(words, duration, heard)
    found.sort(key=lambda s: s["start"])
    clean, left = [], duration
    for item in found:
        if clean and item["start"] < clean[-1]["end"]:
            continue
        size = item["end"] - item["start"]
        if auto and item["clear"] and left - size >= low:
            item["applied"] = True
            left -= size
        clean.append(item)
    return clean


# --- glossary -----------------------------------------------------------------


def near(token, terms):
    """Return (term, ratio) when a word is almost, but not exactly, a protected name."""
    core = re.sub(r"[^\w]", "", token)
    low = core.casefold()
    if len(low) < 4:
        return None
    best = None
    for term in terms:
        target = re.sub(r"[^\w]", "", term)
        if low == target.casefold():
            return (term, 1.0) if core != target and not core.isupper() else None
        # „Higgsfields“ or „Higgsfield's“ is an inflection, not a misspelling.
        if low.startswith(target.casefold()) and len(low) - len(target) <= 2:
            return None
        if len(target) < 4 or abs(len(target) - len(low)) > 2:
            continue
        ratio = SequenceMatcher(None, low, target.casefold()).ratio()
        if (
            ratio >= 0.72
            and low[0] == target[0].casefold()
            and (best is None or ratio > best[1])
        ):
            best = (term, ratio)
    return best


def certain(token, hit):
    """Short names resemble ordinary words, so only long ones are corrected directly."""
    return hit[1] == 1.0 or (hit[1] >= 0.8 and len(re.sub(r"\W", "", token)) >= 7)


def respell(token, term):
    match = re.fullmatch(r"(\W*)(.*?)((?:['’]s)?\W*)", token)
    return match[1] + term.lstrip("@#") + match[3]


def pairs(aliases):
    """„Hicksfield=Higgsfield“ as confirmed by a person."""
    result = {}
    for entry in aliases:
        wrong, _, term = entry.partition("=")
        if plain(wrong) and term.strip():
            result[plain(wrong)] = term.strip()
    return result


def glossary(words, terms, aliases=()):
    """Certain corrections only. The recognised word stays in `was` and can be restored."""
    edits, known = [], pairs(aliases)
    for word in words:
        if word.get("intended"):
            continue
        hit = near(word["w"], terms)
        bare = plain(re.sub(r"['’]s\W*$", "", word["w"]))
        term = known.get(bare) or (hit[0] if hit and certain(word["w"], hit) else None)
        if term:
            new = respell(word["w"], term)
            if new != word["w"]:
                edits.append(f"{word['w']} → {new}")
                word.setdefault("was", word["w"])
                word.update(w=new, by="Alias" if bare in known else "Wörterbuch")
    return edits
