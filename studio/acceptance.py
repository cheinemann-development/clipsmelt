"""Acceptance of a finished export against an acceptance catalogue, without its project.

    python -m studio.acceptance --reference OLD.mp4 --manifest CASES.json --report OUT/baseline.json
    python -m studio.acceptance --reference OLD.mp4 --candidate NEW.mp4 --manifest CASES.json --report OUT/vergleich.json
    python -m studio.acceptance --package FOLDER --reports OUT [--new A=NEW.mp4]

The file is analysed on its own first: streams, decodability, the level of the sound,
speech recognised passage by passage, and the burned-in texts read back from the
pictures. Only then the result is compared with the labels of the catalogue. Labels,
file names, hashes and the times of the catalogue never steer a measurement. The
times only say where to look in the old export, and for a new export the place is
found again by what is said there.

Everything runs on this computer. Reports hold measured values and recognised text,
so they must be written outside the repository.
"""

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

import cv2
import numpy as np

from clipagent.media import ffmpeg as ff

from . import claims, hearing, media, ocr, polish, quality, rework
from .accounts import Problem

# Changes whenever the measurement itself changes, so that an old one is not reused.
MEASURE = 2
PASSED, FAILED, OPEN, BLOCKED = (
    "bestanden",
    "fehlgeschlagen",
    "manuell offen",
    "blockiert",
)
ROOT = Path(__file__).resolve().parent.parent
CRITERIA = Path(__file__).with_name("abnahme") / "kriterien.json"


# Seconds of real silence that separate the notice from the talk in a finished file.
APART = 0.08


class Stop(Exception):
    """The run cannot give a result. The text says what is missing and how to go on."""


# --- independent analysis ----------------------------------------------------


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def external(command):
    """A local recognition program: „… {media} {out} {start} {end}“, one call per passage."""
    parts = shlex.split(command, posix=os.name != "nt")

    def hear(path, start, end, _job):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "words.json"
            values = {"media": str(path), "out": str(out), "start": f"{start:.3f}", "end": f"{end:.3f}"}  # fmt: skip
            argv = [p.format(**values).strip('"') for p in parts]
            try:
                subprocess.run(argv, check=True, capture_output=True, timeout=900)
                words = json.loads(out.read_text("utf-8"))["words"]
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                raise RuntimeError(
                    f"Erkennungsprogramm fehlgeschlagen: {exc}"
                ) from None
        windowed = "{start}" in command
        return [
            {"w": w["w"], "s": float(w["s"]), "e": float(w["e"])}
            for w in words
            if windowed or start - 0.05 <= float(w["s"]) <= end + 0.05
        ], "lokales Programm"

    return hear


def analyse(path, language, hear, cache=None, step=0.1, tag=""):
    """Everything that can be measured on the file alone."""
    sha = digest(path)
    name = hashlib.sha256(
        f"{MEASURE}|{sha}|{step}|{language}|{tag}".encode()
    ).hexdigest()[:16]
    stored = cache / f"analyse-{name}.json" if cache else None
    if stored and stored.is_file():
        # Only a complete measurement is reused. A missing part is tried again.
        data = json.loads(stored.read_text("utf-8"))
        if data["speech"].get("words") and data["text"] is not None:
            return data
    info = ff.probe(path)
    audio = next((s for s in info.raw["streams"] if s.get("codec_type") == "audio"), {})
    data = {
        "sha256": sha,
        "size": path.stat().st_size,
        "step": step,
        "video": {
            "width": info.width,
            "height": info.height,
            "fps": round(info.fps, 3) if info.fps else None,
            "duration": round(info.duration, 3),
            "audio": info.has_audio,
            "audio_rate": int(audio.get("sample_rate") or 0),
        },
        "decodable": quality.intact(path),
    }
    sound = hearing.samples(path)
    db = hearing.envelope(sound)
    try:
        heard = rework.listen(path)
    except (OSError, ValueError, ImportError):
        heard = []
    level = hearing.talking(db, heard)
    tail = db[-8:] if len(db) > 8 else db
    data["sound"] = {
        "heard": [[round(a, 2), round(b, 2)] for a, b in heard],
        "level": round(level, 1),
        "cut_in": hearing.cut_in(db, level),
        # Sound that jumps out of a digitally silent still opening into a running word.
        "hard_starts": hearing.hard_starts(db, level),
        # Speech that still runs at the very last moment is a cut-off answer.
        "cut_out": bool(len(tail)) and float(tail.min()) > level - 14,
        "db": [round(float(v), 1) for v in db],
    }
    words, model, problem, unclear = [], "", "", []
    if hear:
        try:
            with media.one_model():
                for a, b in hearing.windows(heard, info.duration):
                    found, model = hear(path, a, b, {"language": language})
                    words += [
                        w
                        for w in found
                        if a - 0.05 <= (w["s"] + w["e"]) / 2 <= b + 0.05
                    ]

                def again(a, b):
                    got, _ = hear(path, a, b, {"language": language})
                    return [w for w in got if a - 0.05 <= (w["s"] + w["e"]) / 2 <= b + 0.05]  # fmt: skip

                # A long word with a break inside hides a second start. Read both sides alone.
                words = hearing.whole(sorted(words, key=lambda w: w["s"]))
                words, unclear = hearing.deepen(words, db, level, info.duration, again)
        except media.SILENT as exc:
            detail = " ".join(str(exc).split())[:140]
            words, problem = (
                [],
                "lokales Sprachmodell nicht verfügbar"
                + (f" ({detail})" if detail else ""),
            )
    else:
        problem = "Keine Spracherkennung gewählt."
    data["speech"] = {
        "words": sorted(words, key=lambda w: w["s"]),
        "model": model,
        "problem": problem,
        "unclear": unclear,
    }
    data["text"] = ocr.timeline(path, step)
    if stored:
        stored.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def faces(path, start, end, count=8):
    """In how many sampled pictures of a passage a face is found."""
    root = Path(cv2.data.haarcascades)
    detectors = [
        cv2.CascadeClassifier(str(root / f"haarcascade_{k}.xml"))
        for k in ("frontalface_default", "profileface")
    ]
    video, hits, taken = cv2.VideoCapture(str(path)), 0, 0
    try:
        fps = video.get(cv2.CAP_PROP_FPS) or 30
        for i in range(count):
            video.set(
                cv2.CAP_PROP_POS_FRAMES,
                round((start + (end - start) * (i + 0.5) / count) * fps),
            )
            ok, frame = video.read()
            if not ok:
                continue
            taken += 1
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            hits += any(
                len(d.detectMultiScale(image, 1.1, 5, minSize=(48, 48)))
                for d, image in (
                    (detectors[0], gray),
                    (detectors[1], gray),
                    (detectors[1], cv2.flip(gray, 1)),
                )
            )
    finally:
        video.release()
    return hits, taken


# --- where a passage of the old export is in a new one -----------------------------


def said(data, start, end, pad=0.0):
    return [
        t
        for t in hearing.tokens(data["speech"]["words"])
        if start - pad <= (t["s"] + t["e"]) / 2 <= end + pad
    ]


def _reach(texts, known, k, step):
    """The passage up to words of it said again: at least two, behind at most two others."""
    while True:
        n, other = k + step, 0
        while 0 <= n < len(texts) and texts[n] not in known and other < 2:
            n, other = n + step, other + 1
        m = n
        while 0 <= m < len(texts) and texts[m] in known:
            m += step
        if abs(m - n) < 2:
            return k
        k = m - step


def locate(old, new, window):
    """Find the passage of `window` (seconds in the old export) in the new one by its words."""
    spoken = said(old, *window, pad=0.3)
    want = [t["t"] for t in spoken]
    have = hearing.tokens(new["speech"]["words"])
    if len(want) < 2 or not have:
        return None
    texts = [t["t"] for t in have]
    match = SequenceMatcher(None, want, texts, autojunk=False)
    blocks = [b for b in match.get_matching_blocks() if b.size]
    if sum(b.size for b in blocks) < max(2, 0.4 * len(set(want))):
        return None
    # A phrase said again beside the passage belongs to it, also behind a word or two.
    # Otherwise a new repetition would fall outside the passage checked for exactly that.
    known = set(want)
    i = _reach(texts, known, blocks[0].b, -1)
    j = _reach(texts, known, blocks[-1].b + blocks[-1].size - 1, 1)
    # Room without words inside the old passage stays part of the new one: a phrase
    # said again there, behind another word, must not fall outside either.
    lead = max(0.3, spoken[0]["s"] - window[0])
    tail = max(0.3, window[1] - spoken[-1]["e"])
    return have[i]["s"] - lead, have[j]["e"] + tail


# --- criteria ------------------------------------------------------------------


def lines_of(data):
    return [
        (line["start"], line["end"], " ".join(line["variants"]), line["text"])
        for line in (data["text"] or {}).get("captions", [])
    ]


def notice_spans(data, language):
    return hearing.notices(data["speech"]["words"], language)


def differences(data, language, window=None):
    """Spoken words against the captions on screen, for the whole file or one passage."""
    ignore = [(a - 0.15, b + 0.15) for a, b in notice_spans(data, language)]
    found = hearing.compare(data["speech"]["words"], lines_of(data), None, ignore)
    if window:
        found = [i for i in found if window[0] - 0.2 <= i["t"] <= window[1] + 0.2]
    return found


def describe(issue):
    a, b, text = issue["t"], issue["until"], issue["text"]
    if issue["kind"] == "double":
        return f"„{text}“ {a:.1f}–{b:.1f} s ein weiteres Mal hörbar, nicht untertitelt"
    if issue["kind"] == "uncaptioned":
        return f"„{text}“ {a:.1f}–{b:.1f} s hörbar, kein Untertitel"
    if issue["kind"] == "wording" and not text:
        return f"bei {a:.1f} s im Bild „{issue['shown']}“, im Ton nicht erkannt"
    if issue["kind"] == "wording":
        return f"bei {a:.1f} s gehört „{text}“" + (
            f", im Bild „{issue['shown']}“" if issue["shown"] else ""
        )
    return f"Untertitel „{text}“ ab {a:.1f} s, gesprochen {abs(issue['ahead']):.1f} s {'später' if issue['ahead'] > 0 else 'früher'}"


def occurrences(tokens, phrase):
    n = len(phrase)
    return [
        (tokens[i]["s"], tokens[i + n - 1]["e"])
        for i in range(len(tokens) - n + 1)
        if all(hearing.alike(tokens[i + k]["t"], p) for k, p in enumerate(phrase))
    ]


def need_speech(data):
    if data["speech"]["problem"] or not data["speech"]["words"]:
        return (
            BLOCKED,
            "Spracherkennung fehlt: "
            + (data["speech"]["problem"] or "keine Wörter erkannt"),
            {},
        )
    return None


def need_text(data):
    if data["text"] is None:
        return BLOCKED, "Lokale Texterkennung fehlt (rapidocr nicht installiert).", {}
    return None


def clean_start(c, rule):
    sound, evidence = c.data["sound"], {}
    spoken = notice_spans(c.data, c.language)
    words = [
        w
        for w in c.data["speech"]["words"]
        if not any(a - 0.01 <= (w["s"] + w["e"]) / 2 <= b + 0.01 for a, b in spoken)
    ]
    if words:
        evidence["erstes_wort"] = [words[0]["w"], words[0]["s"]]
    if sound["cut_in"]:
        at, onset = sound["cut_in"]
        evidence.update(ton_bis=at, neuer_einsatz=onset, pegel_db=sound["level"])
        return (
            FAILED,
            f"Beim ersten Bild läuft bereits Ton. Bruch bei {at:.2f} s, neuer Einsatz bei {onset:.2f} s.",
            evidence,
        )
    # Behind a spoken notice the talk has its own beginning. The notice itself is none.
    for at, until, onset in sound.get("hard_starts") or []:
        if any(a - 0.3 <= at < b - 0.05 for a, b in spoken):
            continue
        if not spoken and at < 0.3:
            continue
        rest = " ".join(w["w"] for w in words if (w["s"] + w["e"]) / 2 < until)
        evidence.update(ton_ab=at, ton_bis=until, neuer_einsatz=onset, pegel_db=sound["level"], rest=rest)  # fmt: skip
        return (
            FAILED,
            f"Nach der Stille beginnt der Ton bei {at:.2f} s mitten in einem Wort. Bruch bei {until:.2f} s, erster ganzer Einsatz bei {onset:.2f} s.",
            evidence,
        )
    if need_speech(c.data) or not words:
        return (
            OPEN,
            "Kein Ton vor dem ersten Einsatz gemessen. Satzanfang ohne Spracherkennung nicht belegt.",
            evidence,
        )
    return (
        PASSED,
        f"Kein Ton vor dem ersten Einsatz. Erstes Wort „{words[0]['w']}“ bei {words[0]['s']:.2f} s.",
        evidence,
    )


def opening(c):
    """The title card of the first seconds: (reading, text). None without one."""
    seconds = c.profile.get("hook_seconds", 2)
    # An opening is centred and goes away again. Lettering of the scene does neither.
    found = [
        p
        for p in c.data["text"]["passing"]
        if p["first"] < seconds
        and abs((p["box"][0] + p["box"][2]) / 2 - 540) < 160
        and p["last"] < max(seconds + 2, 4)
    ]
    if not found:
        return None
    # Two lines of one card are read as two texts.
    best = max(found, key=lambda p: p["last"] - p["first"])
    card = [p for p in found if abs(p["first"] - best["first"]) <= 0.3 and abs(p["last"] - best["last"]) <= 0.3]  # fmt: skip
    card.sort(key=lambda p: p["y"] if "y" in p else p["box"][1])
    joined = " ".join(p["text"] for p in card)
    # The reader often takes a dollar sign in front of a figure for an „S“.
    return best, re.sub(r"(?<!\w)S(?=\d)", "$", joined).replace(" Al ", " AI ")


def hook(c, rule):
    if missing := need_text(c.data):
        return missing
    seconds = c.profile.get("hook_seconds", 2)
    card = opening(c)
    if not card:
        return FAILED, "In den ersten Sekunden steht kein eigener Einstieg im Bild.", {}
    best, text = card
    evidence = {
        "gelesen": text,
        "von": best["first"],
        "bis": best["last"],
        "feld": best["box"],
    }
    problems = []
    if best["first"] > 0.05:
        problems.append(f"erst ab {best['first']:.1f} s sichtbar")
    if best["last"] + c.data["text"]["step"] < seconds - 0.25:
        problems.append(f"nur bis {best['last']:.1f} s sichtbar")
    x, y, x2, y2 = best["box"]
    for other in c.data["text"]["static"]:
        a, b, a2, b2 = other["box"]
        if min(x2, a2) - max(x, a) > 4 and min(y2, b2) - max(y, b) > 4:
            problems.append(f"überdeckt „{other['text']}“")
    amounts = claims.numbers(text)
    if rule.get("amount") and not any(
        abs(n["value"] - rule["amount"]) < 1 and (n["limit"] or not rule.get("limit"))
        for n in amounts
    ):
        problems.append("nennt nicht den geforderten Betrag mit Einschränkung")
    if rule.get("period") and rule["period"] not in polish._named(polish.PERIODS, text):
        problems.append("nennt den Zeitraum nicht")
    unheard = need_speech(c.data)
    if not unheard:
        spoken = " ".join(w["w"] for w in c.data["speech"]["words"])
        for doubt in polish.hook_check(text, spoken):
            problems.append(f"{polish.REASONS[doubt['reason']]} („{doubt['raw']}“)")
    if problems:
        return (
            FAILED,
            f"Einstieg „{text}“: " + "; ".join(dict.fromkeys(problems)) + ".",
            evidence,
        )
    if unheard:
        # Readable, but whether it is said like this stays unproven without the sound.
        return unheard[0], f"Einstieg „{text}“ lesbar. {unheard[1]}", evidence
    return (
        PASSED,
        f"Einstieg „{text}“ von {best['first']:.1f} bis {best['last']:.1f} s lesbar und im Ton belegt.",
        evidence,
    )


def text(c, rule):
    if missing := need_text(c.data):
        return missing
    a, b = c.window
    shown = [
        line
        for line in c.data["text"]["captions"]
        if line["end"] > a - 0.5 and line["start"] < b + 0.5
    ]
    term = ocr.fold(rule["term"])
    good = [l for l in shown if any(term in ocr.fold(v) for v in l["variants"])]
    wrong = [
        v
        for l in shown
        for v in l["variants"]
        for token in v.split()
        if (hit := rework.near(token, [rule["term"]]))
        and hit[1] < 1.0
        and rework.certain(token, hit)
    ]
    evidence = {"zeilen": [[l["start"], l["end"], l["text"]] for l in shown]}
    if wrong:
        return (
            FAILED,
            f"Abweichende Schreibweise im Bild: {', '.join(sorted(set(wrong)))}.",
            evidence,
        )
    if not good:
        return (
            OPEN,
            f"„{rule['term']}“ in diesem Abschnitt nicht gelesen. Stelle ansehen.",
            evidence,
        )
    return (
        PASSED,
        f"„{good[0]['text']}“ von {good[0]['start']:.1f} bis {good[0]['end']:.1f} s, Marke in einem Wort und korrekt.",
        evidence,
    )


def said_once(c, rule):
    if missing := need_speech(c.data) or need_text(c.data):
        return missing
    a, b = c.window
    region = said(c.data, a, b, pad=0.4)
    phrase = hearing.canon(rule["phrase"])
    hits = occurrences(region, phrase)
    evidence = {
        "gehört": " ".join(t["t"] for t in region),
        "treffer": [[round(s, 2), round(e, 2)] for s, e in hits],
    }
    if not hits:
        return (
            OPEN,
            f"„{rule['phrase']}“ in diesem Abschnitt nicht erkannt. Stelle anhören.",
            evidence,
        )
    problems = []
    if len(hits) > 1:
        problems.append(
            f"„{rule['phrase']}“ {len(hits)}-mal hörbar ({', '.join(f'{s:.1f} s' for s, _ in hits)})"
        )
    nearby = [t["t"] for t in said(c.data, a, b, pad=3.0)]
    for token in rule.get("with", []):
        if not any(hearing.alike(t, token) for t in nearby):
            problems.append(f"„{token}“ fehlt im Ton")
    if rule.get("then"):
        after = [t["t"] for t in said(c.data, hits[-1][0], c.data["video"]["duration"])]
        want = hearing.canon(rule["then"])
        k = 0
        for t in after:
            k += k < len(want) and hearing.alike(t, want[k])
        if k < len(want):
            problems.append(f"„{rule['then']}“ folgt nicht vollständig")
    if rule.get("until_end") and c.data["sound"]["cut_out"]:
        problems.append("Ton bricht am Ende mitten in der Sprache ab")
    issues = differences(c.data, c.language, (a, b))
    problems += [describe(i) for i in issues if i["kind"] != "wording"]
    evidence["abweichungen"] = issues
    if problems:
        return FAILED, "; ".join(dict.fromkeys(problems)) + ".", evidence
    if issues:
        return (
            OPEN,
            f"„{rule['phrase']}“ einmal bei {hits[0][0]:.1f} s, der Wortlaut im Bild weicht aber ab, bitte anhören: "
            + "; ".join(describe(i) for i in issues)
            + ".",
            evidence,
        )
    return (
        PASSED,
        f"„{rule['phrase']}“ einmal bei {hits[0][0]:.1f} s, Untertitel dazu sichtbar und zeitgleich.",
        evidence,
    )


def notice(c, rule):
    if missing := need_speech(c.data):
        return missing
    limit = c.profile.get("spoken_notice_end_by_seconds", 10)
    found = notice_spans(c.data, c.language)
    evidence = {"ansagen": [[round(s, 2), round(e, 2)] for s, e in found]}
    if not found:
        return (
            OPEN,
            "Gesprochener Hinweis wurde nicht erkannt. Anfang anhören.",
            evidence,
        )
    problems = []
    if len(found) > 1:
        problems.append(f"{len(found)}-mal gesprochen")
    start, end = found[0]
    if end > limit:
        problems.append(f"endet erst bei {end:.1f} s, erlaubt sind {limit} s")
    talk = [
        w
        for w in c.data["speech"]["words"]
        if not any(s - 0.01 <= (w["s"] + w["e"]) / 2 <= e + 0.01 for s, e in found)
    ]
    before = max((w["e"] for w in talk if w["e"] <= start + 0.2), default=None)
    after = min((w["s"] for w in talk if w["s"] >= end - 0.2), default=None)
    evidence.update(
        gespräch_davor_bis=before, gespräch_danach_ab=after, abstand_soll=hearing.SAFETY
    )
    db, level = c.data["sound"]["db"], c.data["sound"]["level"]

    def silence(a, b):
        """Longest stretch of real quiet between two moments, in seconds."""
        best = run = 0
        for value in db[max(0, round(a / hearing.STEP)) : round(b / hearing.STEP)]:
            run = run + 1 if value < level - 16 else 0
            best = max(best, run)
        return best * hearing.STEP

    for label, other in (("davor", before), ("danach", after)):
        if other is None:
            continue
        gap = start - other if label == "davor" else other - end
        pause = (
            silence(other - 0.1, start + 0.1)
            if label == "davor"
            else silence(end - 0.1, other + 0.1)
        )
        evidence[f"stille_{label}"] = round(pause, 2)
        # Real silence between both separates them. The studio itself keeps more distance.
        if gap < 1.5 and pause < APART:
            problems.append(
                f"keine Pause zum Gespräch {label} (längste Stille {pause:.2f} s)"
            )
    if after is not None and after - end < 1.0:
        # Words right behind the notice that are much quieter than the talk were lowered under it.
        spoken = [w for w in talk if end - 0.2 <= w["s"] <= end + 1.0]
        if spoken:
            part = db[
                round(spoken[0]["s"] / hearing.STEP) : round(
                    spoken[-1]["e"] / hearing.STEP
                )
            ]
            # Silence between notice and talk is no lowered speech.
            part = [v for v in part if v > level - 22]
            if len(part) >= 10:
                loud = sorted(part)[int(len(part) * 0.65)]
                evidence["pegel_danach_db"] = loud
                if loud < level - 6:
                    problems.append(
                        f"Gespräch direkt danach um {level - loud:.0f} dB abgesenkt"
                    )
    if problems:
        return (
            FAILED,
            f"Ansage {start:.2f}–{end:.2f} s: " + "; ".join(problems) + ".",
            evidence,
        )
    return (
        PASSED,
        f"Ansage einmal von {start:.2f} bis {end:.2f} s, frei von Gespräch.",
        evidence,
    )


def framing(c, rule):
    a, b = c.window
    hits, taken = faces(c.path, a, b)
    evidence = {"bilder": taken, "mit_gesicht": hits}
    if taken and hits >= 0.6 * taken:
        return (
            PASSED,
            f"Gesicht in {hits} von {taken} Bildern des Abschnitts erkannt.",
            evidence,
        )
    return (
        OPEN,
        f"Gesicht nur in {hits} von {taken} Bildern erkannt. Bildausschnitt ansehen.",
        evidence,
    )


def reaction(c, rule):
    a, b = c.window
    heard = [(s, e) for s, e in c.data["sound"]["heard"] if e > a and s < b]
    word = [
        t for t in said(c.data, a, b, pad=0.6) if hearing.alike(t["t"], rule["word"])
    ]
    hits, taken = faces(c.path, a, b)
    evidence = {
        "hörbar": heard,
        "bilder": taken,
        "mit_gesicht": hits,
        "erkannt": [t["s"] for t in word],
    }
    if not heard:
        return FAILED, "In diesem Abschnitt ist nichts zu hören.", evidence
    if need_speech(c.data) or not word or hits < 0.6 * max(1, taken):
        return (
            OPEN,
            f"Ton von {heard[0][0]:.1f} bis {heard[-1][1]:.1f} s vorhanden, Gesicht in {hits} von {taken} Bildern. Reaktion ansehen und anhören.",
            evidence,
        )
    return (
        PASSED,
        f"„{rule['word']}“ bei {word[0]['s']:.1f} s hörbar, Gesicht in {hits} von {taken} Bildern.",
        evidence,
    )


def interjection(c, rule):
    if missing := need_speech(c.data) or need_text(c.data):
        return missing
    a, b = c.window
    spoken = [
        t for t in said(c.data, a, b, pad=0.8) if hearing.alike(t["t"], rule["word"])
    ]
    shown = [
        l
        for l in c.data["text"]["captions"]
        if l["end"] > a - 0.8
        and l["start"] < b + 0.8
        and any(rule["word"] in hearing.canon(v) for v in l["variants"])
    ]
    evidence = {
        "gesprochen": [[t["s"], t["e"]] for t in spoken],
        "zeilen": [[l["start"], l["end"], l["text"]] for l in shown],
    }
    if not spoken and not shown:
        return (
            OPEN,
            f"„{rule['word']}“ weder erkannt noch im Bild. Stelle anhören.",
            evidence,
        )
    if shown and not spoken:
        return (
            FAILED,
            f"„{shown[0]['text']}“ steht im Bild, ist im Ton aber nicht belegt.",
            evidence,
        )
    if not shown:
        return (
            FAILED,
            f"„{rule['word']}“ bei {spoken[0]['s']:.2f} s hörbar, kein Untertitel.",
            evidence,
        )
    line, tok = shown[0], spoken[0]
    problems = []
    if not (line["start"] - 0.5 <= tok["s"] <= line["end"] + 0.3):
        problems.append(
            f"Untertitel {line['start']:.1f}–{line['end']:.1f} s, gesprochen bei {tok['s']:.1f} s"
        )
    apart = rule.get("apart_from")
    if apart and any(apart in hearing.canon(v) for v in line["variants"]):
        problems.append(f"steht in einer Zeile mit „{apart}“")
    if problems:
        return FAILED, f"„{line['text']}“: " + "; ".join(problems) + ".", evidence
    return (
        PASSED,
        f"„{line['text']}“ von {line['start']:.1f} bis {line['end']:.1f} s, gesprochen bei {tok['s']:.1f} s, eigene Zeile.",
        evidence,
    )


def overlays(c, rule):
    if missing := need_text(c.data):
        return missing
    static = c.data["text"]["static"]
    # Read closely at the start and every two seconds afterwards: one missed reading
    # at either end is tolerated, a later start or an earlier end is not.
    length = c.data["video"]["duration"]
    whole = [s for s in static if s["first"] <= 0.5 and s["last"] >= length - 4.5]

    def joined(items):
        # The reader confuses the letter O with a zero, so both count as the same.
        return " ".join(ocr.fold(s["text"]).replace("o", "0") for s in items)

    evidence = {
        "durchgehend": [[s["text"], s["share"], s["first"], s["last"]] for s in static]
    }
    problems = []
    for name, title in [(rule["label"], "Werbekennzeichnung")] + [
        (n, f"Logotext „{n}“") for n in rule.get("logo_text", [])
    ]:
        key = ocr.fold(name).replace("o", "0")
        if key in joined(whole):
            continue
        part = next((s for s in static if key in joined([s])), None)
        problems.append(
            f"{title} nur von {part['first']:.1f} bis {part['last']:.1f} s lesbar"
            if part
            else f"{title} nicht durchgehend lesbar"
        )
    for i, one in enumerate(static):
        for two in static[i + 1 :]:
            a, b, a2, b2 = one["box"]
            x, y, x2, y2 = two["box"]
            if min(a2, x2) - max(a, x) > 4 and min(b2, y2) - max(b, y) > 4:
                problems.append(f"„{one['text']}“ und „{two['text']}“ überdecken sich")
    if problems:
        return FAILED, "; ".join(problems) + ".", evidence
    return (
        PASSED,
        "Kennzeichnung und Logotext in allen geprüften Bildern lesbar: "
        + ", ".join(s["text"] for s in static)
        + ".",
        evidence,
    )


def asset(c, rule):
    """Whether the logo in the picture is the approved file. Reading its text does not prove that."""
    if not c.logo:
        return (
            OPEN,
            "Kein freigegebenes Logo übergeben (--logo). Herkunft von Hand prüfen.",
            {},
        )
    try:
        # The same preparation as for a profile: transparency, trimmed margins, final size.
        prepared = quality.briefing.normalize_logo(Path(c.logo).read_bytes())
    except (OSError, Problem) as exc:
        return BLOCKED, f"Logo-Datei nicht verwendbar: {exc}", {}
    logos = [
        cv2.imdecode(np.frombuffer(prepared, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    ]
    # A file the studio already prepared is compared as it is as well: preparing it a
    # second time can trim a faint edge, even when the size stays the same.
    given = cv2.imread(str(c.logo), cv2.IMREAD_UNCHANGED)
    if (
        given is not None
        and given.ndim == 3
        and given.shape[2] == 4
        and given.shape[0] <= 114
        and given.shape[1] <= 510
        and not np.array_equal(given, logos[0])
    ):
        logos.append(given)
    video, hits, taken = cv2.VideoCapture(str(c.path)), 0, 0
    try:
        total = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
        for i in range(5):
            video.set(cv2.CAP_PROP_POS_FRAMES, int(total * (i + 0.5) / 5))
            ok, frame = video.read()
            if ok and frame.shape[:2] == (1920, 1080):
                taken += 1
                hits += any(
                    quality.logo_present(frame, logo, position)
                    for logo in logos
                    for position in quality.briefing.POSITIONS
                )
    finally:
        video.release()
    if taken and hits == taken:
        return (
            PASSED,
            f"Freigegebenes Logo in {hits} von {taken} Bildern pixelgenau gefunden.",
            {"bilder": taken},
        )
    return (
        FAILED,
        f"Freigegebenes Logo nur in {hits} von {taken} Bildern gefunden.",
        {"bilder": taken},
    )


def file_format(c, rule):
    video, profile = c.data["video"], c.profile
    problems = []
    if not video["width"] or not video["fps"]:
        problems.append("keine Bildspur mit Bildrate")
    else:
        if (video["width"], video["height"]) != (1080, 1920):
            problems.append(f"{video['width']}×{video['height']} statt 1080×1920")
        if abs(video["fps"] - 30) > 0.01:
            problems.append(f"{video['fps']} statt 30 Bilder/s")
    low, high = profile.get("min_seconds", 0), profile.get("max_seconds", 1e9)
    if not low - 0.1 <= video["duration"] <= high + 0.1:
        problems.append(f"{video['duration']:.1f} s statt {low}–{high} s")
    if not video["audio"]:
        problems.append("keine Tonspur")
    if not c.data["decodable"]:
        problems.append("Datei nicht vollständig dekodierbar")
    if problems:
        return FAILED, "; ".join(problems) + ".", video
    return (
        PASSED,
        f"1080×1920, 30 Bilder/s, {video['duration']:.1f} s, Ton vorhanden, vollständig dekodiert.",
        video,
    )


def whole(c, rule):
    if missing := need_speech(c.data) or need_text(c.data):
        return missing
    issues = differences(c.data, c.language)
    evidence = {"abweichungen": issues, "wörter": len(c.data["speech"]["words"])}
    hard = [i for i in issues if i["kind"] != "wording"]
    if hard:
        return (
            FAILED,
            f"{len(hard)} Abweichungen zwischen Ton und Untertiteln: "
            + "; ".join(describe(i) for i in hard[:8])
            + ("; …" if len(hard) > 8 else "")
            + ".",
            evidence,
        )
    if issues:
        return (
            OPEN,
            "Wortlaut weicht an einzelnen Stellen ab, bitte anhören: "
            + "; ".join(describe(i) for i in issues[:8])
            + ".",
            evidence,
        )
    return (
        PASSED,
        f"Alle {evidence['wörter']} erkannten Wörter stehen zeitgleich im Untertitel.",
        evidence,
    )


def hook_claims(c, rule):
    """What the opening claims against what is said: figures, time relation, person, cause."""
    if missing := need_text(c.data) or need_speech(c.data):
        return missing
    card = opening(c)
    if not card:
        return OPEN, "Kein eigener Einstieg gelesen. Bild der ersten zwei Sekunden ansehen.", {}  # fmt: skip
    text = card[1]
    spoken = " ".join(w["w"] for w in c.data["speech"]["words"])
    doubts = polish.hook_check(text, spoken)
    evidence = {"gelesen": text, "zweifel": doubts, "belege": claims.relations(spoken)}
    if doubts:
        reasons = "; ".join(f"„{d['raw']}“: {polish.REASONS[d['reason']]}" for d in doubts)  # fmt: skip
        return FAILED, f"Einstieg „{text}“ ist nicht belegt. {reasons}.", evidence
    return PASSED, f"Einstieg „{text}“ widerspricht keiner gehörten Aussage.", evidence


def _groups(tokens, groups):
    return [
        g for g in groups if not any(hearing.alike(t, x) for t in tokens for x in g)
    ]


def mentions(c, rule):
    """Whether the features of a statement are still said in this passage, and shown if asked."""
    if missing := need_speech(c.data):
        return missing
    a, b = c.window
    near = [t["t"] for t in said(c.data, a, b, pad=rule.get("pad", 0.6))]
    evidence = {"gehört": " ".join(near)}
    lost = _groups(near, rule["all"])
    if rule.get("phrase"):
        want = hearing.canon(rule["phrase"])
        hits = occurrences(said(c.data, a, b, pad=0.6), want)
        evidence["treffer"] = [[round(x, 2), round(y, 2)] for x, y in hits]
        if not hits:
            return OPEN, f"„{rule['phrase']}“ in dieser Passage nicht erkannt. Anhören, ob die Aussage erhalten ist.", evidence  # fmt: skip
        if c.data["text"] is not None:
            lines = [l for l in lines_of(c.data) if l[1] > hits[0][0] - 0.8 and l[0] < hits[-1][1] + 0.8]  # fmt: skip
            shown = " ".join(l[2] for l in lines)
            # Read back from a picture two words often come without their space.
            solid = ocr.fold(shown)
            tokens_ = hearing.canon(shown)
            spelled = [ocr.fold(t) for t in rule["phrase"].split()]
            if not all(t in solid for t in spelled) and not all(w in tokens_ for w in want):  # fmt: skip
                return FAILED, f"„{rule['phrase']}“ ist zu hören, steht aber nicht im Untertitel.", evidence  # fmt: skip
    if lost:
        wanted = ", ".join("/".join(g[:3]) for g in lost)
        return OPEN, f"In dieser Passage nicht erkannt: {wanted}. Anhören, ob der Zusammenhang noch verständlich ist.", evidence  # fmt: skip
    return PASSED, "Zusammenhang in der Passage hörbar: " + ", ".join(
        next(x for x in g if any(hearing.alike(t, x) for t in near)) for g in rule["all"]
    ) + ("" if not rule.get("phrase") else f", „{rule['phrase']}“ hör- und lesbar") + ".", evidence  # fmt: skip


def single_start(c, rule):
    """A phrase that is begun twice in a row is a false start, whatever follows the first one."""
    if missing := need_speech(c.data):
        return missing
    a, b = c.window
    region = said(c.data, a, b, pad=0.6)
    hits = occurrences(region, hearing.canon(rule["head"]))
    evidence = {"gehört": " ".join(t["t"] for t in region), "anläufe": [[round(x, 2), round(y, 2)] for x, y in hits]}  # fmt: skip
    close = [(x, y) for x, y in zip(hits, hits[1:], strict=False) if y[0] - x[1] < rule.get("within", 4)]  # fmt: skip
    if close:
        return FAILED, f"„{rule['head']}“ wird {len(hits)}-mal angesetzt ({', '.join(f'{x:.1f} s' for x, _ in hits)}).", evidence  # fmt: skip
    if not hits:
        return OPEN, f"„{rule['head']}“ nicht erkannt. Anhören, ob der Satz sauber und mit Bezug beginnt.", evidence  # fmt: skip
    after = [t["t"] for t in region if t["s"] >= hits[-1][0]][:10]
    if _groups(after, [rule["then"]]):
        return OPEN, f"Ein Anlauf, aber „{rule['then'][0]}“ danach nicht erkannt. Stelle anhören.", evidence  # fmt: skip
    return PASSED, f"Ein Anlauf bei {hits[0][0]:.1f} s, der Bezug „{rule['then'][0]}“ folgt.", evidence  # fmt: skip


def repaired(c, rule):
    """A corrected word: the broken first attempt is gone, the corrected form and its sentence stay."""
    if missing := need_speech(c.data):
        return missing
    a, b = c.window
    region = said(c.data, a, b, pad=0.6)
    want = hearing.canon(rule["phrase"])

    def same(x, y):
        return x == y or x.rstrip("s") == y.rstrip("s")

    hits = [
        k for k in range(len(region) - len(want) + 1)
        if all(same(region[k + n]["t"], w) for n, w in enumerate(want))
    ]  # fmt: skip
    times = [region[k]["s"] for k in hits]
    evidence = {"gehört": " ".join(t["t"] for t in region), "treffer": times}
    unclear = [
        u for u in c.data["speech"].get("unclear") or [] if u[0] < b and u[1] > a
    ]
    if len(hits) > 1:
        return FAILED, f"„{rule['phrase']}“ wird {len(hits)}-mal angesetzt ({', '.join(f'{t:.1f} s' for t in times)}).", evidence  # fmt: skip
    if unclear:
        return OPEN, f"Bei {unclear[0][0]:.1f} s steckt eine Pause in einem gedehnten Wort. Anhören, ob der Anlauf doppelt ist.", evidence  # fmt: skip
    if not hits:
        return OPEN, f"„{rule['phrase']}“ nicht erkannt. Passage anhören.", evidence
    final = region[hits[0] + len(want) - 1]["t"]
    rest = [t["t"] for t in region[hits[0] + len(want) :]][:12]
    if final != want[-1]:
        return OPEN, f"Gehört wurde „{final}“, erwartet ist „{want[-1]}“. Endung anhören.", evidence  # fmt: skip
    if lost := _groups(rest, rule.get("with", [])):
        return OPEN, f"Danach nicht erkannt: {', '.join(g[0] for g in lost)}. Anhören, ob der Satz vollständig ist.", evidence  # fmt: skip
    return PASSED, f"„{rule['phrase']}“ einmal bei {times[0]:.1f} s, der Satz geht vollständig weiter.", evidence  # fmt: skip


def closing(c, rule):
    """The end of the file: a finished thought, no new question, no word cut off."""
    if missing := need_speech(c.data):
        return missing
    spans = notice_spans(c.data, c.language)
    words = [w for w in c.data["speech"]["words"] if not any(a <= (w["s"] + w["e"]) / 2 <= b for a, b in spans)]  # fmt: skip
    if not words:
        return OPEN, "Am Ende wurde kein Gespräch erkannt. Schluss anhören.", {}
    last = [w["w"] for w in words[-14:]]
    tail = rework.tail_question(words)
    evidence = {"letzte_wörter": " ".join(last), "ton_bricht_ab": c.data["sound"]["cut_out"]}  # fmt: skip
    if tail and tail["sure"]:
        return FAILED, f"Ab {tail['s']:.1f} s beginnt eine neue Frage ohne Antwort: „{tail['text'][:80]}“.", dict(evidence, frage_ab=tail["s"])  # fmt: skip
    if c.data["sound"]["cut_out"]:
        return FAILED, f"Der Ton bricht am Ende mitten in der Sprache ab („… {' '.join(last[-4:])}“).", evidence  # fmt: skip
    if tail:
        return OPEN, f"Der Clip endet ab {tail['s']:.1f} s mit einer Frage: „{tail['text'][:80]}“. Anhören, ob sie rhetorisch ist.", evidence  # fmt: skip
    if not re.search(r"[.!…]$", words[-1]["w"]) and rework.plain(words[-1]["w"]) in media.DANGLING:  # fmt: skip
        return FAILED, f"Der letzte Satz bleibt offen („… {' '.join(last[-4:])}“).", evidence  # fmt: skip
    return PASSED, f"Der Clip endet auf „… {' '.join(last[-6:])}“, ohne neue Frage.", evidence  # fmt: skip


# A highlight may be this far from the sound. Above FAULT seconds ahead it is an error.
AIM, FAULT = 0.25, 0.5


def amount_sync(c, rule):
    """The highlight of an amount against the moment it is said, both measured."""
    if missing := need_speech(c.data) or need_text(c.data):
        return missing
    a, b = c.window
    amount = hearing.canon(rule["amount"])[0]
    spoken = [t for t in said(c.data, a, b, pad=0.6) if t["t"] == amount]
    lines = [l for l in c.data["text"]["captions"] if l["end"] > a - 0.6 and l["start"] < b + 0.6 and any(amount in hearing.canon(v) for v in l["variants"])]  # fmt: skip
    evidence = {"gesprochen": [[t["s"], t["e"]] for t in spoken], "zeilen": [[l["start"], l["end"], l["text"]] for l in lines]}  # fmt: skip
    if not spoken or not lines:
        what = "im Ton" if not spoken else "im Bild"
        return OPEN, f"Der Betrag wurde in dieser Passage {what} nicht erkannt. Stelle ansehen und anhören.", evidence  # fmt: skip
    db, level = np.array(c.data["sound"]["db"]), c.data["sound"]["level"]
    worst = None
    for line in lines:
        token = next((t for v in line["variants"] for t in v.replace("-", " ").split() if hearing.canon(t) == [amount]), None)  # fmt: skip
        token = token or next((w for v in line["variants"] for w in re.findall(r"[$€£]?\d[\d.,]*", v)), "")  # fmt: skip
        seen = ocr.highlight(c.path, line, token) if token else None
        if not seen or seen["active"] is None:
            return OPEN, f"Die Hervorhebung bei {line['start']:.1f} s ist im Bild nicht messbar. Stelle ansehen.", evidence  # fmt: skip
        word = min(spoken, key=lambda t: abs(t["s"] - seen["active"]))
        start = hearing.onset(db, level, word)
        lead = round(start - seen["active"], 2)
        row = {"sichtbar_ab": seen["shown"], "hervorgehoben_ab": seen["active"], "gesprochen_ab": start, "erkannt_ab": word["s"], "vorlauf": lead}  # fmt: skip
        evidence.setdefault("messung", []).append(row)
        if worst is None or abs(lead) > abs(worst["vorlauf"]):
            worst = row
    text = f"Betrag hervorgehoben ab {worst['hervorgehoben_ab']:.2f} s, gesprochen ab {worst['gesprochen_ab']:.2f} s"  # fmt: skip
    if worst["vorlauf"] > FAULT:
        # Stable only if the recogniser does not hear the amount at the earlier moment too.
        return FAILED, f"{text}. Die Zahl steht {worst['vorlauf']:.2f} s zu früh im Bild.", evidence  # fmt: skip
    if abs(worst["vorlauf"]) > AIM:
        return OPEN, f"{text}. Abweichung {worst['vorlauf']:+.2f} s liegt über dem Ziel von {AIM:.2f} s. Stelle prüfen.", evidence  # fmt: skip
    return PASSED, f"{text}. Abweichung {worst['vorlauf']:+.2f} s.", evidence


KINDS = {
    "hook_claims": (
        hook_claims,
        "Texterkennung im Bild, Abgleich von Zahl, Zeitbezug, Person und Ursache mit dem Ton",
    ),
    "mentions": (mentions, "Spracherkennung je Passage, Texterkennung im Bild"),
    "single_start": (single_start, "Spracherkennung je Passage"),
    "repaired": (
        repaired,
        "Spracherkennung je Passage, beide Seiten einer inneren Pause einzeln",
    ),
    "closing": (closing, "Spracherkennung je Passage, Pegel am Dateiende"),
    "amount_sync": (
        amount_sync,
        "Farbe der Hervorhebung je Einzelbild, Spracherkennung und Pegelanstieg",
    ),
    "clean_start": (clean_start, "Pegel der Tonspur, Spracherkennung"),
    "hook": (hook, "Texterkennung im Bild, Abgleich mit dem Ton"),
    "text": (text, "Texterkennung im Bild"),
    "said_once": (said_once, "Spracherkennung je Passage, Texterkennung im Bild"),
    "notice": (notice, "Spracherkennung je Passage, Pegel der Tonspur"),
    "faces": (framing, "Gesichtserkennung in Einzelbildern"),
    "reaction": (reaction, "Pegel der Tonspur, Spracherkennung, Gesichtserkennung"),
    "interjection": (interjection, "Spracherkennung je Passage, Texterkennung im Bild"),
    "overlays": (overlays, "Texterkennung im Bild"),
    "asset": (asset, "Pixelvergleich mit freigegebenem Logo"),
    "format": (file_format, "ffprobe, vollständiges Dekodieren"),
    "whole": (whole, "Spracherkennung je Passage, Texterkennung im Bild"),
}
# These look at the first pictures and seconds of any export. Everything else is
# found again by what is said there, even if its old passage began at zero.
OPENING = {"clean_start", "hook", "hook_claims"}
# These look at the last seconds of any export, whatever is said there.
ENDING = {"closing"}
# Checked for every export, whatever the catalogue lists.
ALWAYS = [
    ("datei", "format", "Format und Länge nach Profil, Datei vollständig."),
    (
        "untertitel",
        "whole",
        "Alles Gesprochene steht zeitgleich im Untertitel, nichts doppelt.",
    ),
]


class Case:
    def __init__(self, path, data, profile, logo):
        self.path, self.data, self.profile, self.logo = path, data, profile, logo
        self.language = profile.get("language", "en")
        self.window = (0.0, data["video"]["duration"])


def judge(case, check, rules, old=None, mapped=False):
    """One row of the report. Several rules of a check all have to hold."""
    window = (
        [v / 1000 for v in check["reference_window_ms"]]
        if check.get("reference_window_ms")
        else None
    )
    new, length = window, case.data["video"]["duration"]
    if mapped and window:
        # Times of the catalogue belong to the old export. From its start they hold for
        # any export, every other passage is found again by what is said there.
        kinds = {rule["kind"] for rule in rules or []}
        if old and window[1] - window[0] >= 0.8 * old["video"]["duration"]:
            # A passage over the whole old export is the whole new one, however long.
            new = (0.0, length)
        elif window[0] == 0 and kinds <= OPENING:
            new = (0.0, min(window[1], length))
        elif kinds <= ENDING:
            new = (max(0.0, length - (window[1] - window[0])), length)
        else:
            new = locate(old, case.data, window) if old else None
    row = {
        "id": check["id"],
        "old_ms": check.get("reference_window_ms"),
        "new_ms": [round(v * 1000) for v in new] if new and mapped else None,
        "expected": check.get("expected", ""),
        "label": check.get("reference_label"),
        "method": "",
        "observation": "",
        "evidence": {},
        "result": OPEN,
    }
    if not rules:
        row["observation"] = (
            "Für diese Prüfung gibt es kein messbares Kriterium. Von Hand prüfen."
        )
        return row
    if mapped and window and new is None:
        row["observation"] = (
            "Die Passage wurde im neuen Export nicht wiedergefunden. Von Hand prüfen."
            if old
            else "Ohne --reference lässt sich die Passage des alten Exports im neuen nicht zuordnen."
        )
        return row
    case.window = tuple(new) if new else (0.0, case.data["video"]["duration"])
    results, notes, methods = [], [], []
    for rule in rules:
        function, method = KINDS[rule["kind"]]
        result, note, evidence = function(case, rule)
        results.append(result)
        notes.append(note)
        methods.append(method)
        row["evidence"][rule["kind"]] = evidence
    order = [BLOCKED, FAILED, OPEN, PASSED]
    row.update(
        result=min(results, key=order.index),
        observation=" ".join(notes),
        method="; ".join(dict.fromkeys(methods)),
    )
    return row


def agreement(row):
    """Did the check see what a person noted for the old export?"""
    label, result = row["label"], row["result"]
    if label is None:
        return ""
    if result in (OPEN, BLOCKED):
        return "nicht entschieden"
    if label == "fail":
        return (
            "Fehler wie erwartet erkannt"
            if result == FAILED
            else "Fehler nicht erkannt"
        )
    return "wie erwartet bestanden" if result == PASSED else "unerwarteter Fehler"


def run(args):
    manifest_path, report = Path(args.manifest), Path(args.report).resolve()
    if ROOT in report.parents:
        raise Stop(
            "Der Bericht enthält Messwerte und erkannten Text und muss außerhalb des Repositorys liegen."
        )
    for given in (args.manifest, args.criteria, args.reference, args.candidate, args.logo):  # fmt: skip
        if given and (
            Path(given).resolve() == report
            or (report.exists() and Path(given).exists() and report.samefile(given))
        ):
            raise Stop(
                f"Der Bericht würde eine Eingabedatei überschreiben: {Path(given).name}. Anderen Pfad für --report wählen."
            )
    try:
        manifest = json.loads(manifest_path.read_text("utf-8"))
        criteria = json.loads(Path(args.criteria).read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise Stop(f"Abnahmekatalog oder Kriterien nicht lesbar: {exc}") from None
    reference = Path(args.reference) if args.reference else None
    candidate = Path(args.candidate) if args.candidate else None
    for path, name in ((reference, "Referenz"), (candidate, "Neuer Export")):
        if path is not None and not path.is_file():
            raise Stop(
                f"{name} fehlt: Datei nicht gefunden. Pfad prüfen und den Lauf wiederholen."
            )
    if reference is None and candidate is None:
        raise Stop("Mit --reference oder --candidate eine MP4 angeben.")
    report.parent.mkdir(parents=True, exist_ok=True)
    profile = manifest.get("profile", {})
    language = profile.get("language", "en")
    if args.recognizer:
        hear = external(args.recognizer)
    else:
        hear = lambda path, a, b, job: media.hear(
            path, a, b, dict(job, whisper=args.model)
        )  # noqa: E731
    old = new = None
    tag = args.recognizer or args.model or ""
    if reference is not None:
        known = manifest.get("reference", {})
        if known.get("size_bytes") and known["size_bytes"] != reference.stat().st_size:
            raise Stop(
                "Die Referenz ist nicht die Datei aus dem Abnahmekatalog (Größe weicht ab)."
            )
        if known.get("sha256") and known["sha256"] != digest(reference):
            raise Stop(
                "Die Referenz ist nicht die Datei aus dem Abnahmekatalog (SHA-256 weicht ab)."
            )
        old = analyse(reference, language, hear, report.parent, args.step, tag)
    if candidate is not None:
        new = analyse(candidate, language, hear, report.parent, args.step, tag)
    path, data = (candidate, new) if candidate is not None else (reference, old)
    case = Case(path, data, profile, Path(args.logo) if args.logo else None)
    known = criteria.get("checks", {})
    rows = []
    for check in manifest.get("checks", []):
        row = judge(case, check, known.get(check["id"], []), old, candidate is not None)
        if candidate is not None:
            row["label"] = None
        row["agreement"] = agreement(row)
        rows.append(row)
    rows.append(
        dict(
            judge(
                case,
                {"id": "logo-herkunft", "expected": "Logo ist das freigegebene Asset."},
                [{"kind": "asset"}],
            ),
            agreement="",
        )
    )
    for uid, kind, expected in ALWAYS:
        rows.append(
            dict(
                judge(case, {"id": uid, "expected": expected}, [{"kind": kind}]),
                agreement="",
            )
        )
    counts = {
        k: sum(r["result"] == k for r in rows) for k in (PASSED, FAILED, OPEN, BLOCKED)
    }
    labelled = [r for r in rows if r["label"]]
    missed = [
        r["id"]
        for r in labelled
        if r["agreement"] in ("Fehler nicht erkannt", "unerwarteter Fehler")
    ]
    undecided = [r["id"] for r in labelled if r["agreement"] == "nicht entschieden"]
    unproven = [
        r["id"] for r in labelled if r["id"] in undecided and r["label"] == "fail"
    ]
    if candidate is None:
        test = (
            "blockiert" if counts[BLOCKED]
            else "Prüfung weicht von den Anmerkungen ab: " + ", ".join(missed) if missed
            else "Angemerkter Fehler nicht nachgewiesen: " + ", ".join(unproven) if unproven
            else "Fehler wie erwartet erkannt" + (f" · nicht entschieden: {', '.join(undecided)}" if undecided else "")
        )  # fmt: skip
    else:
        test = "Neuer Export geprüft"
    verdict = (
        "nicht beurteilbar (blockiert)" if counts[BLOCKED]
        else "nicht freigabefähig" if counts[FAILED]
        else "maschinell ohne Befund, offene Punkte von Hand prüfen" if counts[OPEN]
        else "maschinell ohne Befund"
    )  # fmt: skip
    body = {
        "tool": "studio.acceptance",
        "schema": 1,
        "mode": "neuer Export" if candidate is not None else "Referenz",
        "catalogue": manifest.get("id"),
        "file": {
            "name": path.name,
            "sha256": data["sha256"],
            "size": data["size"],
            **data["video"],
            "decodable": data["decodable"],
        },
        "methods": {
            "speech": data["speech"]["model"] or data["speech"]["problem"],
            "text": "RapidOCR lokal" if data["text"] is not None else "nicht verfügbar",
            "labels": "Anmerkungen des Katalogs erst nach der Messung verglichen.",
        },
        "checks": rows,
        "summary": {
            "counts": counts,
            "test_result": test,
            "media_verdict": verdict,
            "human": "Die abschließende Hör- und Sichtprüfung durch einen Menschen ersetzt dieser Lauf nicht.",
        },
    }
    if counts[BLOCKED]:
        body["summary"]["retry"] = retry(args, data)
    report.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
    show(body)
    if counts[BLOCKED]:
        return 2
    if candidate is None:
        return 1 if missed or unproven else 0
    return 1 if counts[FAILED] else 3 if counts[OPEN] else 0


def retry(args, data):
    """The command to repeat the run, with what has to be there first."""
    parts = ["python -m studio.acceptance"]
    for name in ("reference", "candidate", "manifest", "report"):
        if getattr(args, name):
            parts.append(f'--{name} "{getattr(args, name)}"')
    need = []
    if data["speech"]["problem"] or not data["speech"]["words"]:
        need.append(
            "lokales Whisper-Modell bereitstellen (--model ORDNER) oder --recognizer mit einem lokalen Programm angeben"
        )
    if data["text"] is None:
        need.append("rapidocr aus studio/requirements.txt installieren")
    return " ".join(parts) + ("  · vorher: " + "; ".join(need) if need else "")


def show(body):
    print(
        f"Abnahme · {body['mode']} · {body['file']['name']} · {body['file']['sha256'][:12]}"
    )
    for row in body["checks"]:
        extra = f" [{row['agreement']}]" if row["agreement"] else ""
        print(
            f"  {row['id']:<14} {row['result']:<15}{extra}\n      {row['observation']}"
        )
    summary = body["summary"]
    print("Prüfergebnis: " + summary["test_result"])
    print("Urteil zur Datei: " + summary["media_verdict"])
    print(summary["human"])
    if summary.get("retry"):
        print("Erneut ausführen: " + summary["retry"])


def package(args):
    """Every catalogue of a package on its own, then one table. One failure stops no other run.

    The folder holds „Kataloge/*.json“ and „Referenzen/“. `--new A=FILE` compares the new
    export of catalogue A with its old one.
    """
    folder, reports = Path(args.package), Path(args.reports or Path(args.package) / "Berichte")  # fmt: skip
    if ROOT in reports.resolve().parents or reports.resolve() == ROOT:
        raise Stop("Die Berichte enthalten erkannten Text und müssen außerhalb des Repositorys liegen.")  # fmt: skip
    catalogues = sorted((folder / "Kataloge").glob("*.json"))
    if not catalogues:
        raise Stop("Im Ordner „Kataloge“ liegt kein Abnahmekatalog.")
    fresh = {}
    for item in args.new or []:
        name, _, path = item.partition("=")
        if not path or name not in {c.stem for c in catalogues}:
            raise Stop("Neue Exporte als NAME=DATEI angeben, NAME ist der Katalog ohne Endung.")  # fmt: skip
        fresh[name] = path
    codes, lines = {}, ["| Katalog | Prüfung | Anmerkung | Befund | Messbeleg |", "|---|---|---|---|---|"]  # fmt: skip
    for path in catalogues:
        try:
            known = json.loads(path.read_text("utf-8")).get("reference", {}).get("filename", "")  # fmt: skip
        except (OSError, ValueError, AttributeError):
            known = ""
        media_file = folder / "Referenzen" / known
        report = reports / f"{path.stem}-{'vergleich' if path.stem in fresh else 'alt'}.json"  # fmt: skip
        one = argparse.Namespace(**vars(args) | {
            "reference": str(media_file), "candidate": fresh.get(path.stem), "manifest": str(path), "report": str(report),
        })  # fmt: skip
        print(f"\n=== Katalog {path.stem} ===")
        try:
            # A catalogue may only name a file of its own package.
            if not known or Path(known).name != known:
                raise Stop("Der Katalog nennt keine gültige Referenzdatei.")
            codes[path.stem] = run(one)
        except Stop as exc:
            print(f"Abnahme nicht möglich: {exc}", file=sys.stderr)
            codes[path.stem] = 2
            lines.append(f"| {path.stem} | – | – | blockiert | {exc} |")
            continue
        for row in json.loads(report.read_text("utf-8"))["checks"]:
            note = {"fail": "Fehler", "pass": "in Ordnung"}.get(row["label"], "–")
            text = row["observation"].replace("|", "/")
            lines.append(f"| {path.stem} | {row['id']} | {note} | {row['result']} | {text} |")  # fmt: skip
    overview = reports / "uebersicht.md"
    overview.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\nRückgabewerte: " + ", ".join(f"{k} = {v}" for k, v in codes.items()))
    print(f"Übersicht: {overview}")
    return next((c for c in (2, 1, 3) if c in codes.values()), 0)


def main(argv=None):
    options = argparse.ArgumentParser(
        prog="studio.acceptance",
        description="Abnahme eines fertigen Exports gegen einen Abnahmekatalog. Alles läuft lokal.",
    )
    options.add_argument("--reference", help="bekannter, fehlerhafter Export (MP4)")
    options.add_argument("--candidate", help="neuer Export (MP4)")
    options.add_argument("--manifest", help="Abnahmekatalog (JSON)")
    options.add_argument("--report", help="Bericht (JSON), außerhalb des Repositorys")
    options.add_argument(
        "--package", help="Ordner mit „Kataloge“ und „Referenzen“: alle Läufe nacheinander"
    )  # fmt: skip
    options.add_argument("--reports", help="Ordner für die Berichte eines Pakets")
    options.add_argument(
        "--new", action="append", metavar="NAME=DATEI", help="neuer Export zu einem Katalog des Pakets"
    )  # fmt: skip
    options.add_argument(
        "--criteria",
        default=str(CRITERIA),
        help="maschinenlesbare Sollzustände zu den Prüfungen",
    )
    options.add_argument(
        "--logo", help="freigegebenes Logo (PNG) für den Herkunftsvergleich"
    )
    options.add_argument(
        "--model", help="Größe oder Ordner des lokalen Whisper-Modells"
    )
    options.add_argument(
        "--recognizer",
        help='lokales Erkennungsprogramm, z. B. "prog {media} {out} {start} {end}"',
    )
    options.add_argument(
        "--step",
        type=float,
        default=0.1,
        help="Abstand der gelesenen Bilder in Sekunden",
    )
    args = options.parse_args(argv)
    if not args.package and not (args.manifest and args.report):
        options.error("--manifest und --report angeben, oder --package für ein ganzes Paket")  # fmt: skip
    try:
        return package(args) if args.package else run(args)
    except Stop as exc:
        print(f"Abnahme nicht möglich: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
