"""Concrete points to look at in one clip, each with a second and a next step.

„block“ stops a release until the clip is corrected. „check“ needs a person who
looked at the passage and confirmed it.
"""

import hashlib
import re

from . import claims, layout, polish, rework

# kind: (rule, method, possible action)
KINDS = {
    "brand": ("brand.spelling", "transcript", "replace_confirmed_alias"),
    "rendered": ("brand.spelling", "rendered_text", "edit_captions"),
    "ocr": ("caption.readable", "rendered_text", "watch"),
    "number": ("caption.number", "recognition", "listen"),
    "voice": ("caption.complete", "audio", "recognise_again"),
    "start": ("context.start", "transcript", "watch"),
    "end": ("context.end", "transcript", "watch"),
    "context": ("context.limits", "transcript", "recut"),
    "repeat": ("cut.repetition", "transcript", "compare_cut"),
    "layout": ("layout.overlap", "geometry", "change_framing"),
    "notice": ("disclosure.audible", "audio", "listen"),
    "claim": ("claim.evidence", "text", "edit_text"),
    "meaning": ("context.meaning", "transcript", "edit_captions"),
    "banned": ("campaign.banned", "text", "edit_text"),
    "zoom": ("framing.subject", "picture", "change_framing"),
    "frame": ("picture.visible", "picture_model", "watch"),
    "vision": ("picture.check", "picture_model", "inspect_again"),
    "similar": ("release.duplicate", "history", "decide"),
    "estimate": ("caption.timing", "recognition", "listen"),
    "fix": ("caption.correction", "glossary", "undo_correction"),
    "doubt": ("selection.rating", "text_model", "watch"),
}


def entry(level, kind, t, title, text, **extra):
    raw = f"{kind}|{round(t, 1)}|{text}"
    rule, method, action = KINDS[kind]
    end = extra.get("until", t + 0.7)
    return dict(
        rule=rule,
        method=method,
        severity=level,
        start_ms=round(max(0.0, t) * 1000),
        end_ms=round(max(t, end) * 1000),
        expected=extra.pop("expected", ""),
        observed=extra.pop("observed", ""),
        evidence=f"frame-{round(max(0.0, t) * 1000)}",
        action=action,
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
        # A spelling that a person chose on purpose is a question, not an error.
        sure = rework.certain(word["w"], hit) and not word.get("intended")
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
                expected=hit[0],
                observed=word["w"],
            )
        )
    return found


def texts(job, edit, words):
    """Title, opening and description against the words that are really in the clip."""
    found, spoken = [], " ".join(w["w"] for w in words) or job.get("text", "")
    body = (job.get("description") or "").removeprefix(job.get("prefix") or "")
    for field, label, value in (
        ("title", "Titel", job.get("title") or ""),
        ("hook", "Einstieg", job.get("hook") or ""),
        ("description", "Beschreibung", body),
    ):
        for item in claims.unsupported(value, spoken) if spoken else []:
            missing = item["reason"] == "missing"
            found.append(
                entry(
                    "check",
                    "claim",
                    0,
                    f"{label} ohne Beleg im Clip"
                    if missing
                    else f"{label} lässt eine Einschränkung weg",
                    f"„{item['raw']}“ "
                    + (
                        "kommt im verwendeten Ausschnitt nicht vor."
                        if missing
                        else "wird im Gespräch nur mit einer Einschränkung genannt."
                    ),
                    field=field,
                    observed=item["raw"],
                )
            )
    banned = (job.get("rules") or {}).get("banned") or []
    for term in banned:
        pattern = r"(?<!\w)" + re.escape(term.casefold()) + r"(?!\w)"
        for label, value in (
            ("Titel", job.get("title")),
            ("Einstieg", job.get("hook")),
            ("Beschreibung", job.get("description")),
        ):
            if re.search(pattern, (value or "").casefold()):
                found.append(
                    entry(
                        "block",
                        "banned",
                        0,
                        f"Sperrbegriff im Feld {label}",
                        f"Das Briefing untersagt „{term}“.",
                        observed=term,
                    )
                )
        at = re.search(pattern, spoken.casefold())
        if at:
            count, t = len(spoken[: at.start()].split()), 0.0
            for w in words:
                t = w["s"]
                count -= len(w["w"].split())
                if count < 0:
                    break
            found.append(
                entry(
                    "block",
                    "banned",
                    t,
                    "Sperrbegriff im Gespräch",
                    f"Das Briefing untersagt „{term}“. Stelle herausschneiden.",
                    observed=term,
                )
            )
    return found


def scene_checks(job, edit):
    """Compare the captions with the unchanged recognition of the same passage."""
    found = []
    parts = rework.keep(edit["duration"], rework.active_cuts(edit))
    lead = job.get("lead", 0)

    def place(t):
        return rework.moved(t, parts) + lead

    lost, added = claims.changed_meaning(
        edit.get("original") or [], edit["words"], parts
    )
    for item in lost:
        found.append(
            entry("check", "meaning", place(item["t"]), "Zahl, Verneinung oder Einschränkung fehlt im Untertitel",
                  f"Erkannt wurde „{item['w']}“. Mit dem Ton vergleichen.", expected=item["w"])
        )  # fmt: skip
    for item in added:
        found.append(
            entry("check", "meaning", place(item["t"]), "Zahl im Untertitel weicht von der Erkennung ab",
                  f"Im Untertitel steht „{item['w']}“. Mit dem Ton vergleichen.", observed=item["w"])
        )  # fmt: skip
    for cut in edit["cuts"]:
        words = claims.lost_by_cut(edit["words"], cut) if cut["applied"] else []
        if words:
            found.append(
                entry("check", "meaning", place(cut["start"]), "Kürzung entfernt eine Zahl oder Einschränkung",
                      f"Herausgeschnitten: „{' '.join(words)[:120]}“.", observed=" ".join(words)[:80])
            )  # fmt: skip
    for word in edit["words"]:
        if word.get("was") and any(
            a <= (word["s"] + word["e"]) / 2 <= b for a, b in parts
        ):
            found.append(
                entry("hint", "fix", place(word["s"]), "Schreibweise automatisch geändert",
                      f"„{word['was']}“ wurde zu „{word['w']}“ ({word.get('by', 'Wörterbuch')}).",
                      expected=word["w"], observed=word["was"], ref=(word.get("ids") or [""])[0])
            )  # fmt: skip
        if word.get("estimated") and not word.get("checked"):
            found.append(
                entry("check", "estimate", place(word["s"]), "Zeitpunkt geschätzt",
                      f"„{word['w']}“ hat keine gemessene Wortzeit. Synchronität prüfen.", observed=word["w"])
            )  # fmt: skip
    return found


def pictures(job):
    """Result of the optional picture check. It only counts for exactly this file."""
    vision = job.get("vision")
    if not vision or job["demo"]:
        return []
    if vision["fingerprint"] != job.get("fingerprint"):
        return [
            entry(
                "check",
                "vision",
                0,
                "Bildprüfung gilt für eine frühere Fassung",
                "Einzelbilder erneut prüfen oder den Clip selbst ansehen.",
            )
        ]
    if vision.get("error"):
        return [
            entry(
                "check", "vision", 0, "Bildprüfung nicht abgeschlossen", vision["error"]
            )
        ]
    found = []
    for miss in vision["misses"]:
        found.append(
            entry(
                "block" if miss["sure"] else "check",
                "rendered" if miss["sure"] else "ocr",
                miss["t"],
                "Falscher Markenname im Bild"
                if miss["sure"]
                else "Text im Einzelbild weicht ab",
                f"Erwartet „{miss['expected']}“, gelesen „{miss['read'] or 'nichts'}“.",
                expected=miss["expected"],
                observed=miss["read"],
            )
        )
    names = {
        "face_cut": "Gesicht angeschnitten", "empty_center": "Leere Bildmitte", "text_over_face": "Text verdeckt ein Gesicht",
        "logo_missing": "Logo nicht erkennbar", "black": "Schwarzes Bild",
    }  # fmt: skip
    for item in vision["problems"]:
        found.append(
            entry(
                "check",
                "frame",
                item["t"],
                names[item["kind"]],
                "Hinweis der Bildprüfung. Stelle ansehen und entscheiden.",
            )
        )
    return found


def collect(job, edit=None, similar=()):
    words = job.get("timeline") or []
    terms = polish.terms(job)
    found = brands(words, terms) + texts(job, edit, words) + pictures(job)
    if edit is not None and not job["demo"]:
        found += scene_checks(job, edit)
    for other in similar:
        found.append(
            entry(
                "block" if other["same"] else "check",
                "similar",
                0,
                "Diese Passage ist bereits veröffentlicht"
                if other["same"]
                else "Ähnlicher Clip bereits veröffentlicht",
                f"„{other['title'][:80]}“ verwendet denselben Inhalt zu {round(other['share'] * 100)} %.",
                needs_reason=True,
            )
        )
    for zoom in (job.get("audit") or {}).get("zooms", []):
        found.append(
            entry("check", "zoom", zoom["start"], "Nahaufnahme ohne erkennbares Gesicht",
                  f"Von {zoom['start']:.1f} bis {zoom['end']:.1f} s. Totale wählen oder die Stelle bestätigen.", until=zoom["end"])
        )  # fmt: skip
    if (job.get("audit") or {}).get("notice") == "weak":
        found.append(
            entry("check", "notice", job.get("voice_offset", 0), "Werbehinweis ist schwer zu hören",
                  "Das Gespräch überlagert die Ansage. Anhören oder eine eigene WAV verwenden.")
        )  # fmt: skip
    if job.get("doubt"):
        found.append(
            entry("check", "doubt", 0, "KI zweifelt an diesem Ausschnitt", job["doubt"])
        )
    if edit is not None and job.get("layout"):
        logo = job.get("logo_box") if job.get("rendered_logo") else None
        used = layout.elements(
            job["layout"],
            logo=logo,
            notice=job["campaign"]["id"] != "local",
            hook=bool(job.get("hook")),
        )
        for a, b in layout.collisions(used):
            found.append(
                entry(
                    "check",
                    "layout",
                    0,
                    f"{a} und {b} überdecken sich",
                    "Platzierung im Profil ändern oder die Lesbarkeit bestätigen.",
                )
            )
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
        if miss.get("name"):
            found.append(
                entry(
                    "block",
                    "rendered",
                    miss["t"],
                    "Falscher Markenname im Bild",
                    f"Im Bild steht „{miss['name'][0]}“. Das bestätigte Profil nennt „{miss['name'][1]}“.",
                    expected=miss["name"][1].upper(),
                    observed=miss["name"][0],
                )
            )
            continue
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
    order = {"block": 0, "check": 1, "hint": 2}
    found.sort(key=lambda f: (order[f["level"]], f["t"]))
    for item in found:
        item["clip_revision"] = job.get("revision_id", "")
        if edit is not None and item["kind"] not in ("claim", "similar", "vision"):
            # Trace the place back to the recording.
            parts = rework.keep(edit["duration"], rework.active_cuts(edit))
            scene = rework.unmoved(item["t"] - job.get("lead", 0), parts)
            item["source_ms"] = round(
                (edit.get("offset", job.get("start", 0)) + scene) * 1000
            )
    return list({f["id"]: f for f in found}.values())


def outstanding(job):
    done = job.get("seen") or {}
    return [
        f
        for f in job.get("findings", [])
        if f["level"] == "block" or (f["level"] == "check" and f["id"] not in done)
    ]
