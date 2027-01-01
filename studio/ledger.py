"""Separate states for production, publication, submission and payment, plus proofs."""

import re
import time

from . import briefing, findings, fit

DAY = 86400
WINDOW = 30 * 60
ACCEPTED = {"approved", "accepted", "paid", "completed"}
REJECTED = {"rejected", "declined", "denied", "deleted", "removed", "reversed"}
PROOFS = {
    "external_approval": "Vorabfreigabe des Veranstalters",
    "submission": "Manuelle Einreichung",
    "platforms": "Parallele Veröffentlichung",
    "likes": "Likes sichtbar",
    "days": "Mindestlaufzeit",
    "engagement": "Engagement",
    "share": "Länderanteil",
    "ticket": "Freigabeticket und Zielgruppendaten",
}


def decision(job):
    manual = job.get("decision")
    if manual:
        return manual["state"]
    review = (job.get("review") or "").casefold()
    if review in ACCEPTED:
        return "accepted"
    if review in REJECTED:
        return "rejected"
    if review == "flagged":
        return "requested"
    return "pending" if job.get("receipt") else ""


def release_state(job, now):
    release = job.get("release")
    if not release:
        return ""
    return release["status"]


def status(job, active, now):
    """Four independent answers. One of them never implies another."""
    phase = job["phase"]
    open_points = findings.outstanding(job)
    if phase in ("waiting", "rendering"):
        production = ("run", "Wartet" if phase == "waiting" else "In Arbeit")
    elif phase == "failed":
        production = ("bad", "Fehler")
    elif phase == "preview" and open_points:
        production = ("warn", f"{len(open_points)} Punkte prüfen")
    elif job.get("approved_at"):
        production = ("ok", "Freigegeben")
    else:
        production = ("ok", "Fertig" if phase != "preview" else "Bereit zur Sichtung")

    release = job.get("release") or {}
    if phase == "uncertain":
        publication = ("bad", "Uploadstatus unklar")
    elif phase == "uploading":
        publication = ("run", "Wird hochgeladen")
    elif job.get("video"):
        if job.get("requested") != "public":
            publication = ("ok", "Privater Test")
        elif job.get("visibility") == "public" and job.get("processing") == "processed":
            publication = ("ok", "Öffentlich geprüft")
        elif job.get("visibility") and job["visibility"] != "public":
            publication = ("bad", "Von YouTube auf privat gesetzt")
        else:
            publication = ("warn", "Hochgeladen, Prüfung offen")
    elif release.get("status") == "held":
        publication = ("bad", "Angehalten")
    elif release:
        publication = ("run", "Geplant")
    else:
        publication = ("", "Nicht veröffentlicht")

    sponsored = job["campaign"]["id"] != "local" and job.get("requested") == "public"
    state = decision(job)
    if not sponsored or not job.get("video"):
        submission = ("", "–")
    elif state == "accepted":
        submission = ("ok", "Angenommen")
    elif state == "rejected":
        submission = ("bad", "Abgelehnt")
    elif state == "requested":
        submission = ("warn", "Nachforderung")
    elif job.get("receipt") or (job.get("proofs") or {}).get("submission"):
        submission = ("run", "Eingereicht")
    elif briefing.manual(job, active):
        submission = ("warn", "Manuell einreichen")
    elif now - job.get("sent", now) < WINDOW:
        submission = ("warn", "Einreichung offen")
    else:
        submission = ("bad", "Frist verstrichen")

    paid = job.get("payment")
    labels = {"open": "Offen", "credited": "Gutgeschrieben", "paid": "Ausgezahlt"}
    payment = (
        ({"open": "run"}.get(paid["state"], "ok"), labels[paid["state"]])
        if paid
        else ("", "Kein Betrag gemeldet" if sponsored and job.get("video") else "–")
    )
    return {
        "production": production,
        "publication": publication,
        "submission": submission,
        "payment": payment,
    }


def proofs(job, active, now):
    """Requirements after publication. Missing numbers stay open instead of counting as zero."""
    rules = briefing.current(job.get("rules")) if job.get("rules") else None
    if not rules:
        return []
    given = job.get("proofs") or {}
    live = bool(job.get("video")) and job.get("requested") == "public"
    sent = job.get("sent", now)
    rows = []

    def add(key, state, text, due=None):
        proof = given.get(key)
        # A person can confirm an open point, but not overrule a measured shortfall.
        if proof and state in ("open", "due"):
            state = "ok"
        rows.append(
            {
                "key": key,
                "label": PROOFS[key],
                "state": state,
                "text": text,
                "due": due,
                "proof": proof,
            }
        )

    if rules["external_approval"]:
        add("external_approval", "open", "Vor dem Posten einholen und Beleg eintragen.")
    if not live:
        return rows
    if briefing.manual(job, active):
        add(
            "submission",
            "due",
            rules["approval"]
            or "Link beim Veranstalter einreichen und Beleg eintragen.",
            sent + DAY,
        )
    others = [p.title() for p in rules["platforms"] if p != "youtube"]
    if others:
        add(
            "platforms",
            "due",
            f"Auch auf {', '.join(others)} veröffentlichen oder Ausnahme belegen.",
            sent + DAY,
        )
    if rules["likes"]:
        likes = job.get("likes")
        add(
            "likes",
            "open" if not job.get("checked") else "ok" if likes is not None else "fail",
            "Noch nicht abgerufen."
            if not job.get("checked")
            else f"{likes} Likes sichtbar."
            if likes is not None
            else "YouTube liefert keine Likes. In YouTube Studio einblenden.",
        )
    if rules["days"]:
        until = sent + rules["days"] * DAY
        gone = job.get("checked") and job.get("visibility") not in (None, "public")
        add(
            "days",
            "fail" if gone else "ok" if now >= until else "later",
            "Video ist nicht mehr öffentlich."
            if gone
            else f"{max(0, int((now - sent) // DAY))} von {rules['days']} Tagen online.",
            until,
        )
    if rules["engagement"]:
        views, likes = job.get("views"), job.get("likes")
        if not views or likes is None:
            add(
                "engagement",
                "open",
                f"Mindestens {fit.percent(rules['engagement'])}. Noch keine vollständigen Messwerte.",
            )
        else:
            rate = (likes + (job.get("comments") or 0)) / views * 100
            add(
                "engagement",
                "ok" if rate >= rules["engagement"] else "fail",
                f"{fit.percent(rate)} von mindestens {fit.percent(rules['engagement'])}. Likes und Kommentare je Aufruf.",
            )
    if rules["share"]:
        shares = job.get("countries")
        manual = (given.get("share") or {}).get("value")
        value = sum(shares.get(c, 0) for c in rules["countries"]) if shares else manual
        need = f"mindestens {fit.percent(rules['share'])} aus {', '.join(rules['countries']) or 'den Zielländern'}"
        if value is None:
            add("share", "open", f"{need[0].upper()}{need[1:]}. Messwert fehlt.")
        else:
            add(
                "share",
                "ok" if value >= rules["share"] else "fail",
                f"{fit.percent(value)} gemessen, {need}.",
            )
    if re.search(r"ticket|demogra", rules["approval"] + " " + rules["audience"], re.I):
        credited = (job.get("payment") or {}).get("state")
        add(
            "ticket",
            "due" if credited else "later",
            "Nach Erreichen der Mindestvergütung nachreichen.",
        )
    return rows


def tasks(data, statuses, now, budget=None):
    """What needs a person today, most urgent first."""
    rows = []
    profiles = data.get("profiles") or {}

    def add(level, title, text, tab, job=None, campaign=None, due=None, action=None):
        rows.append(
            {
                "level": level,
                "title": title,
                "text": text,
                "tab": tab,
                "job": job,
                "campaign": campaign,
                "due": due,
                "action": action,
            }
        )

    if data.get("paused"):
        add(
            1,
            "Veröffentlichungen sind pausiert",
            "Uploads und Einreichungen ruhen. Die Produktion läuft weiter.",
            "Veröffentlichungen",
            action="unpause",
        )
    if data.get("halted"):
        add(
            2,
            "Produktion ist pausiert",
            "Schnitt und Cloud-Anfragen warten. Fertige Clips bleiben verfügbar.",
            "Übersicht",
            action="unhalt",
        )
    if budget:
        if budget["open"]:
            add(
                1,
                "Ungeklärte Cloud-Kosten",
                f"{len(budget['open'])} Anfragen ohne sichere Abrechnung. Beim Anbieter nachsehen.",
                "Verbindungen",
            )
        if budget["warning"]:
            add(0 if budget["warning"] >= 95 else 2, f"Cloud-Limit zu {budget['percent']:.0f} % verwendet".replace(".", ","),
                "Bei Erreichen der Grenze pausieren nur Cloud-Aufgaben.", "Verbindungen")  # fmt: skip
    for campaign in data["campaigns"]:
        profile = profiles.get(campaign["id"])
        if profile and briefing.outdated(campaign, profile):
            add(
                0,
                "Kampagnentext geändert",
                f"{campaign['name']} · Briefing neu einlesen und betroffene Clips prüfen.",
                "Kampagnen",
                campaign=campaign["id"],
            )
    for job in data["jobs"]:
        name = job.get("title") or job["campaign"]["name"]
        uid = job["id"]
        if job.get("removed") and not job.get("video") and job["phase"] != "uncertain":
            continue
        if job["phase"] == "uncertain":
            add(
                0,
                "Uploadstatus unklar",
                f"{name} · Abgleich mit YouTube nötig. Kein zweiter Upload.",
                "Veröffentlichungen",
                uid,
                action="reconcile",
            )
        release = job.get("release") or {}
        if release.get("status") == "held" and not job.get("video"):
            add(
                0,
                "Veröffentlichung angehalten",
                f"{name} · {release.get('reason', '')}",
                "Veröffentlichungen",
                uid,
            )
        if job.get("wants"):
            add(
                1,
                "Originaldatei wird gebraucht",
                f"{name} · {job['wants']['name']}",
                "Prüfbereich",
                uid,
            )
        elif job["phase"] == "failed" and not job.get("removed"):
            add(
                1,
                "Schnitt fehlgeschlagen",
                f"{name} · {job.get('error', '')}",
                "Prüfbereich",
                uid,
                action="resume" if job.get("resumable") else None,
            )
        if job["phase"] == "preview" and not job.get("removed") and not job["demo"]:
            points = findings.outstanding(job)
            if points:
                add(
                    2,
                    f"{len(points)} Punkte prüfen",
                    f"{name} · {points[0]['title']}",
                    "Prüfbereich",
                    uid,
                )
            elif not release and not job.get("approved_at"):
                add(3, "Bereit zur Sichtung", name, "Prüfbereich", uid)
            if job.get("hold"):
                add(
                    1,
                    "Automatik wartet auf dich",
                    f"{name} · {job['hold'][0]}",
                    "Prüfbereich",
                    uid,
                )
        if statuses.get(uid, {}).get("submission", ("",))[1] == "Einreichung offen":
            add(
                0,
                "Einreichungsfrist läuft",
                name,
                "Veröffentlichungen",
                uid,
                due=job["sent"] + WINDOW,
                action="submit",
            )
        if decision(job) == "requested":
            add(
                0,
                "Nachforderung des Anbieters",
                f"{name} · {(job.get('decision') or {}).get('reason') or job.get('review_reason') or 'Der Anbieter hat die Auszahlung markiert. Im Creator-Konto nachsehen.'}",
                "Veröffentlichungen",
                uid,
            )
        if job.get("video"):
            for row in proofs(job, profiles.get(job["campaign"]["id"]), now):
                if row["state"] in ("due", "fail") or (
                    row["state"] == "open" and now - job.get("sent", now) > DAY
                ):
                    add(
                        1 if row["state"] != "open" else 2,
                        row["label"],
                        f"{name} · {row['text']}",
                        "Veröffentlichungen",
                        uid,
                        due=row["due"],
                    )
    rows.sort(key=lambda r: (r["level"], r["due"] or 9e12))
    return rows


def metrics(data, since=0, api=None):
    """Key figures on the level that the available evidence supports."""
    campaigns = {}
    jobs = [
        j
        for j in data["jobs"]
        if not j["demo"] and j.get("sent", j["created"]) >= since
    ]
    # Discarded clips have no date of their own and only count in the full view.
    lost = {} if since else data.get("lost_effort") or {}
    names = {c["id"]: c["name"] for c in data["campaigns"]}
    for job in jobs:
        names.setdefault(job["campaign"]["id"], job["campaign"]["name"])
    costs = [c for c in data.get("costs") or [] if c["at"] >= since]
    for cid in {*(j["campaign"]["id"] for j in jobs), *lost}:
        mine = [j for j in jobs if j["campaign"]["id"] == cid]
        campaigns[cid] = figures(
            mine, lost.get(cid, 0), [c for c in costs if c["campaign"] == cid]
        )
        campaigns[cid].update(id=cid, name=names.get(cid, "Entfernte Kampagne"))
    total = figures(jobs, sum(lost.values()), costs)
    gone = [d for d in data.get("discarded") or [] if d["at"] >= since]
    for cid, entry in [*campaigns.items(), (None, total)]:
        entry["discarded"] = sum(cid is None or d["campaign"] == cid for d in gone)
        entry["api"] = (
            sum((api or {}).values()) if cid is None else (api or {}).get(cid, 0)
        )
        entry["produced"] = entry["clips"] + entry["discarded"]
    incidents = [
        dict(e, job=j["id"], title=j.get("title") or j["campaign"]["name"])
        for j in jobs
        for e in j.get("events", [])
        if e["kind"] == "incident"
    ]
    total["incidents"] = incidents
    return {
        "total": total,
        "campaigns": sorted(campaigns.values(), key=lambda c: c["name"]),
    }


def figures(jobs, lost, costs):
    approved = [j for j in jobs if j.get("approved_at") or j.get("video")]
    minutes = (sum(j.get("effort", 0) for j in jobs) + lost) / 60
    states = [decision(j) for j in jobs if j.get("video")]
    accepted, rejected = states.count("accepted"), states.count("rejected")
    money = {}
    for job in jobs:
        pay = job.get("payment")
        if pay and pay["state"] != "open":
            money[pay["currency"]] = money.get(pay["currency"], 0) + pay["amount"]
    spent = {}
    for cost in costs:
        spent[cost["currency"]] = spent.get(cost["currency"], 0) + cost["amount"]
    timed = [j["seconds"] for j in jobs if j.get("seconds")]
    return {
        "clips": len(jobs),
        "approved": len(approved),
        "recut": round(
            100 * sum(bool(j.get("revisions")) for j in approved) / len(approved)
        )
        if approved
        else None,
        "minutes": round(minutes, 1),
        "minutes_per_clip": round(minutes / len(approved), 1)
        if approved and minutes
        else None,
        "first_pass": round(
            100 * sum(not j.get("revisions") for j in approved) / len(approved)
        )
        if approved
        else None,
        "accepted": accepted,
        "decided": accepted + rejected,
        "waiting": sum(s in ("pending", "requested") for s in states),
        "views": sum(j.get("views") or 0 for j in jobs),
        "credited": money,
        "costs": spent,
        # Without a confirmed amount per clip there is no hourly figure.
        "per_hour": {
            c: round((v - spent.get(c, 0)) / minutes * 60) for c, v in money.items()
        }
        if minutes >= 1
        else {},
        "seconds": round(sum(timed) / len(timed)) if timed else None,
        "bytes": sum(j.get("bytes", 0) for j in jobs),
    }


def note(job, kind, text, **extra):
    """Append-only history. Cleaning up local files keeps it."""
    job.setdefault("events", []).append(
        dict(at=time.time(), kind=kind, text=text, **extra)
    )
    del job["events"][:-200]
