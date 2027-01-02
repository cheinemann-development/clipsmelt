"""What is really audible, measured on the sound and on short, separate recognitions.

A transcript only describes the sound. A gap in the text does not prove a pause, and a
recogniser that reads a whole clip at once tends to smooth a repeated start away.
Everything here starts from the level of the decoded sound or from words that were
recognised in short, bounded windows. Nothing is derived from a file name or a fixed
second.
"""

import re
import subprocess
from difflib import SequenceMatcher

import numpy as np

from clipagent.media import ffmpeg as ff
from clipagent.media import tighten

from . import claims, ocr, rework

RATE = tighten.RATE
STEP = 0.01
# Distance between the spoken notice and any syllable of the conversation.
SAFETY = 0.15
NOTICES = {"en": ("paid", "promotion"), "de": ("bezahlte", "werbung")}
HESITATIONS = {"uh", "um", "äh", "ähm", "hm", "hmm", "mhm", "eh"}
# Short words two recognitions often hear differently. Alone they prove no missing caption.
SMALL = {
    "a", "an", "the", "is", "are", "am", "to", "of", "in", "on", "and", "or", "so", "we", "i", "it", "at", "as", "be",
    "do", "s", "der", "die", "das", "und", "ist", "zu", "es", "ein", "wir", "ich", "im", "da", "ja",
}  # fmt: skip


def samples(path):
    return tighten._sound(path)


def envelope(sound):
    """Level in dB for every hundredth of a second."""
    n = int(RATE * STEP)
    k = len(sound) // n
    if not k:
        return np.zeros(0, np.float32)
    return 20 * np.log10(np.sqrt((sound[: k * n].reshape(k, n) ** 2).mean(1)) + 1e-5)


def talking(db, spans=()):
    """Typical level of the conversation, measured inside the spoken passages."""
    if not len(db):
        return -100.0
    at = (np.arange(len(db)) + 0.5) * STEP
    inside = np.zeros(len(db), bool)
    for a, b in spans:
        inside |= (at >= a) & (at <= b)
    pool = db[inside] if inside.any() else db[db > db.max() - 30]
    return float(np.percentile(pool, 65))


def quiet(db, t, radius=0.12, depth=8.0):
    """The nearest clearly quieter moment around t. Without one, t stays where it is."""
    i = round(t / STEP)
    a, b = max(0, i - round(radius / STEP)), min(len(db), i + round(radius / STEP) + 1)
    if not 0 <= i < len(db) or b - a < 3:
        return t
    smooth = np.convolve(np.pad(db, 1, mode="edge"), np.ones(3) / 3, mode="valid")
    j = a + int(np.argmin(smooth[a:b]))
    if smooth[i] - smooth[j] < depth:
        return t
    return round((j + 0.5) * STEP, 3)


def cut_in(db, level, within=1.1):
    """Sound that is already running at the first picture, up to its first real break.

    Returns (middle of the break, next onset) or None when the clip starts quietly
    or the first passage runs on without a break.
    """
    if len(db) < 60 or db[:3].max() < level - 14:
        return None
    low = db[: round(within / STEP)] < level - 16
    i = 0
    while i < len(low):
        if not low[i]:
            i += 1
            continue
        j = i
        while j < len(low) and low[j]:
            j += 1
        if j - i >= 4 and i >= 5 and j < len(low):
            return round((i + j) / 2 * STEP, 3), round(j * STEP, 3)
        i = j
    return None


def hard_starts(db, level, quiet=-85.0, least=8, until=12.0):
    """Sound that jumps out of digital silence and breaks off again: [(start, break, next onset)].

    A still opening in front of the talk is digitally silent. A clean first word follows
    the room tone of its recording, the rest of a cut word is loud at once.
    """
    found, run = [], 0
    for i, value in enumerate(db[: round(until / STEP)]):
        if value < quiet:
            run += 1
            continue
        if run >= least:
            part = cut_in(db[i:], level)
            if part:
                at = i * STEP
                found.append(
                    (round(at, 2), round(at + part[0], 2), round(at + part[1], 2))
                )
        run = 0
    return found


def calm(db, level, t, depth=6.0):
    """Whether a cut at t meets a moment that is clearly quieter than the talk."""
    i = round(t / STEP)
    part = db[max(0, i - 2) : i + 3]
    return not len(part) or float(part.min()) < level - depth


def voice(sound, a, b):
    """Pitch in Hz and the spread of energy over the speech bands of one short passage."""
    part = sound[int(a * RATE) : int(b * RATE)]
    size, hop = int(0.04 * RATE), int(0.02 * RATE)
    if len(part) < 4 * size:
        return None
    frames = np.stack([part[i : i + size] for i in range(0, len(part) - size, hop)])
    energy = np.sqrt((frames**2).mean(1))
    frames = frames[energy > max(0.3 * float(np.percentile(energy, 90)), 1e-4)]
    if len(frames) < 4:
        return None
    frames = frames * np.hanning(size)
    spectrum = np.abs(np.fft.rfft(frames, 2 * size)) ** 2
    near = np.fft.irfft(spectrum)[:, :size]
    low, high = RATE // 380, RATE // 65
    lag = near[:, low:high].argmax(1) + low
    clear = near[np.arange(len(near)), lag] / (near[:, 0] + 1e-12) > 0.35
    pitch = float(np.median(RATE / lag[clear])) if clear.sum() >= 4 else None
    edges = np.geomspace(150, 6500, 21) * 2 * size / RATE
    bands = np.array(
        [
            spectrum[:, int(x) : max(int(x) + 1, int(y))].sum()
            for x, y in zip(edges, edges[1:], strict=False)
        ]
    )
    bands = np.log10(bands + 1e-9)
    return pitch, bands - bands.mean()


def same_voice(sound, one, two):
    """True or False when two passages clearly have the same or another speaker, else None."""
    first, second = voice(sound, *one), voice(sound, *two)
    if not first or not second:
        return None
    alike = float(np.corrcoef(first[1], second[1])[0, 1])
    if first[0] and second[0]:
        apart = abs(np.log2(first[0] / second[0]))
        # A doubled or halved pitch is a slip of the measurement, not another person.
        apart = min(apart, abs(apart - 1))
        if apart > 0.5 or (apart > 0.3 and alike < 0.8):
            return False
        if apart < 0.2 and alike > 0.85:
            return True
    return None if alike > 0.6 else False


def audible(path):
    """First and last moment of real sound in a recording, such as the spoken notice."""
    db = envelope(samples(path))
    if not len(db):
        return None
    loud = np.flatnonzero(db > max(db.max() - 35, -55))
    if not len(loud):
        return None
    return round(float(loud[0] * STEP), 3), round(float((loud[-1] + 1) * STEP), 3)


# --- the transcript against the sound ---------------------------------------


def plausible(word):
    """Longest time a caption word can take when spoken."""
    text = rework.plain(word["w"])
    digits = sum(c.isdigit() for c in text)
    return 1.0 + 0.3 * digits if digits else 0.5 + 0.13 * len(text)


def stretched(words, heard):
    """Caption words that span more sound than they hold, or a silence in their middle."""
    found = []
    for i, word in enumerate(words):
        a, b = word["s"], word["e"]
        inside = sorted(
            (max(a, s), min(b, e)) for s, e in heard if min(b, e) - max(a, s) > 0.05
        )
        if not inside:
            continue
        edges = [a, *(x for span in inside for x in span), b]
        silence = max(edges[k + 1] - edges[k] for k in range(0, len(edges), 2))
        if b - a > plausible(word) or (silence >= 0.3 and b - a > 0.6):
            found.append(i)
    return found


def suspects(words, heard, duration):
    """Short passages worth a second, separate recognition."""
    spans = list(rework.uncaptioned(words, duration, heard, 0.2))
    spans += [(words[i]["s"], words[i]["e"]) for i in stretched(words, heard)]
    merged = tighten._merge(
        [(max(0.0, a - 0.6), min(duration, b + 0.5)) for a, b in spans], 0.3
    )
    # A long passage without captions needs a person, not another guess.
    return [(round(a, 3), round(b, 3)) for a, b in merged if 0.3 <= b - a <= 12]


def breaks(words, db, level, longest=0.9, least=0.12):
    """Words that hold a real break inside: a second start was read into one word.

    Returns [(index, moment of the break)]. A recogniser that reads on smooths „file
    format, file formats“ into one long word. Its own break gives it away.
    """
    found = []
    for i, word in enumerate(words):
        if word["e"] - word["s"] < longest:
            continue
        a, b = round((word["s"] + 0.2) / STEP), round((word["e"] - 0.1) / STEP)
        best = run = end = 0
        for k in range(a, min(b, len(db))):
            run = run + 1 if db[k] < level - 14 else 0
            if run > best:
                best, end = run, k
        if best * STEP >= least:
            found.append((i, round((end - best / 2) * STEP, 2)))
    return found


def halves(words, i, at, duration, reach=3):
    """The two windows around a break, each long enough to recognise its own start."""
    first, last = max(0, i - reach), min(len(words) - 1, i + reach)
    while first < i and words[first + 1]["s"] - words[first]["e"] > 0.6:
        first += 1
    while last > i and words[last]["s"] - words[last - 1]["e"] > 0.6:
        last -= 1
    left = (max(0.0, words[first]["s"] - 0.1), at)
    right = (at, min(duration, words[last]["e"] + 0.15))
    return (first, last), left, right


def deepen(words, db, level, duration, hear):
    """Read every word with a break inside once more, both sides on their own.

    `hear(start, end)` returns recognised words. The new reading only counts when it
    still holds the words around the break, otherwise the place stays as it was.
    Returns (words, places that stayed unclear).
    """
    words, unclear, done = [dict(w) for w in words], [], []
    for _ in range(12):
        open_ = [b for b in breaks(words, db, level) if not any(abs(b[1] - d) < 0.2 for d in done)]  # fmt: skip
        if not open_:
            break
        i, at = open_[0]
        done.append(at)
        (first, last), left, right = halves(words, i, at, duration)
        got = [w for span in (left, right) for w in hear(*span)]
        before = canon(" ".join(w["w"] for w in words[first : last + 1]))
        after = canon(" ".join(w["w"] for w in whole(got)))
        kept = sum(any(alike(b, a) for a in after) for b in before)
        if not got or kept < 0.7 * len(before) or len(after) <= len(before):
            unclear.append([words[i]["s"], words[i]["e"]])
            continue
        words[first : last + 1] = [dict(w, split=True) for w in whole(got)]
    return sorted(words, key=lambda w: w["s"]), unclear


def key(text):
    return " ".join(canon(text))


def merge(words, found, flagged=()):
    """Add separately recognised words where the captions are empty.

    Existing words keep text and place. Only a stretched word takes the measured
    time of the same word. Nothing is invented: every added word was recognised.
    """
    words = [dict(w) for w in words]
    for f in found:
        for i in flagged:
            w = words[i]
            if key(w["w"]) == key(f["w"]) and min(w["e"], f["e"]) > max(w["s"], f["s"]):
                left = words[i - 1]["e"] if i else 0.0
                right = words[i + 1]["s"] if i + 1 < len(words) else f["e"]
                s, e = max(f["s"], left), min(f["e"], max(right, f["s"] + 0.05))
                if e - s >= 0.05:
                    w.update(s=round(s, 3), e=round(e, 3), retimed=True)
                break
    added = []
    for f in found:
        if any(
            key(w["w"]) == key(f["w"]) and min(w["e"], f["e"]) > max(w["s"], f["s"])
            for w in words
        ):
            continue
        s, e = f["s"], f["e"]
        for w in words:
            if w["s"] <= s < w["e"]:
                s = w["e"]
            if w["s"] < e <= w["e"] or (s <= w["s"] and w["e"] <= e):
                e = min(e, w["s"])
        if e - s < max(0.08, 0.5 * (f["e"] - f["s"])):
            continue
        new = {
            "w": f["w"],
            "s": round(s, 3),
            "e": round(e, 3),
            "p": f.get("p", 1.0),
            "recovered": True,
            "by": "Zweite Erkennung",
        }
        words.append(new)
        words.sort(key=lambda w: w["s"])
        added.append(new)
    return words, added


def windows(spans, duration, longest=8.0):
    """One window per spoken passage, so a second start is recognised on its own."""
    merged = []
    for a, b in sorted((a, b) for a, b in spans if b - a >= 0.15):
        # The notice and the first words of the talk are close together. Recognised in
        # one piece, the recogniser tends to drop one of them.
        gap = 0.18 if merged and merged[-1][1] < 4.0 else 0.3
        if merged and a <= merged[-1][1] + gap:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    if not merged:
        merged = [(0.0, duration)]
    result = []
    for n, (a, b) in enumerate(merged):
        left = merged[n - 1][1] if n else 0.0
        right = merged[n + 1][0] if n + 1 < len(merged) else duration
        a, b = (
            max(a - 0.2, (a + left) / 2, 0.0),
            min(b + 0.2, (b + right) / 2, duration),
        )
        pieces = max(1, int(np.ceil((b - a) / longest)))
        size = (b - a) / pieces
        result += [
            (round(a + k * size, 3), round(a + (k + 1) * size, 3))
            for k in range(pieces)
        ]
    return result


def whole(words):
    """Join figures a recogniser splits into pieces: „$10“ and „,000.“ are one amount."""
    result = []
    for word in words:
        last = result[-1] if result else None
        if (
            last
            and word["s"] - last["e"] <= 0.4
            and re.fullmatch(r"[.,]\d+\W*", word["w"])
            and re.search(r"\d$", last["w"])
        ):
            last.update(w=last["w"] + word["w"], e=word["e"])
        else:
            result.append(dict(word))
    return result


def onset(db, level, word, radius=0.35):
    """Measured beginning of a spoken word: the rise out of the nearest quieter moment.

    Recognisers place the start of a word up to a few tenths too early behind a pause.
    Without a clear rise the recognised time stays.
    """
    a = max(0, round((word["s"] - 0.1) / STEP))
    b = min(len(db), round(min(word["e"], word["s"] + 2 * radius) / STEP))
    low = None
    for i in range(a, b):
        if db[i] < level - 12:
            low = i
        elif low is not None and db[i] > level - 9 and i - low <= 12:
            return round(i * STEP, 2)
    return word["s"]


# --- the finished file against its captions -----------------------------------


def _pieces(text):
    """Bare words. A point or comma inside a figure stays: 1.5 is not 15."""
    return [t for t in (rework.figure(p) for p in text.replace("-", " ").split()) if t]


def _collapse(flat):
    """[(owner, piece)] to [(first owner, token, last owner)] with amounts as figures."""
    out, k = [], 0
    while k < len(flat):
        owner, piece = flat[k]
        bare = piece.strip("$€£%'")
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
            token = ocr.fold(piece)
            if token and token not in rework.CURRENCY:
                out.append((owner, token, owner))
            k += 1
            continue
        out.append((owner, f"{value:g}", flat[j - 1][0]))
        k = j
    return out


def canon(text):
    """Comparable tokens: lower case, no punctuation, amounts as plain figures."""
    return [t for _, t, _ in _collapse([(0, p) for p in _pieces(text)])]


def tokens(words):
    """Canonical tokens of timed words. An amount spoken in three words is one token."""
    flat = [(i, p) for i, w in enumerate(words) for p in _pieces(w["w"])]
    return [
        {"t": t, "s": words[a]["s"], "e": words[b]["e"], "w": a, "w2": b}
        for a, t, b in _collapse(flat)
    ]


def silent(db, level, moments, depth=14.0):
    """No sound near the level of the talking at any of these moments."""
    if not len(db):
        return False
    return all(db[min(len(db) - 1, int(t / STEP))] < level - depth for t in moments)


# Small words a recogniser drops although they are said and stand in the caption.
LOST = {
    "so",
    "and",
    "but",
    "well",
    "oh",
    "yeah",
    "okay",
    "ok",
    "und",
    "also",
    "aber",
    "ja",
}


def _joined(word, row, at):
    """Whether `word` is the spoken word `row[at]` written together with its neighbours.

    The neighbours keep their spoken order. A caption may leave one of them out and
    may hold a filler the recogniser dropped, nothing else.
    """

    def walk(rest, index, used):
        if not rest:
            return used
        return any(
            rest.startswith(row[j])
            and walk(rest[len(row[j]) :], j + 1, used or j == at)
            for j in range(index, len(row))
            if row[j]
        ) or any(rest.startswith(p) and walk(rest[len(p) :], index, used) for p in LOST)

    return len(word) <= 40 and walk(word, 0, False)


def alike(a, b):
    if a == b:
        return True
    if min(len(a), len(b)) < 5 or a[0].isdigit() or b[0].isdigit():
        return False
    return SequenceMatcher(None, a, b).ratio() >= 0.8


def notices(spoken, language):
    """Where the fixed notice phrase is heard."""
    phrase = NOTICES.get(language, NOTICES["en"])
    said = tokens(spoken)
    found = []
    for i in range(len(said) - len(phrase) + 1):
        if all(alike(said[i + k]["t"], p) for k, p in enumerate(phrase)):
            found.append((said[i]["s"], said[i + len(phrase) - 1]["e"]))
    return found


def _unsaid(token, a, b, said, ignore, issues, beside):
    """Whether a caption word of this moment has no spoken word that explains it."""
    if token in LOST or token in SMALL or token in HESITATIONS:
        return False
    if any(x < b and a < y for x, y in ignore):
        return False
    # Already named beside the spoken words of that moment.
    if any(
        i["kind"] == "wording" and i["t"] - 1.5 < b and a < i["until"] + 1.5 and token in i["shown"].split()
        for i in issues
    ):  # fmt: skip
        return False
    # Written together with its neighbours, or heard a little differently.
    around = [t["t"] for t in said if a - 1.5 < t["e"] and t["s"] < b + 1.5]
    if token[0].isdigit() or token in claims.SCALES:
        # Part of an amount that runs over several lines: the whole amount counts.
        return not any(x[0].isdigit() and x in around for x in beside)
    return not any(
        alike(t, token)
        or (len(t) >= 3 and t in token)
        or (len(token) >= 5 and token in t)
        or (len(token) <= 4 and len(t) == len(token) and sum(x != y for x, y in zip(t, token, strict=True)) == 1)
        for t in around
    )  # fmt: skip


def compare(spoken, lines, words=None, ignore=()):
    """Spoken words of the finished file against the caption lines visible at that time.

    `lines` are (start, end, text) as they are on screen. `words` are the single
    caption words of the render plan, if known: then timing is compared per word.
    """
    said = [
        t
        for t in tokens(spoken)
        if not any(a <= (t["s"] + t["e"]) / 2 <= b for a, b in ignore)
    ]
    # A fourth value is the most frequent reading of a line read back from pictures.
    main = [(line[0], line[1], line[3] if len(line) > 3 else line[2]) for line in lines]
    lines = [tuple(line[:3]) for line in lines]
    shown = [(a, b, canon(text)) for a, b, text in lines]
    issues = []

    def visible(k, pad=0.7):
        tok = said[k]
        # An amount may run over two caption lines, so the lines of that moment count together.
        near = " ".join(
            text for a, b, text in lines if a - pad < tok["e"] and tok["s"] < b + pad
        )
        if any(alike(tok["t"], x) for x in canon(near)):
            return True
        # Text read back from a picture often comes without its spaces. Such a word
        # counts if it is this token written together with its spoken neighbours or
        # a filler: „not“ inside „another“ shows nothing.
        if tok["t"][0].isdigit():
            return False
        first = max(0, k - 4)
        row = [t["t"] for t in said[first : k + 5]]
        return any(
            word not in row and _joined(word, row, k - first)
            for word in {ocr.fold(x) for x in near.split()}
        )

    missing = [
        k
        for k, tok in enumerate(said)
        if tok["t"] not in HESITATIONS and not visible(k)
    ]
    runs = []
    for k in missing:
        if runs and k == runs[-1][-1] + 1 and said[k]["s"] - said[k - 1]["e"] < 0.8:
            runs[-1].append(k)
        else:
            runs.append([k])
    for run in runs:
        a, b = said[run[0]]["s"], said[run[-1]]["e"]
        own = [said[k]["t"] for k in run]
        near = [
            t["t"]
            for k, t in enumerate(said)
            if k not in run and a - 5 < t["s"] and t["e"] < b + 5
        ]
        double = all(t in near for t in own) and (len(own) > 1 or own[0][0].isdigit())
        # Caption text of that moment that nobody said: the two differ in wording only.
        around = [t for t in said if a - 1.5 < t["e"] and t["s"] < b + 1.5]
        other = [
            x
            for x in canon(
                " ".join(text for s, e, text in main if s < b - 0.1 and a + 0.1 < e)
            )
            if not any(
                alike(t["t"], x) or (len(x) >= 6 and len(t["t"]) >= 3 and t["t"] in x)
                for t in around
                if t not in (said[k] for k in run)
            )
        ]
        kind = "double" if double else "uncaptioned"
        if not double and (other or (len(own) == 1 and own[0] in SMALL)):
            kind = "wording"
        issues.append(
            {
                "kind": kind,
                "t": round(a, 2),
                "until": round(b, 2),
                "text": " ".join(
                    spoken[i]["w"]
                    for k in run
                    for i in range(said[k]["w"], said[k]["w2"] + 1)
                ),
                "shown": " ".join(other),
            }
        )
    shown_words = tokens(words) if words else None
    targets = (
        [(w["s"], w["e"], w["t"], 0.5 if w["t"][0].isdigit() else 0.6, 0.6) for w in shown_words]
        if shown_words
        else [(a, b, t, 1.5, 0.7) for a, b, toks in shown for t in toks]
    )
    # Caption words nobody said are looked for in the main reading only: the other
    # readings of a picture are its misreadings.
    plain = (
        {(w["s"], w["e"], w["t"]) for w in shown_words}
        if shown_words
        else {(a, b, t) for a, b, text in main for t in canon(text)}
    )
    unsaid = {}
    for a, b, token, early, late in targets:
        if len(token) < 3 and not token[0].isdigit():
            continue
        same = [t for t in said if alike(t["t"], token)]
        if any(t["s"] - early <= a <= t["e"] + late for t in same):
            continue
        best = min(same, key=lambda t: abs(t["s"] - a)) if same else None
        ahead = best["s"] - a if best else None
        if best is None or abs(ahead) > 6:
            # Shown, but said nowhere near: an added word can turn the statement around.
            beside = canon(
                " ".join(text for s, e, text in main if s - 0.7 < b and a < e + 0.7)
            )
            if (a, b, token) in plain and _unsaid(
                token, a, b, said, ignore, issues, beside
            ):
                unsaid.setdefault((a, b), []).append(token)
            continue
        issues.append(
            {
                "kind": "sync",
                "t": round(a, 2),
                "until": round(b, 2),
                "text": token,
                "ahead": round(ahead, 2),
            }
        )
    issues += [
        {"kind": "wording", "t": round(a, 2), "until": round(b, 2), "text": "", "shown": " ".join(dict.fromkeys(found))}
        for (a, b), found in unsaid.items()
    ]  # fmt: skip
    seen, result = set(), []
    for item in sorted(issues, key=lambda i: i["t"]):
        mark = (item["kind"], item["t"], item["text"])
        if mark not in seen:
            seen.add(mark)
            result.append(item)
    return result


def leads(spoken, words, db=None, level=None, limit=0.25):
    """How far the highlight of a spoken amount is from its sound: [{t, text, lead}].

    Only amounts that are said once around that moment can be measured. `limit` is the
    aim, more than half a second ahead is a fault that `compare` reports.
    """
    said, found = tokens(spoken), []
    for word in tokens(words):
        if not word["t"][0].isdigit():
            continue
        near = [t for t in said if t["t"] == word["t"] and abs(t["s"] - word["s"]) < 3]
        if len(near) != 1:
            continue
        start = near[0]["s"]
        if db is not None and len(db):
            start = onset(db, level, near[0])
        lead = round(start - word["s"], 2)
        if abs(lead) > limit:
            found.append({"t": round(word["s"], 2), "text": word["t"], "lead": lead})
    return found


# --- joints -------------------------------------------------------------------


def clicks(path, joints, rate=48000):
    """Jumps in the waveform at cut points. A clean joint fades through silence."""
    data = subprocess.run(
        [ff._bin("ffmpeg"), "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1",
         "-ar", str(rate), "-f", "f32le", "-"],
        check=True, capture_output=True, timeout=120,
    ).stdout  # fmt: skip
    sound = np.frombuffer(data, np.float32)
    step = np.abs(np.diff(sound))
    found = []
    for t in joints:
        i = round(t * rate)
        near = step[max(0, i - rate // 50) : i + rate // 50]
        around = np.concatenate(
            [
                step[max(0, i - rate // 2) : max(0, i - rate // 50)],
                step[i + rate // 50 : i + rate // 2],
            ]
        )
        if not len(near) or not len(around):
            continue
        usual = float(np.percentile(around, 99.9))
        if float(near.max()) > max(0.08, 3 * usual):
            found.append(round(t, 3))
    return found
