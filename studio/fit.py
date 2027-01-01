"""Explain which campaign suits the own channel. Unknown values stay unknown."""

from datetime import date
from statistics import median

from . import briefing

STATES = {"ok": 0, "open": 1, "fail": 2}
LANGUAGES = {"de": "Deutsch", "en": "Englisch"}


def money(value, currency):
    return f"{value / 100:.2f} {currency.upper()}".replace(".", ",")


def percent(value):
    """German decimal comma, without a trailing zero."""
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " %"


def views_of(jobs, owner):
    """Public studio uploads of this channel that had at least a day to collect views."""
    return [
        j["sample"]["views"] if j.get("sample") else j["views"]
        for j in jobs
        if j.get("requested") == "public"
        and j.get("owner") == owner
        and j.get("views") is not None
        and (j.get("sample") or j.get("checked", 0) - j.get("sent", 0) >= 86400)
    ]


def minutes_of(jobs, campaign=None):
    """Measured review time per approved clip, with the number of clips behind it."""
    pool = [j for j in jobs if campaign is None or j["campaign"]["id"] == campaign]
    done = [j for j in pool if j.get("approved_at") or j.get("video")]
    if not done:
        return None, 0
    return sum(j.get("effort", 0) for j in pool) / 60 / len(done), len(done)


def effective(campaign, audience):
    """Rate per 1,000 views for this channel. Country rates need the channel's audience."""
    rates = campaign.get("country_rates")
    if not rates:
        rate = campaign.get("rate") or {}
        return (rate, "") if rate.get("value") else ({}, "")
    currency = rates["groups"][0]["rate"]["currency"]
    shares = audience.get("countries") or {}
    if not shares:
        return {}, "Vergütung nach Land. Ohne Kanaldaten nicht berechenbar."
    total, known = 0.0, 0.0
    for group in rates["groups"]:
        share = sum(shares.get(c, 0) for c in group["countries"]) / 100
        total += share * group["rate"]["value"]
        known += share
    total += max(0, 1 - known) * (rates.get("other") or {}).get("value", 0)
    return (
        {"value": round(total, 1), "currency": currency},
        "Vergütung nach Land, mit den Ländern deines Kanals gewichtet.",
    )


def checks(campaign, profile, audience, can_submit, today=None):
    today = today or date.today()
    rows = []

    def add(state, label, text):
        rows.append({"state": state, "label": label, "text": text})

    if campaign.get("manual"):
        add(
            "open",
            "Plattform",
            "Von Hand erfasst. Plattform und Laufzeit beim Anbieter prüfen.",
        )
        states = {
            "joined": ("ok", "Nach deiner Angabe beigetreten."),
            "invited": ("open", "Eingeladen. Beitritt beim Anbieter abschließen."),
            "available": (
                "open",
                "Verfügbar, noch nicht beigetreten. Beitritt beim Anbieter.",
            ),
        }
        state, text = states[campaign.get("membership", "joined")]
        add(state, "Teilnahme", text)
    else:
        add("ok", "Plattform", "YouTube ist zugelassen.")
        if campaign.get("membership") == "listed":
            add(
                "ok",
                "Teilnahme",
                "Beigetreten oder eingeladen. Content Rewards unterscheidet das in der Liste nicht.",
            )
    rules = briefing.current(profile["rules"]) if profile else None
    languages = audience.get("languages") or []
    if not rules:
        add("open", "Briefing", "Noch kein bestätigtes Profil. Regeln unbekannt.")
    else:
        if briefing.outdated(campaign, profile):
            add("open", "Briefing", "Kampagnentext beim Anbieter geändert. Neu prüfen.")
        else:
            add("ok", "Briefing", "Profil bestätigt.")
        lang = rules["language"]
        if lang == "auto":
            add("open", "Sprache", "Keine Sprache im Profil festgelegt.")
        elif not languages:
            add(
                "open",
                "Sprache",
                f"{LANGUAGES[lang]} verlangt. Kanalsprachen nicht hinterlegt.",
            )
        elif lang in languages:
            add("ok", "Sprache", f"{LANGUAGES[lang]} passt zum Kanal.")
        else:
            add(
                "fail",
                "Sprache",
                f"{LANGUAGES[lang]} verlangt, der Kanal führt diese Sprache nicht.",
            )
        if rules["file_only"]:
            add(
                "open",
                "Material",
                "Freigegebene Originaldatei erforderlich. Verfügbarkeit prüfen.",
            )
        else:
            add("ok", "Material", "Keine bestimmte Originaldatei verlangt.")
        if rules["watermark"] and not profile.get("logo"):
            add("open", "Logo", "Original-Logo fehlt noch.")
        if rules["external_approval"]:
            add("open", "Freigabe", "Vorabfreigabe des Veranstalters nötig.")
        clarified = profile.get("clarified") or {}
        for text in profile.get("conflicts") or []:
            add(
                "ok" if text in clarified else "open",
                "Widerspruch",
                text + (" Geklärt." if text in clarified else ""),
            )
        if rules["share"] and rules["countries"]:
            shares = audience.get("countries") or {}
            places = ", ".join(rules["countries"])
            if not shares:
                add(
                    "open",
                    "Länderanteil",
                    f"{percent(rules['share'])} aus {places} verlangt. Kanaldaten fehlen.",
                )
            else:
                mine = sum(shares.get(c, 0) for c in rules["countries"])
                add(
                    "ok" if mine >= rules["share"] else "fail",
                    "Länderanteil",
                    f"{percent(rules['share'])} aus {places} verlangt, der Kanal liegt bei {percent(mine)}.",
                )
    deadline = (rules or {}).get("deadline")
    if deadline:
        try:
            left = (date.fromisoformat(deadline) - today).days
            add(
                "fail" if left < 0 else "ok",
                "Frist",
                "Abgelaufen." if left < 0 else f"Noch {left} Tage bis {deadline}.",
            )
        except ValueError:
            add("open", "Frist", "Enddatum nicht lesbar.")
    else:
        add("open", "Frist", "Kein Enddatum bekannt.")
    add(
        "open",
        "Restbudget",
        "Unbekannt. Content Rewards übermittelt es nicht. Auf der Kampagnenseite prüfen.",
    )
    if briefing.manual({"campaign": campaign, "rules": rules or {}}, profile):
        add(
            "ok",
            "Einreichung",
            "Manuell mit Nachweis. Das Studio führt die Checkliste.",
        )
    elif not can_submit:
        add("open", "Einreichung", "Kein Schreibzugriff auf Content Rewards erkannt.")
    elif not rules:
        add("open", "Einreichung", "Einreichungsweg erst nach dem Briefing bekannt.")
    else:
        add("ok", "Einreichung", "Direkt über Content Rewards möglich.")
    return rows


def estimate(campaign, views, rate):
    """Range from own results. Below five clips the basis is named as thin."""
    if campaign.get("kind") != "cpm" or not rate.get("value"):
        return None
    if not views:
        return {
            "n": 0,
            "text": "Noch keine eigenen Aufrufzahlen. Kein Ertrag geschätzt.",
        }
    ordered = sorted(views)
    low, mid, high = (
        ordered[len(ordered) // 4],
        median(ordered),
        ordered[min(len(ordered) - 1, 3 * len(ordered) // 4)],
    )
    cap = (campaign.get("cap") or {}).get("value")
    least = (campaign.get("least") or {}).get("value") or 0

    def pay(count):
        # Below the minimum payout a submission earns nothing.
        amount = count * rate["value"] / 1000
        if amount < least:
            return 0
        return min(amount, cap) if cap else amount

    currency = rate.get("currency", "")
    text = f"{money(pay(low), currency)} bis {money(pay(high), currency)} je Clip, geschätzt aus {len(views)} eigenen Clips."
    if len(views) < 5:
        text += " Sehr kleine Datenbasis."
    if least and not pay(mid):
        text += f" Der mittlere Clip erreicht die Mindestvergütung von {money(least, currency)} nicht."
    return {
        "n": len(views),
        "low": pay(low),
        "mid": pay(mid),
        "high": pay(high),
        "currency": currency,
        "text": text,
    }


def rank(data, can_submit, today=None):
    """Eligibility first, then money per currency. Currencies are never mixed."""
    audience = data.get("audience") or {}
    jobs = data["jobs"]
    views = views_of(jobs, (data.get("channel") or {}).get("id"))
    overall, _ = minutes_of(jobs)
    rows = []
    for campaign in data["campaigns"]:
        profile = (data.get("profiles") or {}).get(campaign["id"])
        listed = checks(campaign, profile, audience, can_submit, today)
        failed = [c for c in listed if c["state"] == "fail"]
        unclear = [c for c in listed if c["state"] == "open"]
        own, n = minutes_of(jobs, campaign["id"])
        minutes = own if n else overall
        rate, basis = effective(campaign, audience)
        guess = estimate(campaign, views, rate)
        value = guess["mid"] if guess and guess["n"] >= 3 else None
        per_hour = value / minutes * 60 if value is not None and minutes else None
        reasons = [c["text"] for c in failed]
        if not failed:
            reasons += [
                c["text"]
                for c in listed
                if c["state"] == "ok" and c["label"] in ("Sprache", "Länderanteil")
            ]
            if unclear:
                reasons.append(f"{len(unclear)} offene Punkte vor dem Start klären.")
        if rate.get("value"):
            reasons.append(
                money(rate["value"], rate.get("currency", ""))
                + (
                    " je 1.000 Aufrufe."
                    if campaign.get("kind") == "cpm"
                    else " je Beitrag."
                )
            )
        if basis:
            reasons.append(basis)
        if minutes:
            reasons.append(
                f"Zuletzt {minutes:.0f} Minuten Handarbeit je freigegebenem Clip"
                + (" in dieser Kampagne." if n else " über alle Kampagnen.")
            )
        rows.append(
            {
                "rate": rate,
                "id": campaign["id"],
                "state": "fail" if failed else "open" if unclear else "ok",
                "checks": listed,
                "estimate": guess,
                "minutes": round(minutes, 1) if minutes else None,
                "per_hour": round(per_hour) if per_hour is not None else None,
                "currency": rate.get("currency", ""),
                "reasons": reasons,
                "_key": (
                    bool(failed),
                    campaign.get("kind") != "cpm",
                    rate.get("currency", "~"),
                    -(rate.get("value") or 0),
                ),
            }
        )
    # With enough own numbers the expected amount replaces the advertised rate.
    if rows and all(r["estimate"] and r["estimate"]["n"] >= 5 for r in rows):
        for row in rows:
            head = row["_key"][:3]
            row["_key"] = (*head, -(row["per_hour"] or row["estimate"]["mid"]))
    rows.sort(key=lambda r: r["_key"])
    for row in rows:
        row.pop("_key")
        value = row["rate"].get("value") or 0
        # Compare only with campaigns that are possible and pay in the same currency.
        if row["state"] == "fail" and any(
            other["state"] != "fail"
            and other["currency"] == row["currency"]
            and value > (other["rate"].get("value") or 0)
            for other in rows
        ):
            row["reasons"].insert(
                0, "Höher vergütet, aber für diesen Kanal derzeit ungeeignet."
            )
    return rows
