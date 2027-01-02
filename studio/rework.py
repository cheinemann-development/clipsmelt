"""Edit decisions of one clip: words, removed passages and framing.

A clean copy of the chosen passage (scene.mp4) and edit.json stay in the clip
folder. Every correction is rendered from these two files, so neither the
original recording nor another Whisper run is needed.
"""

import hashlib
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


def figure(token):
    """`plain`, but a point or comma inside a figure stays: 1.5 is not 15."""
    kept = re.sub(
        r"(?<=\d)[.,](?=\d)", lambda m: "_p_" if m[0] == "." else "_c_", token
    )
    return plain(kept).replace("_p_", ".").replace("_c_", ",")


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


def unmoved(t, parts, end=False):
    """Inverse of `moved`: position in the uncut scene for a position in the clip.

    The picture at a joint is the first one of the part that follows. The end of a
    passage at a joint is the last moment of the part before it.
    """
    for a, b in parts:
        if t < b - a - 1e-9 or (end and t <= b - a + 1e-9):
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


PLAN = 1


def plan(edit, lead=0.0):
    """The one cut list of a version.

    Picture, sound, word times, captions, zooms, the notice and every later check
    read the same parts and the same lead. Whole frames only, so nothing drifts.
    """
    parts = keep(edit["duration"], active_cuts(edit))
    frames = [(round(a * FPS), round(b * FPS)) for a, b in parts]
    at = 0
    for a, b in frames:
        if a < at or b <= a:
            raise Problem("Schnittliste fehlerhaft: Teile überlappen oder sind leer.")
        at = b
    body = {
        "version": PLAN,
        "fps": FPS,
        "lead": round(lead * FPS),
        "frames": [list(f) for f in frames],
    }
    body["id"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[
        :16
    ]
    return body


def parts_of(plan):
    return [(a / plan["fps"], b / plan["fps"]) for a, b in plan["frames"]]


def place(t, plan):
    """Scene time to time in the finished clip."""
    return moved(t, parts_of(plan)) + plan["lead"] / plan["fps"]


def origin(t, plan, end=False):
    """Time in the finished clip back to the scene. `end`: `t` closes a passage."""
    return unmoved(t - plan["lead"] / plan["fps"], parts_of(plan), end)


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


CURRENCY = {"dollar", "dollars", "euro", "euros", "usd", "eur", "bucks"}


def _tokens(words):
    """(first word, token, last word). „ten thousand“ and „$10,000“ are the same amount."""
    from . import claims

    flat = []
    for i, word in enumerate(words):
        flat.extend((i, t) for t in (figure(p) for p in word["w"].split()) if t)
    out, k = [], 0
    while k < len(flat):
        i, token = flat[k]
        bare = token.strip("$€£%'")
        value = claims.parse(bare) if bare else None
        pronoun = bare in ("one", "eins", "null", "zero")
        if value is None and bare in claims.ONES:
            value = float(claims.ONES[bare])
        j = k + 1
        while (
            value is not None
            and j < len(flat)
            and flat[j][1] in claims.SCALES
            and len(flat[j][1]) > 2
        ):
            value *= claims.SCALES[flat[j][1]]
            j += 1
        if value is None or (pronoun and j == k + 1):
            out.append((i, token, i))
            k += 1
            continue
        out.append((i, f"#{value:g}", flat[j - 1][0]))
        k = j
    return out


def inflected(token, other):
    """„format“ said again as „formats“: a corrected ending, not another word."""
    other = other[0] if other else ""
    short, long = sorted((token, other), key=len)
    return (
        len(short) >= 4 and short[0].isalpha()
        and 0 < len(long) - len(short) <= 2 and long.startswith(short)
    )  # fmt: skip


def _amount(token):
    return token.startswith("#") and float(token[1:]) >= 100


def repetitions(words, turns=()):
    """Repeated starts. Never removes a self-correction or the qualifier of an amount.

    Only a plain false start is `clear`. An amount, a change of speaker or words that
    only a second recognition found make it a suggestion a person compares.
    """
    tokens = _tokens(words)
    result, i = [], 0
    while i < len(tokens):
        found = None
        low = 0 if _amount(tokens[i][1]) else 1
        for n in range(min(8, (len(tokens) - i) // 2), low, -1):
            first = [t for _, t, _ in tokens[i : i + n]]
            for gap in range(4):
                j = i + n + gap
                again = [t for _, t, _ in tokens[j : j + n]]
                if again != first and not (
                    n > 1 and again[:-1] == first[:-1] and inflected(first[-1], again[-1:])
                ):  # fmt: skip
                    continue
                between = [t for _, t, _ in tokens[i + n : j]]
                a, b = tokens[i][0], tokens[j][0]
                last, final = tokens[i + n - 1][2], tokens[j + n - 1][2]
                # Only cut between whole caption words.
                if last >= b or (i and tokens[i - 1][2] == a):
                    continue
                if b and tokens[j - 1][2] == b:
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
        after = tokens[j + n][1] if j + n < len(tokens) else ""
        number = any(t.startswith("#") or NUMBER_WORDS.search(t) for t in first)
        # „it's definitely over … over $10,000“: the limit belongs to the amount behind it.
        number = number or (first[-1] in QUALIFIERS and after.startswith("#"))
        ended = re.search(r"[.,!?;:]$", words[last]["w"])
        keep_first = before in QUALIFIERS and not qualifier
        turn = any(words[last]["e"] - 0.2 <= t <= words[b]["s"] + 0.2 for t in turns)
        unsure = any(
            w.get("recovered") or w.get("retimed") for w in words[a : final + 1]
        )
        if keep_first:
            start, end = words[last]["e"] + 0.02, words[final]["e"] + 0.02
        else:
            start = words[a]["s"] - MARGIN
            if a:
                start = max(start, words[a - 1]["e"])
            end = words[b]["s"] - MARGIN
            if qualifier:
                # Keep the later phrase together with its qualifier.
                q = next(i2 for i2, t, _ in tokens[i + n : j] if t in QUALIFIERS)
                end = words[q]["s"] - MARGIN
        if end - start > 0.1:
            clear = (
                n >= 3
                and not number
                and not ended
                and not keep_first
                and not turn
                and not unsure
                and tokens[j + n - 1][1] == first[-1]
            )
            phrase = " ".join(w["w"] for w in words[a : last + 1])
            reason = f"„{phrase}“ wird zweimal angesetzt."
            if keep_first:
                reason += f" Der Zusatz „{before}“ bleibt erhalten."
            if turn:
                reason += " Dazwischen wechselt der Sprecher."
            if unsure:
                reason += " Ein Anlauf stammt aus der zweiten Erkennung."
            entry = _entry("repeat", max(0, start), end, phrase, reason, clear)
            stays = words[a : last + 1] if keep_first else words[b : final + 1]
            entry["evidence"] = [w["ids"][0] for w in stays if w.get("ids")]
            result.append(entry)
        i = j
    return result


OPENERS = {"and", "but", "so", "because", "or", "und", "aber", "also", "weil", "oder"}
# Somebody announces a question. What follows belongs to the next subject.
ASKING = re.compile(
    r"^(?:(?:so|and|but|okay|ok|now|well|alright|great|also|und|aber|gut) )*"
    r"(?:(?:can|could|may) i (?:just |quickly )?ask|let me ask|i (?:want|wanted) to ask|i(?:'d| would) (?:like|love) to ask"
    r"|(?:my |the |one |a )?(?:next|last|final|other) question|(?:can|darf|kann) ich (?:\w+ ){0,3}fragen"
    r"|ich (?:möchte|wollte|würde) (?:\w+ ){0,3}fragen|(?:meine |die )?(?:nächste|letzte) frage)"
)
OPENING = re.compile(
    r"(?:(?:so|and|but|okay|ok|now|well|also|und|aber) )*"
    r"(?:what|how|why|who|when|where|which|do|does|did|is|are|was|were|can|could|would|will|have|has"
    r"|was|wie|warum|wer|wann|wo|welche[rs]?|ist|sind|hast|hat|kann|kannst|könn\w+|würd\w+) "
)
# „…, right?“ closes a statement. It does not ask anything new.
TAGS = {"right", "yeah", "okay", "ok", "huh", "no", "oder", "ne", "gell", "richtig"}


def sentence_spans(tokens):
    """[(first, last)] of the sentences in a list of caption words."""
    spans, first = [], 0
    for i, token in enumerate(tokens):
        if re.search(r"[.!?…][\"'“”»)]*$", token) or i + 1 == len(tokens):
            spans.append((first, i))
            first = i + 1
    return spans


def asks(tokens):
    """Whether these words are a question or announce one. A tag behind a statement is none."""
    bare = [plain(t) for t in tokens]
    if ASKING.match(" ".join(t for t in bare if t)):
        return True
    ends = bool(tokens) and "?" in tokens[-1]
    return ends and not (bare[-1] in TAGS and len(bare) > 1)


def tail_question(words, turns=()):
    """A question at the very end that nobody answers any more. None without one.

    `sure`: somebody announces it, or another speaker asks it. A closing question without
    such a sign may be rhetorical, so a person decides.
    """
    tokens = [w["w"] for w in words]
    spans = []
    for a, b in sentence_spans(tokens):
        # A recogniser often leaves out the full stop. A clear break or an announced
        # question behind it starts a new sentence all the same.
        for i in range(a + 1, b + 1):
            gap = words[i]["s"] - words[i - 1]["e"]
            rest = " ".join(plain(t) for t in tokens[i : b + 1] if plain(t))
            announced = (gap >= 0.2 or tokens[i][:1].isupper()) and b - i < 14 and ASKING.match(rest)  # fmt: skip
            # A pause inside a question does not begin another one: „what would you … tell him?“
            if announced or gap >= 0.6 and OPENING.match(rest):
                spans.append((a, i - 1))
                a = i
        spans.append((a, b))
    k = len(spans)
    # The first words of an unfinished sentence behind a question belong to it.
    if k > 1 and not re.search(r"[.!?…]", tokens[-1]):
        a, b = spans[-1]
        if b - a < 4 and not asks(tokens[a : b + 1]) and asks(tokens[spans[-2][0] : a]):
            k -= 1
    first = k
    while first and asks(tokens[spans[first - 1][0] : spans[first - 1][1] + 1]):
        first -= 1
    if first == k or not first:
        return None
    at = spans[first][0]
    said = [
        " ".join(plain(t) for t in tokens[a : b + 1] if plain(t))
        for a, b in spans[first:k]
    ]
    turn = any(words[at - 1]["e"] - 0.2 <= t <= words[at]["s"] + 0.2 for t in turns)
    return {
        "at": at,
        "s": words[at]["s"],
        "sure": turn or any(ASKING.match(t) for t in said),
        "text": " ".join(tokens[at:]),
    }


def lead_in(words, begin=0.0, low=0.0, duration=0.0):
    """A first sentence that hangs on the one before. Offered, never applied alone."""
    rest = [w for w in words if w["s"] >= begin - 0.05]
    if len(rest) < 8 or plain(rest[0]["w"]) not in OPENERS:
        return None
    for i, word in enumerate(rest[:14]):
        if not re.search(r"[.!?]$", word["w"]) or i + 1 >= len(rest):
            continue
        end = rest[i + 1]["s"] - MARGIN
        if end - begin > 6 or duration - end < low or end - word["e"] < 0:
            return None
        text = " ".join(w["w"] for w in rest[: i + 1])
        return _entry(
            "start",
            begin,
            end,
            text,
            f"Der Clip beginnt mit „{text[:60]}“ und hängt am Satz davor. "
            f"Danach folgt „{' '.join(w['w'] for w in rest[i + 1 : i + 5])} …“.",
            False,
        )
    return None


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
    """Passages with a voice that is about as loud as the conversation.

    The speech detector misses short exclamations such as a single „Wow“. Sound that
    is as loud as the talking therefore counts as audible too. Whether it is a word
    is decided by a recognition of that passage or by a person, never assumed.
    """
    sound = tighten._sound(path)
    spans = tighten.voices(sound)
    if not spans:
        return []
    found = tighten.heard(sound, spans)
    loud = [
        p for p in tighten.loud_parts(sound, found or spans, 6.0) if p[1] - p[0] >= 0.25
    ]
    return tighten._merge([*found, *loud], 0.0)


def suggest(
    words, duration, heard, low, rap=False, auto=True, *, turns=(), extra=(), snap=None
):
    """`snap` moves a border to the nearest quiet moment of the sound, if there is one."""
    if rap:
        return []
    found = [*extra, *repetitions(words, turns), *pauses(words, duration, heard)]
    if snap:
        for item in found:
            if item["kind"] == "repeat":
                a, b = snap(item["start"]), snap(item["end"])
                # A border never moves into a neighbouring caption word.
                if b - a > 0.1 and not any(
                    min(w["e"], b) - max(w["s"], a) > 0.02
                    and not item["start"] - 0.01 <= (w["s"] + w["e"]) / 2 <= item["end"]
                    for w in words
                ):
                    item.update(start=round(max(0.0, a), 3), end=round(b, 3))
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
