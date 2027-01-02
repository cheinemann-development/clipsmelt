"""Analyze each source once, then render independent vertical previews.

Every clip is rendered from its own scene.mp4, so corrections never need the
original recording again.
"""

import math
import os
import re
import shutil
import subprocess
import sys
import textwrap
import uuid
from bisect import bisect_right
from contextlib import contextmanager, suppress

from clipagent.media import ffmpeg as ff
from clipagent.media import reframe, render, transcribe

from . import (
    briefing,
    disclosure,
    hearing,
    layout,
    polish,
    refine,
    rework,
    search,
    speaker,
    transcripts,
)
from .accounts import Problem


def opening(folder, text, base="clip.mp4", top=350):
    """Make every revision from the clean export. Never layer one hook on another."""
    if not text:
        return base
    ass = polish.hook_ass(text, top)
    (folder / "opening.ass").write_text(ass, encoding="utf-8")
    name = "opening-" + uuid.uuid4().hex + ".mp4"
    try:
        ff.ffmpeg(
            "-i",
            base,
            "-vf",
            "subtitles=opening.ass",
            "-c:v",
            "libx264",
            "-preset",
            os.getenv("RENDER_PRESET", "veryfast"),
            "-crf",
            "17",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            name,
            cwd=folder,
        )
        if not ff.probe(folder / name).has_audio:
            raise Problem("Einstieg konnte nicht gerendert werden.")
    except (OSError, ff.FFmpegError, subprocess.TimeoutExpired, Problem):
        with suppress(OSError):
            (folder / name).unlink(missing_ok=True)
        raise Problem(
            "Einstieg konnte nicht gerendert werden. Die bisherige Vorschau bleibt verfügbar."
        ) from None
    return name


def repair_timing(words, duration):
    """Whisper can align several consecutive tokens to the same instant.

    Fit those tokens into a short gap or share a neighbouring word's time.
    Never move the following verse or stretch a word across a long pause.
    """
    ordered = sorted(
        (dict(w) for w in words if 0 <= w["s"] <= w["e"] <= duration + 0.2),
        key=lambda w: w["s"],
    )
    result = []
    i = 0
    while i < len(ordered):
        w = ordered[i]
        if w["e"] > w["s"]:
            result.append(w)
            i += 1
            continue
        start = w["s"]
        first = i
        while i < len(ordered) and ordered[i]["s"] == ordered[i]["e"] == start:
            i += 1
        group = ordered[first:i]
        limit = ordered[i]["s"] if i < len(ordered) else duration
        end = min(start + 0.12 * len(group), limit, duration)
        if end - start < 0.06 * len(group):
            if i < len(ordered) and ordered[i]["s"] < duration:
                group.append(ordered[i])
                end = min(ordered[i]["e"], duration)
                i += 1
            elif result and start - result[-1]["e"] < 0.2:
                group.insert(0, result.pop())
                start = group[0]["s"]
        if end <= start:
            continue
        step = (end - start) / len(group)
        for n, token in enumerate(group):
            result.append(dict(token, s=start + n * step, e=start + (n + 1) * step))
    return result


def batch_count(requested, duration, low):
    target = requested or max(1, int(duration // max(60, low)))
    return max(1, min(10, target, int(duration // low)))


def non_overlapping(candidates, limit):
    """Weighted interval scheduling. Prefer the fullest batch, then total score."""
    ordered = sorted(candidates, key=lambda x: x["end"])
    ends = [w["end"] for w in ordered]
    previous = [bisect_right(ends, w["start"], hi=i) for i, w in enumerate(ordered)]
    row = [(0, 0, ())] * (len(ordered) + 1)
    for _ in range(limit):
        result = [(0, 0, ())]
        for i, w in enumerate(ordered):
            count, score, path = row[previous[i]]
            take = (count + 1, score + w["score"], (*path, i))
            result.append(max(result[-1], take, key=lambda item: item[:2]))
        row = result
    return [ordered[i] for i in row[-1][2]]


DANGLING = {
    "and", "but", "so", "because", "which", "that", "or", "then", "und", "aber", "weil",
    "dass", "oder", "denn", "deshalb", "sondern", "also",
}  # fmt: skip


def similar(a, b):
    """Shared vocabulary of two passages between 0 and 1."""
    x, y = (
        {t for t in map(rework.plain, c["text"].split()) if len(t) > 3} for c in (a, b)
    )
    if min(len(x), len(y)) < 5:
        return 0.0
    return len(x & y) / min(len(x), len(y))


def passages(words, energy, duration, low, high, exclude, inside=None):
    """Every possible passage of the recording with its local score, and what was refused.

    `inside`: permitted windows. A passage never leaves the one it begins in.
    """
    if inside:
        found, refused = [], []
        for a, b in inside:
            part = [w for w in words if a <= w["s"] and w["e"] <= b + 0.2]
            good, bad = passages(part, energy, min(b, duration), low, high, exclude)
            # A passage may not begin before its window for the sake of a breath.
            found += [dict(c, start=max(a, c["start"]), window=[a, b]) for c in good]
            refused += bad
        return found, refused
    words = sorted(
        [w for w in words if 0 <= w["s"] < w["e"] <= duration + 0.2],
        key=lambda w: w["s"],
    )
    blocked = [x.strip().casefold() for x in exclude.split(",") if x.strip()]
    candidates, refused = [], []
    last = -100
    for i, first in enumerate(words):
        start = max(0, first["s"] - 0.10)
        boundary = (
            not i
            or words[i - 1]["w"].endswith((".", "?", "!"))
            or first["s"] - words[i - 1]["e"] > 0.45
        )
        if not boundary and start - last < max(2, low / 3):
            continue
        last = start
        if start + low > duration:
            break
        end = min(start + high, duration)
        span = []
        for j in range(i, min(i + 1200, len(words))):
            if words[j]["e"] > end + 0.01:
                break
            span.append(words[j])
        if not span:
            continue
        good = [
            j
            for j, w in enumerate(span)
            if w["e"] >= start + low and w["w"].endswith((".", "?", "!"))
        ]
        hanging = False
        if good:
            # A new question without its answer does not belong to the end.
            tail = rework.tail_question(span[: good[-1] + 1])
            closed = [j for j in good if not tail or j < tail["at"]]
            hanging = bool(tail) and not closed
            span = span[: (closed or good)[-1] + 1]
        end = min(end, max(start + low, span[-1]["e"] + 0.18))
        txt = " ".join(w["w"] for w in span)
        item = {"start": start, "end": end, "text": txt}
        if any(phrase in txt.casefold() for phrase in blocked):
            refused.append(dict(item, code="banned", reason="Enthält einen ausgeschlossenen Begriff"))  # fmt: skip
            continue
        levels = energy[int(start) : int(end) + 1] or [-45]
        opens = rework.plain(first["w"]) in DANGLING
        score = (
            2 * boundary
            + 2 * bool(good)
            - 1.5 * opens
            - 1.5 * hanging
            + int("?" in txt[:120])
            + min(3, len(span) / (end - start))
            + sum(levels) / len(levels) / 20
            - max(0, end - span[-1]["e"] - 1)
        )
        reasons = [
            text
            for ok, text in (
                (boundary, "beginnt an einer Satzgrenze"),
                (good, "endet mit vollständigem Satz"),
                ("?" in txt[:120], "Frage im Einstieg"),
                (len(span) / (end - start) > 2, "dichtes Gespräch"),
            )
            if ok
        ]
        # A little leading/trailing audio should not put adjacent words on screen.
        following = words[i + len(span) : i + len(span) + 12]
        candidates.append(
            dict(
                item,
                score=score,
                words=span,
                complete=boundary and bool(good) and not opens and not hanging,
                why=", ".join(reasons),
                after=" ".join(w["w"] for w in following),
            )
        )
    return candidates, refused


def distinct(candidates, first=()):
    """Different passages in the order of their local score: whole statements first.

    `first`: the local selection. It always takes part, so a model never has less to
    choose from than the run without one would deliver.

    This is the wide choice for a model. Variants of the same place or the same words
    are dropped, so a number of passages really means that many subjects.
    """
    kept = [(item, search.vocabulary(item["text"])) for item in first]
    for item in sorted(
        candidates, key=lambda c: (not c["complete"], -c["score"], c["start"])
    ):
        own = search.vocabulary(item["text"])
        if any(
            search.share(item, other) > 0.5 or search.alike(own, known) > 0.75
            for other, known in kept
        ):
            continue
        kept.append((item, own))
    return [item for item, _ in kept]


def moments(
    words, energy, duration, low, high, exclude, limit=1, report=None, inside=None
):
    """Complete statements only. `report` collects why other passages were left out."""
    candidates, refused = passages(words, energy, duration, low, high, exclude, inside)
    if limit > 1 and candidates:
        # A batch contains fewer clips rather than half sentences or repeats.
        whole = [c for c in candidates if c["complete"]]
        refused += [
            dict(
                c,
                code="incomplete",
                reason="Kein vollständiger Gedanke: Anfang oder Ende fehlt",
            )
            for c in candidates
            if whole and not c["complete"]
        ]
        pool = whole or candidates
        while True:
            chosen = non_overlapping(pool, limit)
            twin = next(
                (
                    (
                        min(a, b, key=lambda c: c["score"]),
                        max(a, b, key=lambda c: c["score"]),
                    )
                    for n, a in enumerate(chosen)
                    for b in chosen[n + 1 :]
                    if similar(a, b) > 0.75
                ),
                None,
            )
            if not twin:
                break
            pool = [c for c in pool if c is not twin[0]]
            refused.append(
                dict(
                    twin[0],
                    code="duplicate",
                    reason=f"Sagt fast dasselbe wie ab {twin[1]['start']:.0f} s",
                )
            )
        refused += [
            dict(
                c,
                code="overlap",
                reason="Überschneidet sich mit einer besseren Passage",
            )
            for c in pool
            if not any(c is x for x in chosen)
        ]
        if report is not None:
            report.extend(summary(refused, chosen))
        return chosen
    ranked = []
    for item in sorted(candidates, key=lambda x: -x["score"]):
        if all(abs(prev["start"] - item["start"]) >= low * 0.6 for prev in ranked):
            ranked.append(item)
        if len(ranked) == 8:
            break
    if report is not None:
        refused += [
            dict(c, code="surplus", reason="Schwächer als die gewählte Passage")
            for c in ranked[1:]
        ]
        report.extend(summary(refused, ranked[:1]))
    if not ranked:
        raise Problem(
            "Keine passende Passage. Länge, Ausschlüsse und Untertitel prüfen."
        )
    return ranked


def summary(refused, chosen, limit=12):
    """One line per passage that is not already part of a chosen clip."""
    result = []
    # The reason of a complete statement says more than that of its fragments.
    for item in sorted(refused, key=lambda c: (not c.get("complete"), c["start"])):
        taken = [(c["start"], c["end"]) for c in chosen] + [
            (r["start"], r["end"]) for r in result
        ]
        length = item["end"] - item["start"]
        if any(
            min(item["end"], e) - max(item["start"], s) > length / 2 for s, e in taken
        ):
            continue
        result.append(
            {
                "start": round(item["start"], 1),
                "end": round(item["end"], 1),
                "text": item["text"][:140],
                "reason": item["reason"],
                "code": item.get("code", ""),
            }
        )
        if len(result) == limit:
            break
    return sorted(result, key=lambda r: r["start"])


def fetch(video_id, folder):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video_id):
        raise Problem("Bitte nur die 11 Zeichen der YouTube-Video-ID eintragen.")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "yt_dlp",
            "--ignore-config",
            "--no-playlist",
            "--no-progress",
            "--max-filesize",
            "4G",
            "-f",
            "bv*[height<=1080]+ba/b[height<=1080]",
            "--merge-output-format",
            "mp4",
            "--remux-video",
            "mp4",
            "-o",
            str(folder / "source.%(ext)s"),
            "https://www.youtube.com/watch?v=" + video_id,
        ],
        timeout=3600,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def fixture(folder):
    ff.ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=360x640:rate=30:duration=6",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=250:duration=6",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        str(folder / "source.mp4"),
    )
    (folder / "captions.srt").write_text(
        "1\n00:00:00,150 --> 00:00:02,800\nDer lokale Test läuft.\n\n2\n00:00:03,000 --> 00:00:05,900\nGrüße aus dem Schnittstudio!",
        encoding="utf-8",
    )


def recognize(folder, job, duration, progress, *, report=None, source_hash=None):
    sub = folder / "captions.srt"
    if sub.exists():
        progress("Untertitel lesen")
        return transcribe.load_subtitles(sub)
    rap = job.get("profile") == "rap"
    vocal = folder / "vocals.wav"
    use_vocal = rap and vocal.exists()
    if use_vocal:
        info = ff.probe(vocal)
        if not info.has_audio or abs(info.duration - duration) > 0.5:
            raise Problem(
                "Die Gesangsspur muss bei Sekunde 0 beginnen und so lang wie das Video sein (±0,5 s)."
            )
    model = job.get("whisper") or ("medium" if rap else None)
    mode = "Rap · Gesangsspur" if use_vocal else ("Rap · Mix" if rap else "Sprache")
    source = vocal if use_vocal else folder / "source.mp4"
    language = job["language"] or None
    cuts = spans(job, duration)
    windows = cuts or [(0.0, duration)]
    cache = None
    if job.get("directory") and job.get("cache", True):
        progress("Transkript-Cache prüfen")
        cache = transcripts.Cache(
            folder.parent,
            source_hash or transcripts.fingerprint(source),
            model=model,
            language=language,
            mode=mode,
            duration=duration,
        )
    results = [cache.read(a, b) if cache else None for a, b in windows]
    hits = sum(result is not None for result in results)
    cached = sum(
        b - a
        for (a, b), result in zip(windows, results, strict=True)
        if result is not None
    )
    total = sum(b - a for a, b in windows)
    meter = transcripts.Meter("Whisper", total, cached=cached)
    if report:
        report(meter)
    models = {}
    used = set()
    fallback = False
    done = cached
    words = []
    try:
        for i, ((start, end), result) in enumerate(
            zip(windows, results, strict=True), 1
        ):
            if result is not None:
                words.extend(result)
                used.add(cache.model)
                continue
            prefix = f"Bereich {i}/{len(windows)}" if cuts else "Gesamte Aufnahme"
            length = end - start
            transcript = transcribe.transcribe(
                source,
                model_size=model,
                language=language,
                vad=not rap,
                focus_mix=rap and not use_vocal,
                allow_fallback=model is None,
                log=lambda _: None,
                window=(start, end) if cuts else None,
                models=models,
                on_stage=lambda stage, p=prefix: progress(f"{p} · {stage}"),
                on_segment=lambda position, base=done, span=length: meter.advance(
                    base + min(position, span)
                ),
            )
            used.add(transcript["model"])
            fallback |= bool(transcript.get("fallback"))
            # Times from Whisper are relative to the decoded audio. Repair and
            # bound each window before restoring its original timeline.
            aligned = []
            for word in repair_timing(transcript["words"], length):
                left = max(start, round(start + word["s"], 6))
                right = min(end, round(start + word["e"], 6))
                if right > left:
                    aligned.append(dict(word, s=left, e=right))
            if (
                cache
                and not transcript.get("fallback")
                and transcript["model"] == cache.model
            ):
                cache.save(start, end, aligned)
            words.extend(aligned)
            done += length
            meter.advance(done)
    finally:
        if report:
            report(None)
        if cache:
            cache.prune()
    if hits:
        mode += f" · {hits}/{len(windows)} aus Cache"
    if cache and cache.failed:
        mode += " · Cache nicht verfügbar"
    return {
        "words": sorted(words, key=lambda w: w["s"]),
        "model": ", ".join(sorted(used)),
        "mode": mode,
        "fallback": fallback,
        "cache_hits": hits,
    }


def spans(job, duration):
    """The passages that may be read at all: chosen ones, or the ones a briefing permits."""
    if job.get("cuts"):
        return [(c["start"], c["end"]) for c in job["cuts"]]
    merged = []
    for a, b in sorted(job.get("allowed") or []):
        a, b = max(0.0, a), min(b, duration)
        if b <= a:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def prepare(folder, job, progress, *, report=None, source_hash=None, known=None):
    """`known`: words of an earlier recognition of the same order, used again after a break."""
    if job["demo"]:
        fixture(folder)
    elif job.get("source_id"):
        progress("Quellvideo laden")
        fetch(job["source_id"], folder)
    source = folder / "source.mp4"
    info = ff.probe(source)
    if (
        not info.width
        or not info.height
        or not info.has_audio
        or not 1 <= info.duration <= 14400
    ):
        raise Problem("Video mit Ton und höchstens vier Stunden Länge erforderlich.")
    cuts = job.get("cuts")
    if cuts and any(c["end"] > info.duration for c in cuts):
        raise Problem(
            "Zeitmarke hinter dem Videoende. Originaldatei und Versatz prüfen."
        )
    if job.get("allowed") and not spans(job, info.duration):
        raise Problem(
            "Die im Briefing freigegebenen Zeitbereiche liegen hinter dem Videoende. Originaldatei und Versatz prüfen."
        )
    transcript = (
        dict(known)
        if known
        else recognize(
            folder, job, info.duration, progress, report=report, source_hash=source_hash
        )
    )
    if cuts:
        progress("Zeitmarken mit Untertiteln abgleichen")
        return (
            info,
            transcript,
            briefing.timed_clips(cuts, transcript["words"], job["exclude"]),
            "Zeitmarken aus Briefing",
        )
    progress("Sprachpausen und Lautstärke auswerten")
    inside = spans(job, info.duration)
    available = sum(b - a for a, b in inside) or info.duration
    limit = batch_count(job.get("count", 1), available, job["low"])
    # Room for the spoken notice, so that it never has to cover the talk.
    top = max(job["low"], job["high"] - job.get("notice_room", 0.0))
    high = min(top, max(job["low"], available / limit * 0.9)) if limit > 1 else top
    if inside:
        # Delivered captions hold the whole recording. Only the released part may go on from here.
        transcript["words"] = [
            w for w in transcript["words"]
            if any(a - 0.05 <= (w["s"] + w["e"]) / 2 <= b + 0.05 for a, b in inside)
        ]  # fmt: skip
    words, energy = transcript["words"], ff.audio_energy_per_second(source)
    skipped, candidates = [], []
    # Without a local passage the topic search may still find one, and the order keeps its report.
    with suppress(Problem):
        candidates = moments(
            words, energy, info.duration, job["low"], high, job["exclude"], limit, skipped, inside
        )  # fmt: skip
    transcript.update(skipped=skipped, wanted=limit)
    if job.get("use_ai") and not job["demo"]:
        # Without this wide choice a model would only see what the local score prefers.
        wide = passages(words, energy, info.duration, job["low"], top, job["exclude"], inside)[0]  # fmt: skip
        transcript["pool"] = distinct(wide, candidates if limit > 1 else candidates[:1])
    if limit > 1:
        return info, transcript, candidates, "Lokale Stapelauswahl"
    return info, transcript, candidates[:1], "Lokale Bewertung"


def sound_clip(source, start, end):
    """Small mono track of one range for a second recognition."""
    return subprocess.run(
        [
            ff._bin("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{end - start:.3f}",
            "-i",
            str(source),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "aac",
            "-b:a",
            "48k",
            "-f",
            "mp4",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-",
        ],  # fmt: skip
        check=True,
        capture_output=True,
        timeout=600,
    ).stdout


_models = None


@contextmanager
def one_model():
    """Several short recognitions in a row load the speech model only once."""
    global _models
    outer, _models = _models, {} if _models is None else _models
    try:
        yield
    finally:
        _models = outer


def hear(scene, start, end, job):
    """Local recognition of a short range. Word times are measured, not guessed."""
    result = transcribe.transcribe(
        scene, model_size=job.get("whisper"), language=job.get("language") or None, vad=False, focus_mix=False,
        allow_fallback=True, log=lambda _: None, window=(start, end),
        models={} if _models is None else _models,
    )  # fmt: skip
    words = [
        dict(w, s=round(start + w["s"], 3), e=round(start + w["e"], 3))
        for w in repair_timing(result["words"], end - start)
    ]
    return words, result["model"]


SILENT = (transcribe.TranscriptionUnavailable, OSError, ValueError, RuntimeError)


def hear_all(path, job):
    """The finished sound, recognised passage by passage.

    One pass over the whole clip would smooth a repeated start away, exactly the
    fault this check has to find. Raises when no local speech model is available.
    """
    try:
        spans = rework.listen(path)
    except (OSError, ValueError, ImportError):
        spans = []
    duration = ff.probe(path).duration
    words, model = [], ""
    with one_model():
        for a, b in hearing.windows(spans, duration):
            found, model = hear(path, a, b, job)
            words += [w for w in found if a - 0.05 <= (w["s"] + w["e"]) / 2 <= b + 0.05]
    return hearing.whole(sorted(words, key=lambda w: w["s"])), model


def second_pass(scene, words, heard, duration, job, db=None):
    """Recognise suspicious passages again, each on its own.

    Audible speech without a caption and caption words that span a silence are the
    places where the first pass dropped a repeated start or a short reaction.
    Returns the completed words, the added ones and a note for the check area.
    """
    flagged = hearing.stretched(words, heard)
    spans = hearing.suspects(words, heard, duration)
    if db is not None and len(db):
        # A break inside one word: both sides are recognised on their own. Read in one
        # piece, the recogniser would smooth the second start away again.
        for i, at in hearing.breaks(words, db, hearing.talking(db, heard)):
            _range, left, right = hearing.halves(words, i, at, duration)
            spans = [(a, b) for a, b in spans if b <= left[0] or a >= right[1]]
            spans += [left, right]
            flagged = sorted({*flagged, i})
        spans.sort()
    if not spans:
        return words, [], {}
    found, model = [], ""
    try:
        with one_model():
            for a, b in spans:
                got, model = hear(scene, a, b, job)
                got = [w for w in got if a <= (w["s"] + w["e"]) / 2 <= b]
                found += polish.grouped(got, job)
    except SILENT:
        return (
            words,
            [],
            {"spans": len(spans), "error": "Lokales Sprachmodell nicht verfügbar."},
        )
    rework.glossary(found, polish.terms(job), job.get("rules", {}).get("aliases", []))
    merged, added = hearing.merge(words, found, flagged)
    return merged, added, {"spans": len(spans), "model": model, "added": len(added)}


def began_before(source, start, until, job):
    """Whether a word that began before the scene is still spoken at its first picture.

    Only the recording before the scene shows that. A recognition that finds no word
    in the opening sound proves nothing: it loses a short reaction just as easily.
    """
    if source is None or start < 0.3:
        return False
    try:
        got, _ = hear(source, max(0.0, start - 2.0), start + until, job)
    except SILENT:
        return False
    # The one word at the first picture, with a clear part of it before the scene.
    across = [w for w in got if w["e"] >= start + 0.08]
    return len(across) == 1 and across[0]["s"] <= start - 0.12


def opening_cut(scene, db, words, heard, duration, job, before=None):
    """Sound of a word that began before the clip starts. Returns a cut entry or None.

    `before` is the recording and the place of the scene in it. Without it, or without
    a speech model, the cut stays a suggestion.
    """
    found = hearing.cut_in(db, hearing.talking(db, heard))
    if not found:
        return None
    at, onset = found
    covered = [w for w in words if w["s"] < at - 0.06]
    free = not covered
    if covered:
        # Is the first caption word the sound before the break, or the one behind it?
        try:
            got, _ = hear(scene, max(0.0, at - 0.02), min(duration, at + 4.0), job)
        except SILENT:
            got = None
        if got:
            said = [hearing.key(w["w"]) for w in got[:2]]
            have = [hearing.key(w["w"]) for w in words[:3]]
            if said[0] == have[0] and (
                len(said) < 2 or len(have) < 2 or said[1] == have[1]
            ):
                free = True
                first = words[0]
                first["s"] = round(
                    max(at + 0.01, min(got[0]["s"], first["e"] - 0.08)), 3
                )
                first["e"] = round(max(first["e"], first["s"] + 0.08), 3)
                first["retimed"] = True
            elif len(have) > 1 and said[0] == have[1]:
                return None
    # A missing caption proves no remainder: a short reaction is lost just as easily.
    sure = free and bool(before) and began_before(*before, at, job)
    return rework._entry(
        "start",
        0.0,
        at,
        "Wortrest am Anfang",
        f"Beim ersten Bild läuft bereits Ton, bis {at:.2f} s. "
        + (
            "Die Aufnahme davor zeigt: Das Wort begann vor dem Clip."
            if sure
            else "Ob das ein Wortrest ist, ließ sich nicht sicher erkennen. Anhören."
        ),
        sure,
    )


def closing_cut(db, words, duration, turns=()):
    """A question at the very end whose answer is no longer in the clip. Entry or None."""
    tail = rework.tail_question(words, turns)
    if not tail:
        return None
    last = words[tail["at"] - 1]["e"]
    at = min(last + 0.25, max(last + 0.03, tail["s"] - 0.06))
    quiet = hearing.quiet(db, at) if len(db) else at
    at = quiet if last - 0.02 <= quiet <= tail["s"] + 0.02 else at
    return rework._entry(
        "end",
        at,
        duration,
        tail["text"],
        f"Der Clip endet mit der neuen Frage „{tail['text'][:60]}“ ohne Antwort."
        + ("" if tail["sure"] else " Sie kann auch rhetorisch gemeint sein."),
        tail["sure"],
    )


def extract(source, folder, start, end, name="scene.mp4"):
    """A short, clean working copy. All later corrections start from this file."""
    scene = folder / name
    ff.ffmpeg(
        "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(source.resolve()),
        "-map", "0:v:0", "-map", "0:a:0", "-c:v", "libx264", "-preset", "veryfast",
        "-crf", "15", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
        "-ar", "48000", "-movflags", "+faststart", str(scene),
    )  # fmt: skip
    return scene


def timeline(scene, out, parts, lead):
    """Apply removed passages and an optional still opening for the spoken notice.

    Picture and sound are cut by frame and sample numbers of the same cut list, so
    they cannot drift apart however many passages are removed.
    """
    fps, rate = rework.FPS, 48000
    per = rate // fps
    n = len(parts)
    graph = [
        f"[0:v]fps={fps},split={n}" + "".join(f"[sv{i}]" for i in range(n)),
        f"[0:a]aresample={rate},asplit={n}" + "".join(f"[sa{i}]" for i in range(n)),
    ]
    labels = ""
    for i, (a, b) in enumerate(parts):
        first, last = round(a * fps), round(b * fps)
        graph.append(
            f"[sv{i}]trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS[v{i}]"
        )
        fade = max(0.0, (last - first) / fps - 0.012)
        graph.append(
            f"[sa{i}]atrim=start_sample={first * per}:end_sample={last * per},asetpts=PTS-STARTPTS,"
            f"afade=t=in:d=0.012,afade=t=out:st={fade:.4f}:d=0.012[a{i}]"
        )
        labels += f"[v{i}][a{i}]"
    # Repeat the last picture briefly, so rounding never makes the picture end before the sound.
    graph.append(
        f"{labels}concat=n={n}:v=1:a=1[vj][ac];"
        "[vj]tpad=stop_duration=0.2:stop_mode=clone[vc]"
    )
    if lead:
        frames = round(lead * fps)
        graph.append(f"[vc]tpad=start={frames}:start_mode=clone[v]")
        graph.append(f"[ac]adelay={frames * per}S:all=1[a]")
    else:
        graph += ["[vc]null[v]", "[ac]anull[a]"]
    ff.ffmpeg(
        "-i", str(scene), "-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(out),
    )  # fmt: skip
    return out


def framing(scene, job, edit, info):
    """Detect speakers once per scene. Manual decisions are merged at render time."""
    if edit.get("auto") is None:
        choose = (
            speaker.choose
            if job.get("speaker_zoom") and job.get("profile") != "rap"
            else reframe.choose
        )
        rf = choose(scene, 0.0, info.duration, info.width, info.height)
        edit["auto"] = {
            "mode": rf.mode,
            "x": rf.center_x,
            "reason": rf.reason,
            "segments": [list(s) for s in rf.segments],
        }
    auto = edit["auto"]
    manual = edit.get("shots") or []
    if manual and info.width > info.height:
        segments = rework.merge_framing(auto["segments"], manual)
        return reframe.Reframe(
            "speaker" if segments else "blurfit",
            reason=f"Bildausschnitt von Hand · {len(manual)} Vorgaben",
            segments=segments,
        )
    return reframe.Reframe(
        auto["mode"],
        center_x=auto["x"],
        reason=auto["reason"],
        segments=tuple(tuple(s) for s in auto["segments"]),
    )


def still(scene, parts, words, at, length):
    """Whether the cut sound is quiet from `at` for `length` seconds, measured by level."""
    try:
        db = hearing.envelope(hearing.samples(scene))
    except (OSError, ValueError):
        return False
    level = hearing.talking(db, [(w["s"], w["e"]) for w in words])
    moments = [
        rework.unmoved(at + k * hearing.STEP, parts)
        for k in range(int(length / hearing.STEP) + 1)
    ]
    return hearing.silent(db, level, moments)


def compose(folder, job, edit, logo=None):
    """Render scene.mp4 and the edit decisions into folder/work. Nothing else is touched."""
    scene = folder / edit.get("scene_file", "scene.mp4")
    work = folder / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    info = ff.probe(scene)
    rf = framing(scene, job, edit, info)
    parts = rework.parts_of(rework.plan(edit))
    length = sum(b - a for a, b in parts)
    words = rework.move_words(edit["words"], parts)
    if not words:
        raise Problem("Nach dem Schnitt bleibt kein Untertitel übrig.")
    # Audible voice on the cut conversation, with or without a caption.
    speech = [
        (rework.moved(a, parts), rework.moved(b, parts))
        for a, b in edit.get("heard", [])
    ]
    speech = [(a, b) for a, b in speech if b - a > 0.05]
    sponsored = job["campaign"]["id"] != "local"
    voice = folder / "voice.wav"
    offset = lead = spoken = 0.0
    covers, conflict, said = False, None, (0.0, 0.0)
    if sponsored and voice.exists():
        spoken = ff.probe(voice).duration
        if not 0.25 < spoken < min(length, 10):
            raise Problem(
                "Der gesprochene Werbehinweis muss kürzer als Clip und 10 Sekunden sein."
            )
        # The recording may open or close with silence. Only its sound needs room.
        said = hearing.audible(voice) or (0.0, spoken)
        need = said[1] - said[0]
        # The sound of the recording cannot begin before its own opening silence is over.
        gap = disclosure.placement(
            words, 0, length, need, speech, hearing.SAFETY, hearing.SAFETY, said[0]
        )
        if gap is not None and not speech:
            # Nothing was heard in this scene at all, so a gap between captions proves
            # no pause. The level of the cut sound has to show it.
            gap = gap if still(scene, parts, edit["words"], gap, need) else None
        if gap is not None:
            offset = round(gap - said[0], 3)
        elif length + said[1] + 0.12 <= job["high"] and said[1] + 0.12 <= 9.9:
            # Hold the first picture, then let the conversation start cleanly.
            lead = math.ceil((said[1] + 0.12) * rework.FPS) / rework.FPS
        else:
            covers = True
            hit = next(
                (
                    (a, b)
                    for a, b in sorted(speech + [(w["s"], w["e"]) for w in words])
                    if b > said[0] and a < said[1]
                ),
                (said[0], said[1]),
            )
            conflict = [round(max(hit[0], said[0]), 2), round(min(hit[1], said[1]), 2)]
    cut = bool(lead) or len(parts) != 1 or parts[0][0] > 0
    base = timeline(scene, work / "base.mp4", parts, lead) if cut else scene
    words = rework.move_words(edit["words"], parts, lead)
    if cut and rf.segments:
        rf = reframe.Reframe(
            rf.mode,
            rf.center_x,
            rf.reason,
            rework.move_segments(rf.segments, parts, lead),
        )
    duration = length + lead if cut else min(length, info.duration)
    position = briefing.POSITIONS[job.get("rules", {}).get("position", "top")]
    try:
        boxes = layout.faces(base, rf, info.width, info.height, duration)
    except (OSError, ValueError, subprocess.SubprocessError, layout.cv2.error):
        boxes = []
    place = layout.choose(boxes, position if logo else None, lead)
    label = "Werbung · #Ad" if job["language"] != "en" else "Ad · Paid promotion"
    out = render.render(
        base,
        0.0,
        # Half a picture more, so reading by time never drops the last one of the cut list.
        duration + (0.5 / rework.FPS if cut else 0.0),
        words,
        work,
        rf,
        info.width,
        info.height,
        {
            "required_on_screen_text": [label] if sponsored else [],
            "caption_words": 2,
            "caption_sentences": True,
            "safe_layout": True,
            "caption_y": place["caption"],
            "caption_accent": "#B4FF67",
        },
        logo=logo,
        logo_y=position,
    )
    if spoken:
        quiet = (
            f"volume=0.22:enable='between(t,{offset + said[0]:.3f},{offset + said[1]:.3f})'"
            if not lead
            else "anull"
        )
        ff.ffmpeg(
            "-i",
            str(out.path),
            "-i",
            str(voice),
            "-filter_complex",
            f"[0:a]{quiet}[bed];"
            f"[1:a]loudnorm=I=-15:TP=-2:LRA=8,aresample=48000,adelay={round(offset * 1000)}:all=1[vo];"
            "[bed][vo]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]",
            "-map",
            "0:v",
            "-map",
            "[a]",
            "-c:v",
            "copy",
            "-ar",
            "48000",
            "-c:a",
            "aac",
            "-t",
            f"{duration:.3f}",
            "-movflags",
            "+faststart",
            str(work / "mix.mp4"),
        )
        (work / "mix.mp4").replace(out.path)
    (work / "base.mp4").unlink(missing_ok=True)
    result = ff.probe(out.path)
    if (
        (result.width, result.height) != (1080, 1920)
        or not result.has_audio
        or not job["low"] - 0.1 <= result.duration <= job["high"] + 0.1
    ):
        raise Problem(
            "Ausgabe erfüllt die gewählten Format- oder Längenvorgaben nicht."
        )
    return {
        "duration": round(result.duration, 2),
        "text": " ".join(w["w"] for w in words),
        "timeline": [
            {k: w[k] for k in ("w", "s", "e", "intended") if k in w} for w in words
        ],
        "rendered_logo": job.get("logo", "") if logo else "",
        "audit_required": True,
        "framing": rf.reason if job.get("speaker_zoom") or edit.get("shots") else "",
        "landscape": info.width > info.height,
        "layout": place,
        "logo_box": logo_box(logo, position),
        "lead": lead,
        "voice_offset": offset,
        "voice_mixed": bool(spoken),
        "voice_covers": covers,
        "voice_conflict": conflict,
        "voice_span": [round(offset + said[0], 3), round(offset + said[1], 3)]
        if spoken
        else None,
        # One cut list for picture, sound, words, zooms, notice and all checks.
        "plan": rework.plan(edit, lead),
        "voiced": [[round(a + lead, 2), round(b + lead, 2)] for a, b in speech],
    }


def logo_box(logo, top):
    """Rectangle of the rendered logo. It keeps its size from the confirmed profile."""
    image = layout.cv2.imread(str(logo), layout.cv2.IMREAD_UNCHANGED) if logo else None
    if image is None:
        return None
    h, w = image.shape[:2]
    return [(1080 - w) // 2, top, w, h]


def commit(folder, name="clip.mp4"):
    """Publish a finished composition. Until here the previous version stays intact."""
    work = folder / "work"
    (work / "clip.mp4").replace(folder / name)
    (work / "captions.ass").replace(folder / "captions.ass")
    shutil.rmtree(work, ignore_errors=True)
    return name


def begin(source_folder, folder, job, clip, scene="scene.mp4"):
    """Create scene and edit decisions for a new clip."""
    start, end, name = clip["start"], clip["end"], scene
    scene = extract(source_folder / "source.mp4", folder, start, end, name)
    duration = min(end - start, ff.probe(scene).duration)
    words = []
    for w in clip["words"]:
        s, e = max(0.0, w["s"] - start), min(duration, w["e"] - start)
        if e > s:
            words.append(dict(w, s=round(s, 3), e=round(e, 3)))
    try:
        heard = rework.listen(scene)
    except (OSError, ValueError, ImportError):
        heard = []
    first = [dict(w) for w in words]
    rap = job.get("profile") == "rap"
    # Delivered captions, songs and the demo are never completed or shortened here.
    automatic = (
        not job["demo"] and not rap and not (source_folder / "captions.srt").exists()
    )
    second, note, db = [], {}, None
    if automatic:
        with suppress(OSError, ValueError):
            db = hearing.envelope(hearing.samples(scene))
        if heard:
            words, second, note = second_pass(scene, words, heard, duration, job, db)
    # Every word keeps one id from here on, also those only the second recognition heard.
    refine.label(words, start)
    edit = {
        "duration": duration,
        # Delivered captions spread their words evenly. Those times prove nothing.
        "measured": automatic,
        "original": first,
        "second": second,
        "listening": note,
        "words": words,
        "heard": [[round(a, 2), round(b, 2)] for a, b in heard],
        "cuts": [],
        "shots": [],
        "auto": None,
        "after": clip.get("after", "") or (clip.get("context") or {}).get("after", ""),
        # Place of this scene in the recording. Source and output time stay separate.
        "offset": round(start, 3),
        "scene_file": name,
    }
    if job["demo"]:
        return edit
    extra, turns = [], []
    if automatic and db is not None and len(db):
        head = opening_cut(
            scene,
            db,
            words,
            heard,
            duration,
            job,
            (source_folder / "source.mp4", start),
        )
        if head:
            extra.append(head)
        late = rework.lead_in(words, head["end"] if head else 0.0, job["low"], duration)
        if late:
            extra.append(late)
        if job.get("speaker_zoom"):
            info = ff.probe(scene)
            if info.width > info.height:
                rf = framing(scene, job, edit, info)
                turns = [
                    (a[1] + b[0]) / 2
                    for a, b in zip(rf.segments, rf.segments[1:], strict=False)
                    if abs(a[2] - b[2]) > 0.15
                ]
        edit["turns"] = [round(t, 2) for t in turns]
        ending = closing_cut(db, words, duration, turns)
        if ending:
            extra.append(ending)
    edit["cuts"] = rework.suggest(
        words,
        duration,
        heard,
        job["low"],
        rap,
        job.get("auto_cut", True),
        turns=turns,
        extra=extra,
        snap=(lambda t: hearing.quiet(db, t)) if db is not None and len(db) else None,
    )
    return edit


def render_clip(
    source_folder, folder, job, info, transcript, winner, ranker, fine=None
):
    """`fine` completes the cut list with checked proposals before anything is rendered."""
    voice = source_folder / "voice.wav"
    if source_folder != folder and voice.exists():
        # Keep each preview auditable after deleting another member of this batch.
        shutil.copyfile(voice, folder / "voice.wav")
    edit = begin(source_folder, folder, job, winner)
    if fine:
        edit = fine(edit)
    logo = source_folder / "campaign.png" if job.get("logo") else None
    meta = compose(folder, job, edit, logo)
    commit(folder)
    rework.store(folder, edit)
    sponsored = job["campaign"]["id"] != "local"
    label = "Werbung · #Ad" if job["language"] != "en" else "Ad · Paid promotion"
    prefix = (label + "\n" + job["tags"]).strip() if sponsored else ""
    return {
        **meta,
        "base": "clip.mp4",
        "start": round(winner["start"], 2),
        "ranker": ranker,
        "why": winner.get("why", ""),
        "cut": {k: winner[k] for k in ("label", "note") if k in winner},
        "title": textwrap.shorten(
            re.sub("[<>]", "", meta["text"]), width=86, placeholder=" …"
        ),
        "prefix": prefix,
        "description": prefix if sponsored else job["tags"],
        "speech": transcript["model"],
        "recognition": transcript.get("mode", "Untertiteldatei"),
        "fallback": transcript.get("fallback", False),
    }
