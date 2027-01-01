"""Cautious comparison of own results. Small samples are named as such."""

from statistics import median

DAY = 86400
ENOUGH = 5
WINDOW = 90


def groups_of(job):
    sample, length = job["sample"], job.get("duration") or 0
    yield "Titelstil", sample["style"]
    yield "Einstieg", "Mit Texteinblender" if job.get("hook") else "Ohne Texteinblender"
    yield "Dauer", next((name for top, name in ((20, "Bis 20 s"), (35, "20 bis 35 s"), (60, "35 bis 60 s")) if length <= top), "Über 60 s")  # fmt: skip
    yield "Thema", job["campaign"]["name"]
    yield (
        "Schnitt",
        "Mit Kürzungen"
        if any(c.get("applied") for c in job.get("suggestions") or [])
        else "Ohne Kürzungen",
    )


def quartiles(values):
    values = sorted(values)
    half = len(values) // 2
    low, high = values[:half] or values, values[-half:] if half else values
    return median(low), median(high)


def compare(jobs, owner, now):
    """Only public clips of one channel, measured at the same age, from the same period."""
    pool = [
        j
        for j in jobs
        if owner
        and j.get("owner") == owner
        and j.get("requested") == "public"
        and j.get("sample")
        and now - j.get("sent", 0) <= WINDOW * DAY
    ]
    found = {}
    for job in pool:
        for dimension, name in groups_of(job):
            found.setdefault(dimension, {}).setdefault(name, []).append(
                job["sample"]["views"]
            )
    rows, advice = [], []
    for dimension, names in found.items():
        listed = []
        for name, views in names.items():
            low, high = quartiles(views)
            listed.append(
                {"dimension": dimension, "name": name, "n": len(views), "median": median(views), "low": low, "high": high,
                 "enough": len(views) >= ENOUGH}
            )  # fmt: skip
        listed.sort(key=lambda r: -r["median"])
        rows += listed
        solid = [r for r in listed if r["enough"]]
        # A hint needs two solid groups whose middle halves do not overlap.
        if len(solid) > 1 and solid[0]["low"] > solid[-1]["high"]:
            best, worst = solid[0], solid[-1]
            advice.append(
                f"{dimension}: „{best['name']}“ lag mit Median {best['median']:.0f} über „{worst['name']}“ mit {worst['median']:.0f} Aufrufen "
                f"({best['n']} und {worst['n']} Clips). Ein Zusammenhang, kein Beweis für die Ursache."
            )
    return {
        "clips": len(pool),
        "days": WINDOW,
        "enough": ENOUGH,
        "rows": rows,
        "advice": advice,
    }
