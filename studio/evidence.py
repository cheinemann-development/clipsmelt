"""Trace every campaign rule back to a passage of the briefing and compare versions."""

import difflib
import re
from datetime import date

PHASES = {
    "before": "Vor der Produktion",
    "release": "Vor der Veröffentlichung",
    "after": "Nach der Veröffentlichung",
}
# field: (label, phase, pattern for an offline search)
FIELDS = {
    "file_only": ("Originalquelle", "before", r"original(?:datei|video|quelle| file| footage| source)|source file|provided (?:file|footage)|bereitgestellte"),
    "language": ("Sprache", "before", r"\benglis[hc]h?\b|\bdeutsch\b|\bgerman\b|sprache|language|subtitles? in"),
    "watermark": ("Wasserzeichen", "before", r"watermark|wasserzeichen|\blogo\b"),
    "position": ("Logo-Platzierung", "before", r"(?:watermark|wasserzeichen|logo).{0,80}(?:top|bottom|center|centre|oben|unten|mitte)"),
    "content": ("Inhalt & Grenzen", "before", r"do not|don't|must not|not allowed|nicht erlaubt|verboten|forbidden|avoid|keine? "),
    "deadline": ("Frist", "before", r"deadline|ends? on|until|bis zum|endet am|\b20\d\d-\d\d-\d\d\b"),
    "length": ("Cliplänge", "release", r"\d+\s*(?:-|–|—|bis|to)\s*\d+\s*(?:s\b|sec|sek)|(?:min|max)\w*\.?\s*\d+\s*(?:s\b|sec|sek)"),
    "hook": ("Einstieg", "release", r"\bhook\b|einstieg|first (?:\w+ )?seconds|ersten? (?:\w+ )?sekunden"),
    "tags": ("Pflicht-Tags", "release", r"(?<!\w)[@#][\w.-]{2,}"),
    "terms": ("Geschützte Schreibweisen", "release", r"spell|schreibweise"),
    "approval": ("Freigabe", "release", r"approv|freigabe|ticket|review before|vorab"),
    "external_approval": ("Vorabfreigabe", "release", r"pre-?approv|approv\w* before|vor (?:der )?ver\w+ffentlichung.{0,40}freig|vorabfreigabe"),
    "platforms": ("Plattformen", "release", r"instagram|tiktok|youtube|reels|shorts"),
    "manual": ("Einreichungsweg", "after", r"submit|submission|einreich|whop|ticket"),
    "days": ("Mindestlaufzeit", "after", r"\d+\s*(?:days|tage)|stay (?:up|online|live)|online bleiben"),
    "engagement": ("Engagement", "after", r"engagement"),
    "share": ("Länderanteil", "after", r"\d+\s*%.{0,120}(?:us\b|usa|uk\b|united|audience|views|tier|germany|deutschland|aufrufe)|(?:audience|demograph|tier).{0,120}\d+\s*%"),
    "audience": ("Publikum", "after", r"audience|demograph|publikum|zielgruppe|tier[ -]?1"),
    "persons": ("Personen", "release", r"(?:hosts?|guests?|speakers?|person(?:en)?|gäste?|sprecher)\s*:"),
    "aliases": ("Bestätigte Falschschreibungen", "release", r"misspell|nicht .{0,20}schreiben|falsch geschrieben"),
    "banned": ("Sperrbegriffe", "before", r"(?:do not|don't|never|avoid|nicht|keine?|verboten).{0,60}[\"“„]"),
    "source_url": ("Freigegebene Quelle", "before", r"(?:original|source|download|quelle|material|footage).{0,80}https://"),
    "reference_url": ("Referenz zur Orientierung", "before", r"(?:reference|referenz|orientation|orientierung|watch|see).{0,80}https://"),
    "cut_notes": ("Schnittanweisungen", "before", r"jump ?cuts?|schnittanweis|(?:no|keine?) (?:music|zoom|effects|musik|effekte)"),
    "local_only": ("Nur lokale Verarbeitung", "before", r"(?:no|not|keine?|nicht).{0,40}(?:\bai\b|\bki\b|cloud|third.part|drittanbieter)"),
    "ranges_only": ("Nur genannte Zeitbereiche", "before", r"\b(?:only|nur|exclusively|ausschließlich)\b.{0,50}(?:time ?(?:stamps?|codes?|ranges?|windows?)|segments?|passages?|sections|zeitbereiche?|zeitfenster|zeitmarken|passagen|stellen|abschnitte)"),
    "likes": ("Likes sichtbar", "after", r"likes?\b.{0,60}(?:visible|public|hid|sichtbar|verberg|ausblend)|(?:hide|visible).{0,30}likes?"),
}  # fmt: skip

COUNTRIES = {
    "US": r"\b(?:USA|U\.S\.A?\.?|US|United States|Vereinigte Staaten)\b",
    "GB": r"\b(?:UK|U\.K\.|United Kingdom|Großbritannien|Great Britain|England)\b",
    "CA": r"\b(?:Canada|Kanada|CA)\b",
    "AU": r"\b(?:Australia|Australien|AU)\b",
    "DE": r"\b(?:Germany|Deutschland|DE)\b",
    "AT": r"\b(?:Austria|Österreich)\b",
    "CH": r"\b(?:Switzerland|Schweiz)\b",
    "NZ": r"\b(?:New Zealand|Neuseeland)\b",
    "IE": r"\b(?:Ireland|Irland)\b",
    "FR": r"\b(?:France|Frankreich)\b",
}


def quote(text, pattern):
    for number, line in enumerate(text.splitlines(), 1):
        if re.search(pattern, line, re.IGNORECASE):
            return {"line": number, "quote": line.strip(" |*-")[:300]}
    return None


def quotes(text, pattern, limit=3):
    """All passages for one statement, so both sides of a contradiction can be shown."""
    return [
        {"line": number, "quote": line.strip(" |*-")[:300]}
        for number, line in enumerate(text.splitlines(), 1)
        if re.search(pattern, line, re.IGNORECASE)
    ][:limit]


def confirmed_quote(text, wanted):
    """A model may point to a passage, but only text that is really there counts."""
    if not isinstance(wanted, str) or len(wanted.strip()) < 4:
        return None
    needle = " ".join(wanted.split()).casefold()
    for number, line in enumerate(text.splitlines(), 1):
        if needle in " ".join(line.split()).casefold():
            return {"line": number, "quote": line.strip(" |*-")[:300]}
    return None


def locate(text, rules, hints=None):
    found = {}
    for field, (_, _, pattern) in FIELDS.items():
        hit = confirmed_quote(text, (hints or {}).get(field))
        if not hit and field == "tags" and rules["tags"]:
            hit = quote(text, "|".join(re.escape(t) for t in rules["tags"]))
        if not hit and field == "terms" and rules.get("terms"):
            hit = quote(text, "|".join(re.escape(t) for t in rules["terms"]))
        hit = hit or quote(text, pattern)
        if hit:
            found[field] = hit
    return found


def value(rules, field):
    if field == "length":
        return f"{rules['low']}–{rules['high']} s"
    v = rules.get(field)
    if field == "manual":
        return "Manuell" if v else "Direkt möglich"
    if field == "language":
        return {"de": "Deutsch", "en": "Englisch"}.get(v, "Nicht festgelegt")
    if field == "position":
        return {"top": "Oben", "center": "Oberes Drittel", "bottom": "Unten"}[v]
    if v and field in ("engagement", "share"):
        return f"{v:g} %".replace(".", ",")
    if v and field == "days":
        return f"{v} Tage"
    if isinstance(v, bool):
        return "Ja" if v else "Nein"
    if isinstance(v, list):
        return ", ".join(v) or "–"
    return "–" if v in ("", 0, None) else str(v)


def table(profile):
    """All rules in the order in which they matter, with their source."""
    from .briefing import current

    rules, source = current(profile["rules"]), profile.get("evidence") or {}
    checked = set(profile.get("checked") or [])
    imported = current(profile["imported"]) if profile.get("imported") else None

    def origin(field):
        names = ("low", "high") if field == "length" else (field,)
        if imported and any(rules[n] != imported[n] for n in names):
            return "user"
        return "briefing" if field in source else "default"

    return [
        {
            "origin": origin(field),
            "field": field,
            "label": label,
            "phase": phase,
            "value": value(rules, field),
            "source": source.get(field),
            "checked": field in checked,
        }
        for field, (label, phase, _) in FIELDS.items()
    ]


MANDATORY = ("language", "length", "file_only", "watermark", "tags", "manual")


def unclear(profile):
    """Mandatory rules without a passage in the briefing and without a human check."""
    source = profile.get("evidence") or {}
    checked = set(profile.get("checked") or [])
    return [f for f in MANDATORY if f not in source and f not in checked]


def conflicts(text, rules):
    return [c["text"] for c in contradictions(text, rules)]


class Found(list):
    """Collects statements together with the passages they come from."""

    def __init__(self, text):
        super().__init__()
        self.source = text

    def say(self, message, *patterns):
        rows = [q for p in patterns for q in quotes(self.source, p, 2)]
        unique = {(q["line"], q["quote"]): q for q in rows}
        self.append({"text": message, "sources": list(unique.values())[:6]})


def contradictions(text, rules):
    """Contradictions worth clarifying before anything long is rendered."""
    found = Found(text)
    ranges = {
        (int(a), int(b))
        for a, b in re.findall(
            r"(?<![\d:.])(\d{1,3})\s*(?:-|–|—|bis|to)\s*(\d{1,3})\s*(?:s\b|sec|sek)",
            text,
            re.IGNORECASE,
        )
        if int(a) < int(b)
    }
    if len(ranges) > 1:
        listed = ", ".join(f"{a}–{b} s" for a, b in sorted(ranges))
        found.say(
            f"Mehrere Längenangaben im Briefing: {listed}.",
            *(
                rf"(?<![\d:.]){a}\s*(?:-|–|—|bis|to)\s*{b}\s*(?:s\b|sec|sek)"
                for a, b in sorted(ranges)
            ),
        )
    download = re.search(
        r"(?:download|cut|clip|use).{0,40}(?:from )?youtube", text, re.I
    )
    if rules["file_only"] and download:
        found.say(
            "Originaldatei verlangt, zugleich YouTube als Quelle erwähnt. Freigegebene Quelle klären.",
            FIELDS["file_only"][2],
            r"(?:download|cut|clip|use).{0,40}(?:from )?youtube",
        )
    others = [p for p in rules.get("platforms", []) if p != "youtube"]
    if others:
        found.say(
            f"Veröffentlichung auch auf {', '.join(p.title() for p in others)} genannt. Das Studio veröffentlicht nur auf YouTube.",
            *others,
            "youtube",
        )
    if re.search(r"\bwhop\b", text, re.I) and re.search(
        r"content ?rewards", text, re.I
    ):
        found.say(
            "Whop und Content Rewards genannt. Einreichungsweg klären.",
            r"\bwhop\b",
            r"content ?rewards",
        )
    url = rules.get("reference_url")
    if url and url == rules.get("source_url"):
        found.say(
            "Referenz und freigegebene Quelle nennen denselben Link. Nutzungserlaubnis klären.",
            re.escape(url),
        )
    languages = {
        name
        for name, pattern in (
            ("Englisch", r"\b(?:only|nur|must be)\b.{0,25}\b(?:english|englisch)"),
            ("Deutsch", r"\b(?:only|nur|must be)\b.{0,25}\b(?:german|deutsch)"),
        )
        if re.search(pattern, text, re.I)
    }
    if len(languages) > 1:
        found.say(
            "Zwei verschiedene Pflichtsprachen genannt.",
            r"\b(?:only|nur|must be)\b.{0,25}\b(?:english|englisch)",
            r"\b(?:only|nur|must be)\b.{0,25}\b(?:german|deutsch)",
        )
    if rules.get("deadline"):
        try:
            if date.fromisoformat(rules["deadline"]) < date.today():
                found.say(
                    f"Frist {rules['deadline']} ist abgelaufen.",
                    re.escape(rules["deadline"]),
                )
        except ValueError:
            found.say("Frist ist kein gültiges Datum.", re.escape(rules["deadline"]))
    return found


def requirements(text):
    """Values that can be read safely without a model. Used to fill gaps only."""
    result = {}
    days = re.search(r"(\d{1,3})\s*(?:days|tage)", text, re.I)
    if days and re.search(r"(?:online|live|up|public|löschen|delete).{0,60}" + days[0] + "|" + days[0] + r".{0,60}(?:online|live|up|public)", text, re.I):  # fmt: skip
        result["days"] = int(days[1])
    for line in text.splitlines():
        percent = re.search(r"(\d{1,3}(?:[.,]\d+)?)\s*%", line)
        if not percent:
            continue
        number = float(percent[1].replace(",", "."))
        places = [c for c, p in COUNTRIES.items() if re.search(p, line)]
        if re.search("engagement", line, re.I) and "engagement" not in result:
            result["engagement"] = number
        elif places and number <= 100 and "share" not in result:
            result.update(share=number, countries=places)
    if re.search(FIELDS["likes"][2], text, re.I):
        result["likes"] = True
    names = [p for p in ("instagram", "tiktok", "youtube") if re.search(p, text, re.I)]
    if names:
        result["platforms"] = names
    frist = re.search(
        r"(?:deadline|until|bis|ends?)\D{0,20}(20\d\d-\d\d-\d\d)", text, re.I
    )
    if frist:
        result["deadline"] = frist[1]
    if re.search(FIELDS["local_only"][2], text, re.I):
        # The careful reading: nothing leaves this computer until a person decides otherwise.
        result["local_only"] = True
    if re.search(FIELDS["ranges_only"][2], text, re.I):
        result["ranges_only"] = True
    banned = []
    for line in text.splitlines():
        low = line.casefold()
        if re.search(r"\b(?:do not|don't|never|avoid|nicht|keine?|verboten)\b", low):
            banned += re.findall(r"[\"“„]([^\"”“„{}<>\\=]{2,40})[\"”“]", line)
        people = re.match(
            r"[\s*|-]*(?:hosts?|guests?|speakers?|personen|gäste?|sprecher)\s*:\s*(.+)",
            line,
            re.I,
        )
        if people:
            names = [
                n.strip(" .|*") for n in re.split(r",|&|\bund\b|\band\b", people[1])
            ]
            result["persons"] = [
                n for n in names if re.fullmatch(r"[^\W\d_][^{}<>\\=\n]{1,39}", n)
            ][:40]
        link = re.search(r"https://[^\s<>\"')|\]]+", line)
        if link:
            for field in ("source_url", "reference_url"):
                if re.search(FIELDS[field][2], line, re.I):
                    result.setdefault(field, link[0].rstrip(".,"))
                    break
    if banned:
        result["banned"] = list(dict.fromkeys(b.strip() for b in banned if b.strip()))[
            :60
        ]
    return result


def impact(field):
    """Which part of a finished clip a changed rule affects."""
    if field in RENDER_FIELDS:
        return "render"
    if field in SOURCE_FIELDS or field == "length":
        return "source"
    return "text" if field in TEXT_FIELDS else "proof"


def changes(old, new, old_text, new_text):
    """Rule differences first, followed by the changed lines of the briefing."""
    rows = []
    for field, (label, phase, _) in FIELDS.items():
        a, b = value(old, field), value(new, field)
        if field == "length" or old.get(field) != new.get(field):
            if a != b:
                rows.append(
                    {
                        "field": field,
                        "label": label,
                        "phase": phase,
                        "old": a,
                        "new": b,
                        "impact": impact(field),
                    }
                )
    lines = [
        line[:300]
        for line in difflib.unified_diff(
            (old_text or "").splitlines(), new_text.splitlines(), lineterm="", n=0
        )
        if line[:1] in "+-" and line[:3] not in ("+++", "---") and line[1:].strip()
    ]
    return {"rules": rows, "lines": lines[:80] if old_text else []}


# Changes in these fields alter the picture or the chosen passage.
RENDER_FIELDS = {"watermark", "position"}
SOURCE_FIELDS = {"language", "file_only", "low", "high", "ranges_only"}
TEXT_FIELDS = {"tags", "terms", "persons", "aliases", "banned", "hook", "content"}
