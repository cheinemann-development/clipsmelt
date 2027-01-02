"""Compare numbers, negations and limits between the recording and what the clip claims."""

import re
from collections import Counter

from . import rework

ONES = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}  # fmt: skip
ONES |= {
    w: n
    for n, w in enumerate(
        "null eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf".split()
    )
}
ONES |= {
    w: n * 10
    for n, w in enumerate(
        "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2
    )
}
SCALES = {
    "hundred": 1e2, "hundert": 1e2, "thousand": 1e3, "tausend": 1e3, "k": 1e3, "million": 1e6, "millionen": 1e6,
    "mio": 1e6, "m": 1e6, "billion": 1e9, "milliarde": 1e9, "milliarden": 1e9, "mrd": 1e9, "bn": 1e9, "b": 1e9,
}  # fmt: skip
LIMITS = {
    "over", "under", "about", "around", "nearly", "almost", "close", "least", "most", "roughly", "than", "up", "approximately",
    "über", "unter", "etwa", "rund", "fast", "mindestens", "höchstens", "knapp", "circa", "ca", "ungefähr", "bis", "gut",
}  # fmt: skip
NEGATIONS = {
    "not", "no", "never", "none", "without", "nobody", "nothing", "cannot", "can't", "don't", "doesn't", "didn't", "won't",
    "isn't", "aren't", "wasn't", "weren't", "nicht", "nie", "niemals", "kein", "keine", "keinen", "keiner", "ohne", "nichts",
}  # fmt: skip


def parse(raw):
    """„10,000“, „1.5“, „1,5“ and „$4M“ as value and scale."""
    match = re.fullmatch(r"[$€£]?(\d+(?:[.,]\d+)*)(k|m|bn|b|mio|mrd)?", raw)
    if not match:
        return None
    digits = match[1]
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", digits):
        value = float(re.sub(r"[.,]", "", digits))
    else:
        value = (
            float(digits.replace(",", ".", 1))
            if digits.count(",") + digits.count(".") <= 1
            else None
        )
    if value is None:
        return None
    return value * SCALES.get(match[2] or "", 1)


def numbers(text):
    """All stated quantities with a limiting word close in front of them."""
    tokens = [
        t.strip(".,;:!?()\"'„“”+…").casefold() for t in text.replace("’", "'").split()
    ]
    found, i = [], 0
    while i < len(tokens):
        token = tokens[i].rstrip("%")
        value = parse(token) if token else None
        spoken = (
            value is None
            and token in ONES
            and token not in ("one", "eins", "null", "zero")
        )
        if value is None and token in ONES:
            value = float(ONES[token])
        if value is None:
            i += 1
            continue
        j = i + 1
        while j < len(tokens) and tokens[j] in SCALES and len(tokens[j]) > 2:
            value *= SCALES[tokens[j]]
            j += 1
        # „one“ is mostly a pronoun. It only counts together with a scale.
        if spoken or parse(token) is not None or j > i + 1:
            before = set(tokens[max(0, i - 3) : i])
            limit = bool(before & LIMITS) or tokens[i - 1 if i else 0] in LIMITS
            raw = " ".join(text.split()[i:j])
            found.append({"value": value, "limit": limit, "raw": raw, "at": (i, j)})
        i = j
    return found


# How a point in time relates to a number: „since eight“ is not „before eight“.
RELATIONS = {
    "since": {"since", "seit", "ab"},
    "before": {"before", "vor", "bevor", "until", "till", "bis"},
    "after": {"after", "nach", "nachdem"},
    "at": {"at", "when", "aged", "mit", "als", "with"},
}
# „At eight“ is covered by „since I was eight“, the other way round it claims more.
COVERED = {"at": {"at", "since"}, "since": {"since"}, "before": {"before"}, "after": {"after"}}  # fmt: skip
CAUSES = re.compile(
    r"\b(?:because|that's why|thanks to|due to|led to|leads to|caused?|so that|therefore|made (?:him|her|me|us|them|it)"
    r"|weil|deshalb|deswegen|dadurch|wegen|dank|führte zu|daher)\b",
    re.I,
)
PEOPLE = (
    {"mother", "mom", "mum", "mutter", "mama"}, {"father", "dad", "vater", "papa"}, {"parents", "eltern"},
    {"brother", "bruder"}, {"sister", "schwester"}, {"wife", "ehefrau"}, {"husband", "ehemann"}, {"son", "sohn"},
    {"daughter", "tochter"}, {"grandmother", "grandma", "oma", "großmutter"}, {"grandfather", "grandpa", "opa", "großvater"},
    {"boss", "chef"}, {"teacher", "lehrer", "lehrerin"},
)  # fmt: skip
PLAIN = {"a", "an", "the", "per", "in", "on", "of", "to", "and", "or", "for", "at", "is", "are", "was", "were", "pro", "im", "am", "und", "oder",
         "he", "she", "it", "we", "they", "i", "you", "his", "her", "my", "our", "their", "had", "has", "have", "did", "do", "that", "this",
         "er", "sie", "es", "wir", "ich", "ihr", "sein", "seine", "mein", "meine", "hat", "hatte", "war", "ist", "das", "die", "der", "den", "dem",
         "years", "year", "old", "jahre", "jahren", "jahr", "alt"}  # fmt: skip


def _relation(tokens, i, j):
    """The time word that belongs to the number at tokens[i:j], if there is one."""
    if j < len(tokens) and tokens[j : j + 2] and "ago" in tokens[j : j + 2]:
        return "after"
    for token in reversed(tokens[max(0, i - 4) : i]):
        for name, words in RELATIONS.items():
            if token in words:
                return name
    return ""


def relations(text):
    """Numbers with their time relation and the noun they count: [{value, raw, relation, noun}]."""
    found = []
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        tokens = [rework.plain(t) for t in sentence.split()]
        for item in numbers(sentence):
            i, j = item["at"]
            noun = tokens[j] if j < len(tokens) else ""
            closed = bool(re.search(r"[.,!?;:…]$", sentence.split()[j - 1]))
            found.append(
                {
                    "value": item["value"],
                    "raw": item["raw"],
                    "relation": _relation(tokens, i, j),
                    "noun": ""
                    if closed or noun in PLAIN or not noun.isalpha()
                    else noun,
                }
            )
    return found


def _noun(a, b):
    return a == b or (min(len(a), len(b)) >= 3 and a.rstrip("s") == b.rstrip("s"))


def twisted(claim, transcript, people=()):
    """What a claim states beyond its figures and the clip does not: [{raw, reason}].

    A number with another time relation or another noun, a person nobody mentions, and a
    cause where nobody names one. Nothing here decides whether the clip itself is true.
    """
    result = []
    said = relations(transcript)
    for item in relations(claim):
        same = [s for s in said if abs(s["value"] - item["value"]) <= 1e-6 * max(1, abs(item["value"]))]  # fmt: skip
        if not same:
            continue
        if item["relation"] and not any(s["relation"] in COVERED[item["relation"]] for s in same):  # fmt: skip
            result.append({"raw": item["raw"], "reason": "wrong_relation"})
        nouns = {s["noun"] for s in same if s["noun"]}
        if item["noun"] and nouns and not any(_noun(item["noun"], n) for n in nouns):
            spoken = {rework.plain(t) for t in transcript.split()}
            # Another order of words is fine as long as the noun is said at all.
            if not any(_noun(item["noun"], t) for t in spoken):
                result.append({"raw": f"{item['raw']} {item['noun']}", "reason": "noun"})  # fmt: skip
    own = {rework.plain(re.sub(r"['’]s\W*$", "", t)) for t in claim.split()}
    spoken = {rework.plain(re.sub(r"['’]s\W*$", "", t)) for t in transcript.split()}
    for group in PEOPLE:
        hit = own & group
        if hit and not spoken & group:
            result.append({"raw": sorted(hit)[0], "reason": "person"})
    for name in people:
        parts = {rework.plain(p) for p in name.split()}
        if parts & own and not parts & spoken:
            result.append({"raw": name, "reason": "person"})
    cause = CAUSES.search(claim)
    if cause and not CAUSES.search(transcript):
        result.append({"raw": cause[0], "reason": "cause"})
    return result


def unsupported(claim, transcript):
    """Quantities that the passage does not contain or only contains with a limit."""
    known = numbers(transcript)
    result = []
    for item in numbers(claim):
        same = [
            k
            for k in known
            if abs(k["value"] - item["value"]) <= 1e-6 * max(1, abs(item["value"]))
        ]
        if not same:
            result.append({"raw": item["raw"], "reason": "missing"})
        elif not item["limit"] and all(k["limit"] for k in same):
            result.append({"raw": item["raw"], "reason": "limit"})
    return result


def protected(word):
    """Parts of a caption that must not change unnoticed."""
    parts = [rework.plain(p) for p in word.replace("’", "'").split()]
    return [
        p
        for p in parts
        if re.search(r"\d", p)
        or p in NEGATIONS
        or p in LIMITS
        or p in ONES
        or p in SCALES
    ]


def changed_meaning(original, current, parts):
    """Protected words of the kept passages that the captions no longer show."""

    def inside(w):
        middle = (w["s"] + w["e"]) / 2
        return any(a <= middle <= b for a, b in parts)

    left = Counter(p for w in current if inside(w) for p in protected(w["w"]))
    lost = []
    for word in original:
        if not inside(word):
            continue
        for part in protected(word["w"]):
            if left[part]:
                left[part] -= 1
            else:
                lost.append({"t": word["s"], "w": word["w"]})
                break
    added = [
        {"t": w["s"], "w": w["w"]}
        for w in current
        if inside(w)
        and any(left[p] > 0 for p in protected(w["w"]))
        and re.search(r"\d", w["w"])
    ]
    return lost, added


def lost_by_cut(words, cut):
    """A removed passage may only contain protected words that are said again right after it."""
    gone = [w for w in words if cut["start"] <= (w["s"] + w["e"]) / 2 <= cut["end"]]
    near = Counter(
        p
        for w in words
        if w not in gone and abs(w["s"] - cut["end"]) < 6
        for p in protected(w["w"])
    )
    return [w["w"] for w in gone if any(not near[p] for p in protected(w["w"]))]
