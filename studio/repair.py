"""Bounded correction rounds. Every round ends in a new, fully checked revision."""

from . import rework
from .store import checksum

ROUNDS = 2


def content(job, edit):
    """Identity of a version by decisions, not by encoder output."""
    return checksum(
        {
            "words": [[w["w"], w["s"], w["e"]] for w in edit["words"]],
            "cuts": [[c["start"], c["end"]] for c in edit["cuts"] if c["applied"]],
            "shots": edit.get("shots") or [],
            "title": job.get("title"),
            "hook": job.get("hook"),
        }
    )


def propose(job, edit, found):
    """Only unambiguous corrections from the confirmed glossary. Meaning stays with a person."""
    fixes = []
    for item in found:
        if item["kind"] == "brand" and item["level"] == "block" and item.get("term"):
            fixes.append(
                {
                    "kind": "brand",
                    "finding": item["id"],
                    "wrong": rework.plain(item["wrong"]),
                    "term": item["term"],
                }
            )
    return fixes


def run(collect, suggest, apply, identity, *, rounds=ROUNDS, stop=(Exception,)):
    """Controller without knowledge of rendering. Returns what happened and why it ended."""
    log, seen, previous = [], {identity()}, None
    reason = f"Höchstzahl von {rounds} automatischen Korrekturrunden erreicht."
    for number in range(1, rounds + 1):
        found = collect()
        ids = sorted(f["id"] for f in found)
        if not ids:
            reason = "Keine offenen Punkte."
            break
        if ids == previous:
            reason = "Die letzte Korrektur hat dieselben Befunde nicht behoben."
            break
        fixes = suggest(found)
        if not fixes:
            reason = "Die übrigen Punkte brauchen eine Entscheidung von dir."
            break
        previous = ids
        try:
            apply(fixes)
        except stop as exc:
            log.append({"round": number, "fixes": fixes, "error": str(exc)})
            reason = f"Korrektur nicht möglich: {exc}"
            break
        log.append({"round": number, "fixes": fixes})
        now = identity()
        if now in seen:
            reason = "Die Korrektur führt zu einer früheren Fassung zurück."
            break
        seen.add(now)
    else:
        if not collect():
            reason = "Keine offenen Punkte."
    return {"rounds": len(log), "log": log, "reason": reason, "open": len(collect())}
