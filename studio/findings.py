"""Concrete points to look at in one clip, each with a second and a next step.

„block“ stops a release until the clip is corrected. „check“ needs a person who
looked at the passage and confirmed it.
"""

import hashlib
import re

from . import polish, rework


def entry(level, kind, t, title, text, **extra):
    raw = f"{kind}|{round(t, 1)}|{text}"
    return dict(
        id=hashlib.sha256(raw.encode()).hexdigest()[:16],
        level=level,
        kind=kind,
        t=round(max(0.0, t), 2),
        title=title,
        text=text,
        **extra,
    )


def brands(words, terms, where="Untertitel"):
    found = []
    for i, word in enumerate(words):
        hit = rework.near(word["w"], terms)
        if not hit:
            continue
        sure = rework.certain(word["w"], hit)
        found.append(
            entry(
                "block" if sure else "check",
                "brand",
                word["s"],
                "Markenname weicht ab" if sure else "Name oder gewöhnliches Wort?",
                f"Im {where} steht „{word['w']}“. Das bestätigte Kampagnenprofil nennt „{hit[0]}“.",
                wrong=word["w"],
                term=hit[0],
                word=i,
            )
        )
    return found


def collect(job, edit=None):
    words = job.get("timeline") or []
    terms = polish.terms(job)
    found = brands(words, terms)
    for field, label in (("hook", "Einstieg"), ("title", "Titel")):
        parts = [{"w": w, "s": 0.0} for w in (job.get(field) or "").split()]
        for item in brands(parts, terms, label):
            item.pop("word")
            item["field"] = field
            found.append(item)

    reading = (job.get("audit") or {}).get("reading")
    if job.get("audit") and reading is None and not job["demo"]:
        found.append(
            entry(
                "check",
                "ocr",
                0,
                "Text im Bild nicht automatisch lesbar geprüft",
                "Die lokale Texterkennung fehlt. Alle Untertitel in der Vorschau mitlesen.",
            )
        )
    for miss in (reading or {}).get("unreadable", []):
        found.append(
            entry(
                "check",
                "ocr",
                miss["t"],
                "Text im Bild schwer lesbar",
                f"Erwartet „{miss['expected']}“, gelesen „{miss['read'] or 'nichts'}“.",
            )
        )
    for miss in job.get("words_low", []):
        found.append(
            entry(
                "check",
                "number",
                miss["t"],
                "Zahl unsicher erkannt",
                f"„{miss['w']}“ mit dem Ton vergleichen.",
            )
        )
    for a, b in job.get("uncaptioned", []):
        found.append(
            entry(
                "check",
                "voice",
                a,
                "Hörbare Stelle ohne Untertitel",
                f"Von {a:.1f} bis {b:.1f} s ist eine Stimme zu hören, etwa eine Reaktion.",
                until=b,
            )
        )
    if words and edit is not None and not job["demo"]:
        if rework.plain(words[0]["w"]) in {"and", "but", "und", "aber", "sondern"}:
            found.append(
                entry(
                    "check",
                    "start",
                    words[0]["s"],
                    "Einstieg hängt am vorherigen Satz",
                    f"Der Clip beginnt mit „{words[0]['w']}“. Aussage ohne Vorwissen prüfen.",
                )
            )
        if not re.search(r"[.!?…]$", words[-1]["w"]) and job.get("profile") != "rap":
            found.append(
                entry(
                    "check",
                    "end",
                    words[-1]["s"],
                    "Satz endet möglicherweise nicht",
                    f"Letztes Wort „{words[-1]['w']}“. Auf vollständige Aussage achten.",
                )
            )
        after = [rework.plain(w) for w in edit.get("after", "").split()][:6]
        if any(
            w in rework.CORRECTIONS or w in {"but", "however", "aber", "jedoch"}
            for w in after
        ):
            found.append(
                entry(
                    "check",
                    "context",
                    words[-1]["s"],
                    "Einschränkung direkt nach dem Schnitt",
                    f"Im Original geht es weiter mit „{edit['after'][:90]}“.",
                )
            )
        for item in edit["cuts"]:
            if item["kind"] == "repeat" and not item["applied"]:
                found.append(
                    entry(
                        "check",
                        "repeat",
                        item["start"],
                        "Wiederholung im Ton",
                        item["reason"] + " Varianten vergleichen.",
                        suggestion=item["id"],
                    )
                )
    place = job.get("layout") or {}
    for key, label in (("caption", "Untertitel"), ("hook", "Einstieg")):
        if place.get(key + "_hidden", 0) > 0.25 and (
            key == "caption" or job.get("hook")
        ):
            found.append(
                entry(
                    "check",
                    "layout",
                    0,
                    f"{label} liegt teilweise auf einem Gesicht",
                    "Bildausschnitt ändern oder die Lesbarkeit bestätigen.",
                )
            )
    if job.get("voice_covers"):
        found.append(
            entry(
                "check",
                "notice",
                0,
                "Werbehinweis überlagert den Gesprächsbeginn",
                "Kürzere Aufnahme verwenden oder den ersten Satz auf Verständlichkeit prüfen.",
            )
        )
    found.sort(key=lambda f: (f["level"] != "block", f["t"]))
    return list({f["id"]: f for f in found}.values())


def outstanding(job):
    done = job.get("seen", {})
    return [
        f
        for f in job.get("findings", [])
        if f["level"] == "block" or f["id"] not in done
    ]
