"""Cut, sound and captions proven on decoded pictures and sound of a generated clip.

Every „word“ of the generated talk is a tone of its own pitch and a picture mark of
its own colour, so the finished file tells which parts of the recording it holds,
whatever any text says. The stand-in recogniser reads pitches, so it hears exactly
what is audible, including a repeated start a caption may hide. The speech detector
is replaced by a level meter, the voice of the notice by a generated sound. FFmpeg,
the cut list, the mix and all checks are real. Nothing here needs a private file.
"""

import hashlib
import json
import shutil
import sqlite3
import subprocess
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from clipagent.media import captions, transcribe

from . import (
    acceptance,
    briefing,
    disclosure,
    editorial,
    hearing,
    history,
    media,
    ocr,
    polish,
    quality,
    rework,
    store,
)
from .app import Action, Studio, new_job
from .test_briefing import PODCAST, edit, image

FPS = 30
BASE, PITCH = 400, 50  # pitch of word i in Hz: BASE + PITCH * i
NOTICE_HZ = 250
LEVELS = (40, 90, 140, 190, 240)
BRIEF = """# ClipFarm x Higgsfield 20VC
Tag @HiggsfieldAI and @20VC in the description.
Clips must be 30-60 seconds with English subtitles and a hook in the first 2 seconds.
Use the original file only. Keep the watermark readable at the top.
Submit on Whop. Post on YouTube.
| Cost of models | 00:02-00:40 | Alex and Harry |
"""
# Sentences of the talk. „|“ is a short break inside a sentence, a number a pause in
# seconds. „~“ marks the rest of a word that began before the clip: its sound starts
# earlier in the recording, and only heard from there it is a word. „^“ marks a word the
# first, whole recognition lost: the second start of both repeated phrases and the
# short reaction.
TALK = (
    "~rest 0.15 And we spend over ten thousand | ^over ^ten ^thousand dollars a month per person "
    "on various models and we split that across all of our teams. 0.3 So how much do you spend on "
    "models per month? 0.5 Internal usage of models a month is over four million. 1.6 ^Wow! 0.4 How "
    "many people do you have? 0.5 We have close to four hundred people. 0.9 And I want to make "
    "sure the math adds up. 0.6 Yes it's definitely over 0.8 ^it's ^definitely ^over ten thousand "
    "per person."
)


def script(talk=TALK, start=2.0, word=0.36):
    """[(text, start, end, index)] of the sounds of a talk, in seconds of the recording."""
    t, out = start, []
    for token in talk.split():
        if token == "|":
            t += 0.3
        elif token.replace(".", "", 1).isdigit() and "." in token:
            t += float(token)
        else:
            out.append((token, round(t, 3), round(t + word, 3), len(out) + 1))
            t += word
    return out


# How long before the clip a cut word began.
BEFORE = 0.3


def colour(index):
    return [LEVELS[index // 25 % 5], LEVELS[index // 5 % 5], LEVELS[index % 5]]


def record(folder, sounds, seconds, name="source.mp4"):
    """A recording of the talk: one tone and one colour mark per sound, silence between."""
    rate = 48000
    audio = np.zeros(int(seconds * rate), np.float32)
    marks = np.zeros(int(seconds * FPS), int)
    for text, a, b, index in sounds:
        a -= BEFORE if text.startswith("~") else 0.0
        n = int((b - a) * rate)
        tone = 0.3 * np.sin(2 * np.pi * (BASE + PITCH * index) * np.arange(n) / rate)
        fade = min(n // 2, int(0.012 * rate))
        tone[:fade] *= np.linspace(0, 1, fade)
        tone[-fade:] *= np.linspace(1, 0, fade)
        audio[int(a * rate) : int(a * rate) + n] += tone.astype(np.float32)
        marks[round(a * FPS) : round(b * FPS)] = index
    wav = folder / "talk.f32"
    wav.write_bytes(audio.tobytes())
    width, height = 640, 360
    ground = np.fromfunction(lambda y, x, c: (x + 2 * y + 40 * c) % 256, (height, width, 3)).astype(np.uint8)  # fmt: skip
    process = subprocess.Popen(
        [media.ff._bin("ffmpeg"), "-nostdin", "-v", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{width}x{height}", "-r", str(FPS), "-i", "-",
         "-f", "f32le", "-ar", str(rate), "-ac", "1", "-i", str(wav),
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
         "-shortest", str(folder / name)],
        stdin=subprocess.PIPE,
    )  # fmt: skip
    for i, index in enumerate(marks):
        frame = np.roll(ground, 3 * i, axis=1).copy()
        frame[60:300, 200:440] = colour(index)
        process.stdin.write(frame.tobytes())
    process.stdin.close()
    assert process.wait() == 0
    wav.unlink()


def pitches(path, start=0.0, end=None):
    """The sounds of a file by their pitch: [(index, start, end)]. Index 0 is the notice."""
    sound = hearing.samples(path)
    hop, size = hearing.RATE // 100, hearing.RATE // 20
    window, runs = np.hanning(size), []
    last = (
        len(sound) - size
        if end is None
        else min(len(sound) - size, int(end * hearing.RATE))
    )
    for at in range(int(start * hearing.RATE), max(0, last), hop):
        part = sound[at : at + size]
        found = None
        if float(np.sqrt((part**2).mean())) > 0.02:
            spectrum = np.abs(np.fft.rfft(part * window))
            hz = float(np.argmax(spectrum)) * hearing.RATE / size
            index = 0 if abs(hz - NOTICE_HZ) <= 20 else round((hz - BASE) / PITCH)
            if index == 0 or (index > 0 and abs(hz - BASE - PITCH * index) <= 12):
                found = index
        t = (at + size / 2) / hearing.RATE
        if (
            found is not None
            and runs
            and runs[-1][0] == found
            and t - runs[-1][2] < 0.05
        ):
            runs[-1][2] = t
        elif found is not None:
            runs.append([found, t, t])
    return [
        (i, round(a - 0.015, 3), round(b + 0.015, 3))
        for i, a, b in runs
        if b - a >= 0.08
    ]


def marks(path):
    """The colour mark of every picture of a file: sound index or None."""
    video, out = cv2.VideoCapture(str(path)), []
    try:
        while True:
            ok, frame = video.read()
            if not ok:
                break
            h, w = frame.shape[:2]
            b, g, r = (
                frame[h // 2 - 30 : h // 2 + 30, w // 2 - 30 : w // 2 + 30]
                .reshape(-1, 3)
                .mean(0)
            )
            digits = [
                min(range(5), key=lambda k: abs(LEVELS[k] - v)) for v in (b, g, r)
            ]
            exact = all(
                abs(LEVELS[d] - v) < 20 for d, v in zip(digits, (b, g, r), strict=True)
            )
            out.append(digits[0] * 25 + digits[1] * 5 + digits[2] if exact else None)
    finally:
        video.release()
    return out


class Ear:
    """Stand-in recogniser: every pitch is one word of the talk it was generated from."""

    def __init__(self, sounds, unknown=()):
        self.names = {i: text for text, _a, _b, i in sounds if i not in unknown}
        self.names[0] = "Paid promotion"
        self.rest = {i: b - a for text, a, b, i in sounds if text.startswith("~")}

    def words(self, path, start=0.0, end=None):
        out = []
        for index, a, b in pitches(path, start, end):
            text = self.names.get(index, "")
            # The rest of a word alone is no word. With its beginning it is one.
            whole = index not in self.rest or b - a > self.rest[index] + 0.1
            parts = text.lstrip("~^").split() if whole else []
            for k, part in enumerate(parts):
                step = (b - a) / len(parts)
                out.append({"w": part, "s": round(a + k * step, 3), "e": round(a + (k + 1) * step, 3), "p": 0.9})  # fmt: skip
        return out

    def hear(self, path, start, end, _job):
        return [w for w in self.words(path, start, end)], "Tonhöhen"

    def hear_all(self, path, _job):
        return self.words(path), "Tonhöhen"


def level_meter(path):
    """Audible passages by level, as the speech detector would give them for real speech."""
    db = hearing.envelope(hearing.samples(path))
    spans, start = [], None
    for i, value in enumerate([*db, -100.0]):
        if value > -40 and start is None:
            start = i
        elif value <= -40 and start is not None:
            if spans and start * hearing.STEP - spans[-1][1] < 0.25:
                spans[-1][1] = i * hearing.STEP
            else:
                spans.append([start * hearing.STEP, i * hearing.STEP])
            start = None
    return [(round(a, 2), round(b, 2)) for a, b in spans]


def first_pass(sounds):
    """Controlled word times of the first recognition, which lost every „^“ word."""
    return [
        {"w": text, "s": a, "e": b, "p": 0.9}
        for text, a, b, _i in sounds
        if text[0] not in "~^"
    ]


def setup(tmp_path, monkeypatch, talk=TALK, unknown=(), deaf=False, **extra):
    """A campaign clip of the generated talk, rendered by the real studio run."""
    studio = Studio(tmp_path)
    profile = briefing.proposal(PODCAST, BRIEF.encode(), "", use_ai=False)
    spec = edit(profile)
    spec["ranges"][0]["selected"] = True
    profile = briefing.confirm(tmp_path, PODCAST, profile, json.dumps(spec), image())
    studio.save(
        studio.data,
        campaigns=[PODCAST],
        profiles={PODCAST["id"]: profile},
        channel={"id": "channel", "name": "Kanal"},
    )
    job = new_job(PODCAST)
    job.update(
        language="en", low=30, high=60, tags="@HiggsfieldAI @20VC", rights=True,
        auto_voice=True, auto_hook=True, use_ai=False, speaker_zoom=False, count=1, **extra,
    )  # fmt: skip
    briefing.attach(job, profile, profile["id"], json.dumps(profile["ranges"]), True)
    sounds = script(talk)
    record(studio.allocate(job), sounds, 42)
    ear = Ear(sounds, unknown)
    words = first_pass(sounds)
    monkeypatch.setattr(media, "recognize", Mock(return_value={"words": words, "model": "small", "mode": "Sprache"}))  # fmt: skip
    patch(monkeypatch, ear)
    if deaf:
        # As before the second recognition existed: suspicious passages stay unheard.
        monkeypatch.setattr(
            media,
            "hear",
            Mock(side_effect=transcribe.TranscriptionUnavailable("kein Modell")),
        )
    studio.render(job)
    monkeypatch.setattr(media, "hear", ear.hear)
    return studio, job, sounds


def patch(monkeypatch, ear):
    monkeypatch.setattr(rework, "listen", level_meter)
    monkeypatch.setattr(media, "hear", ear.hear)
    monkeypatch.setattr(media, "hear_all", ear.hear_all)
    monkeypatch.setattr(
        disclosure,
        "synthesize",
        lambda path, _: media.ff.ffmpeg(
            "-f", "lavfi", "-i", f"sine=frequency={NOTICE_HZ}:duration=1", "-af", "volume=3", str(path)
        ),
    )  # fmt: skip


def act(studio, job, name, **data):
    studio.action(
        Action(action=name, job=job["id"], fingerprint=job["fingerprint"], data=data)
    )


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setenv("RENDER_PRESET", "ultrafast")


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    """One real render of the talk, shared by the tests below as a copy."""
    with pytest.MonkeyPatch.context() as patching:
        patching.setenv("RENDER_PRESET", "ultrafast")
        root = tmp_path_factory.mktemp("talk")
        _studio, _job, sounds = setup(root, patching)
        return root, sounds


@pytest.fixture
def talk(rendered, tmp_path, monkeypatch):
    root, sounds = rendered
    target = tmp_path / "copy"
    shutil.copytree(root, target)
    with sqlite3.connect(target / store.NAME) as db:
        db.execute(
            "update jobs set body=replace(body, ?, ?)",
            (store.dump(str(root)), store.dump(str(target))),
        )
    db.close()
    studio = Studio(target)
    patch(monkeypatch, Ear(sounds))
    # The first recognition must never run again for a correction.
    monkeypatch.setattr(
        media, "recognize", Mock(side_effect=AssertionError("erneute Erkennung"))
    )
    return studio, studio.data["jobs"][0], sounds


def index_of(sounds, text, nth=0):
    return [i for t, _a, _b, i in sounds if t.lstrip("^") == text][nth]


def removed(sounds):
    """The sounds a viewer must not get: the rest of a word and both first attempts."""
    first = index_of(sounds, "it's")
    return {
        1,
        *(index_of(sounds, w) for w in ("over", "ten", "thousand")),
        first,
        first + 1,
        first + 2,
    }


def final(studio, job):
    """The file a viewer gets: with the opening when there is one."""
    return studio.folder(job) / (job.get("export") or job["base"])


def edges(path, index):
    """Start and end of one sound in a file, by picture and by sound, in seconds."""
    seen = [i for i, m in enumerate(marks(path)) if m == index]
    rate = 48000
    raw = subprocess.run(
        [media.ff._bin("ffmpeg"), "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1",
         "-ar", str(rate), "-f", "f32le", "-"],
        check=True, capture_output=True,
    ).stdout  # fmt: skip
    sound = np.frombuffer(raw, np.float32)
    run = next(r for r in pitches(path) if r[0] == index)
    limit = 0.25 * np.abs(sound[int(run[1] * rate) : int(run[2] * rate)]).max()

    def edge(t, last):
        # Only meaningful next to silence: the first or last loud sample around t.
        a = int((t - 0.1) * rate)
        loud = np.flatnonzero(np.abs(sound[a : a + int(0.2 * rate)]) > limit)
        return (a + loud[-1 if last else 0]) / rate

    return (seen[0] / FPS, (seen[-1] + 1) / FPS), (
        edge(run[1], False),
        edge(run[2], True),
    )


def test_first_render_keeps_every_audible_word_and_asks(talk):
    """Nothing is removed on a guess: both attempts stay audible and readable until decided."""
    studio, job, sounds = talk
    assert job["phase"] == "preview" and not job["audit"]["errors"], job["audit"]
    cuts = {c["kind"]: c for c in job["suggestions"]}
    # The rest of a word before the first sentence has no caption and goes on its own.
    assert cuts["start"]["applied"] and cuts["start"]["end"] < 0.51
    repeats = [c for c in job["suggestions"] if c["kind"] == "repeat"]
    assert [c["text"] for c in repeats] == ["over ten thousand", "it's definitely over"]
    # Amounts are never shortened without a person. Both are offered for comparison.
    assert not any(c["applied"] or c["clear"] for c in repeats)
    assert (
        sum(
            f["kind"] == "repeat" and bool(f.get("suggestion")) for f in job["findings"]
        )
        == 2
    )
    # The second, bounded recognition found what the first one lost, each word marked.
    assert [w["w"] for w in job["recovered"]] == ["over", "ten", "thousand", "Wow!", "it's", "definitely", "over"]  # fmt: skip
    assert job["listening"]["added"] == 7
    # A rejected or undecided cut leaves speech that is captioned completely.
    assert (
        job["text"].count("over ten thousand") == 3
        and job["text"].count("definitely") == 2
    )
    assert job["audit"]["speech"]["issues"] == []
    heard = [i for i, _a, _b in pitches(final(studio, job))]
    assert heard == [0, *range(2, len(sounds) + 1)], (
        "all of the talk but the rest of a word"
    )


def test_confirmed_cuts_in_decoded_picture_and_sound(talk):
    studio, job, sounds = talk
    choice = [c["id"] for c in job["suggestions"] if c["kind"] in ("start", "repeat")]
    act(studio, job, "cuts", cuts=choice)
    assert job["phase"] == "preview" and not job["audit"]["errors"], job["audit"]
    path, plan = final(studio, job), job["plan"]
    gone = removed(sounds)
    assert len(plan["frames"]) == 3 and plan["lead"] == round(job["lead"] * FPS)

    # Sound: every kept word exactly once and in order, neither first attempt left.
    heard = pitches(path)
    assert [i for i, _a, _b in heard] == [
        0,
        *[i for i in range(1, len(sounds) + 1) if i not in gone],
    ]
    # Picture: the marks of the removed passages are in no frame, the count fits the cut list.
    seen = marks(path)
    assert None not in seen and not gone & set(seen)
    assert len(seen) == plan["lead"] + sum(b - a for a, b in plan["frames"])
    # The still opening holds the first kept picture, the talk starts after it.
    assert set(seen[: plan["lead"]]) == {0} and seen.index(2) > plan["lead"]

    # Picture and sound stay together behind one, two and three cuts plus the opening.
    # Each sound is measured at its edge to silence: start, both, end.
    for text, sides in (("And", [0]), ("Wow!", [0, 1]), ("person.", [1])):
        _word, a, b, index = next(
            s for s in sounds if s[0].lstrip("^") == text and s[3] not in gone
        )
        picture, sound = edges(path, index)
        want = rework.place(a - 2.0, plan), rework.place(b - 2.0, plan)
        for side in sides:
            assert picture[side] == pytest.approx(want[side], abs=1 / FPS), (
                text,
                picture,
                want,
            )
            assert sound[side] == pytest.approx(want[side], abs=1 / FPS), (
                text,
                sound,
                want,
            )
            assert abs(picture[side] - sound[side]) <= 1 / FPS, (text, picture, sound)

    # No click at any joint, and the fades did not eat a word.
    joints = np.cumsum([plan["lead"], *[b - a for a, b in plan["frames"]]])[:-1] / FPS
    assert hearing.clicks(path, list(joints)) == []
    assert all(b - a >= 0.3 for i, a, b in heard if i)

    # Captions follow the same cut list: one attempt each, the reaction on its own line.
    assert (
        job["text"].count("over ten thousand") == 2
        and job["text"].count("definitely") == 1
    )
    assert job["text"].endswith("it's definitely over ten thousand per person.")
    assert job["audit"]["speech"]["issues"] == []
    lines = captions_of(studio, job)
    wow = [(a, b, t) for a, b, t in lines if "WOW" in t]
    assert [t for _a, _b, t in wow] == ["WOW!"] and wow[0][1] - wow[0][0] >= 0.45
    said = rework.place(next(s for s in sounds if s[0] == "^Wow!")[1] - 2.0, plan)
    assert wow[0][0] == pytest.approx(said, abs=0.05)
    # An amount lights up only while it is spoken.
    for a, b, text in lines:
        for word in job["timeline"]:
            if (
                word["w"].upper() in text
                and "THOUSAND" in word["w"].upper()
                and a <= word["s"] < b
            ):
                assert b <= word["e"] + 0.6

    # The notice: once, alone in the still opening, over before the tenth second.
    notice = [(a, b) for i, a, b in heard if i == 0]
    assert (
        len(notice) == 1
        and job["audit"]["notice"] == "clear"
        and not job["voice_covers"]
    )
    first = min(a for i, a, b in heard if i)
    assert notice[0][1] + hearing.SAFETY <= first and notice[0][1] < 10

    # A second render of the same decisions applies neither a cut nor the notice twice.
    before = (job["plan"]["id"], len(seen), job["lead"])
    words = [{k: w[k] for k in "wse"} for w in rework.load(studio.folder(job))["words"]]
    act(studio, job, "captions", words=words)
    again = final(studio, job)
    assert (job["plan"]["id"], len(marks(again)), job["lead"]) == before
    assert [i for i, _a, _b in pitches(again)] == [i for i, _a, _b in heard]


def proposed(studio, monkeypatch, *phrases):
    """A model that names the first of two identical phrases by the ids it was given."""
    asked = []

    def consult(job, task, system, payload, schema, **_):
        asked.append(payload)
        rows, operations = payload["words"], []
        names = [hearing.key(w[3]) for w in rows]
        for phrase in phrases:
            want = [hearing.key(w) for w in phrase.split()]
            n = len(want)
            i = next((i for i in range(len(names)) if names[i : i + n] == want == names[i + n : i + 2 * n]), None)  # fmt: skip
            if i is None:
                # Already cut: the model only sees the words that are still audible.
                continue
            operations.append(
                {"kind": "remove_restart", "first_word_id": rows[i][0], "last_word_id": rows[i + n - 1][0],
                 "keep_evidence": [r[0] for r in rows[i + n : i + 2 * n]], "reason": "Der zweite Anlauf ist vollständig.", "risks": []}
            )  # fmt: skip
        answer = {"version": 1, "candidate_id": payload["candidate_id"], "operations": operations}  # fmt: skip
        return schema.model_validate(answer), "test-modell"

    monkeypatch.setattr(studio, "consult", consult)
    # Every word of the generated talk has its own pitch, so voices cannot be compared.
    monkeypatch.setattr(hearing, "same_voice", lambda *_: None)
    return asked


def test_checked_proposals_of_a_model_follow_one_cut_list(talk, monkeypatch):
    """Two cuts by a model, decoded: picture, sound, captions and notice share one time axis."""
    studio, job, sounds = talk
    asked = proposed(studio, monkeypatch, "over ten thousand", "it's definitely over")
    first, approved = job["fingerprint"], job["revision_id"]
    act(studio, job, "refine", mode="auto")
    cuts = [c for c in job["suggestions"] if c["kind"] == "repeat"]
    assert [c["applied"] for c in cuts] == [True, True], [c.get("hold") for c in cuts]
    assert job["refine"]["model"] == "test-modell" and job["refine"]["schema"] == 1
    assert job["fingerprint"] != first and job["revision_id"] != approved
    path, plan = final(studio, job), job["plan"]
    gone = removed(sounds)
    heard = pitches(path)
    assert [i for i, _a, _b in heard] == [0, *[i for i in range(1, len(sounds) + 1) if i not in gone]]  # fmt: skip
    seen = marks(path)
    assert not gone & set(seen) and len(seen) == plan["lead"] + sum(b - a for a, b in plan["frames"])  # fmt: skip
    for text, side in (("And", 0), ("Wow!", 0), ("person.", 1)):
        _w, a, b, index = next(s for s in sounds if s[0].lstrip("^") == text and s[3] not in gone)  # fmt: skip
        picture, sound = edges(path, index)
        want = rework.place((a, b)[side] - 2.0, plan)
        assert picture[side] == pytest.approx(want, abs=1 / FPS) and sound[side] == pytest.approx(want, abs=1 / FPS)  # fmt: skip
    joints = np.cumsum([plan["lead"], *[b - a for a, b in plan["frames"]]])[:-1] / FPS
    assert hearing.clicks(path, list(joints)) == []
    assert job["text"].count("definitely") == 1 and job["audit"]["speech"]["issues"] == []  # fmt: skip
    # The revision knows the answer, its model and the words it was made for.
    body = studio.store.revisions(job["id"])[-1]["body"]["edit"]["refine"]
    assert len(body["operations"]) == 2 and body["prompt"] and body["base"] and not body["refused"]  # fmt: skip

    # The same check again applies nothing twice and renders nothing new.
    same = job["fingerprint"]
    act(studio, job, "refine", mode="auto")
    assert job["fingerprint"] == same and len(asked) == 2
    # Declined: audible again, and a further check respects it.
    act(studio, job, "cut_state", cut=cuts[1]["id"], state="decline")
    assert job["text"].count("definitely") == 2 and job["fingerprint"] != same
    act(studio, job, "refine", mode="auto")
    repeat = [c for c in job["suggestions"] if c["kind"] == "repeat"]
    assert [(c["applied"], bool(c.get("declined"))) for c in repeat] == [(True, False), (False, True)]  # fmt: skip
    # Back to the version with both cuts, as a new revision.
    row = next(r for r in studio.versions(job) if r["available"] and not r["active"] and r["reason"].startswith("Feinschnitt"))  # fmt: skip
    act(studio, job, "undo", revision=row["id"])
    assert job["fingerprint"] == same and job["refine"]["applied"] >= 2


def test_proposals_alone_never_change_the_clip(talk, monkeypatch):
    studio, job, _sounds = talk
    asked = proposed(studio, monkeypatch, "it's definitely over")
    before = job["fingerprint"]
    act(studio, job, "refine", mode="suggest")
    cut = next(c for c in job["suggestions"] if "definitely" in c["text"])
    assert job["fingerprint"] == before and not cut["applied"] and cut["by"] == "Lokal und KI"  # fmt: skip
    # The recogniser does not confirm the second attempt: listening stays with a person.
    monkeypatch.setattr(media, "hear", lambda *_: ([], "Test"))
    act(studio, job, "refine", mode="auto")
    cut = next(c for c in job["suggestions"] if "definitely" in c["text"])
    assert job["fingerprint"] == before and not cut["applied"]
    assert "anhören" in cut["hold"][0].casefold()
    act(studio, job, "refine", mode="off")
    assert len(asked) == 2 and job["fine_cut"] == "off"


def captions_of(studio, job):
    """[(start, end, text)] of the caption lines as written for the render."""

    def seconds(stamp):
        h, m, s = stamp.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)

    out = []
    for line in (studio.folder(job) / "captions.ass").read_text("utf-8").splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", 9)
        text = " ".join(
            p.split("}")[-1].strip()
            for p in parts[9].split("{")
            if p.split("}")[-1].strip()
        )
        a, b = seconds(parts[1]), seconds(parts[2])
        if out and out[-1][2] == text and abs(out[-1][1] - a) < 0.02:
            out[-1] = (out[-1][0], b, text)
        else:
            out.append((a, b, text))
    return out


def test_clean_text_over_unchanged_sound_is_found(talk, tmp_path, monkeypatch):
    """The fault of the old export: the captions were tidied, the sound still repeats."""
    studio, job, sounds = talk
    folder = studio.folder(job)
    data = rework.load(folder)
    first = [c for c in data["cuts"] if c["kind"] == "repeat"]
    words = [
        {k: w[k] for k in "wse"}
        for w in data["words"]
        if not any(c["start"] - 0.05 <= w["s"] < c["end"] for c in first)
    ]
    act(studio, job, "captions", words=words)
    assert (
        job["text"].count("over ten thousand") == 2
        and job["text"].count("definitely") == 1
    )
    # The text looks right, the decoded sound still holds both first attempts.
    heard = {i for i, _a, _b in pitches(final(studio, job))}
    assert removed(sounds) - {1} <= heard
    issues = job["audit"]["speech"]["issues"]
    assert [i["kind"] for i in issues] == ["double", "double"], issues
    found = [f for f in job["findings"] if f["kind"] == "double"]
    assert len(found) == 2 and all(f["level"] == "check" for f in found)
    assert "ein weiteres Mal zu hören" in found[0]["text"]
    assert not any("Ton und Untertitel stimmen" in c for c in job["audit"]["checks"])

    # The finished file alone, without its project: analysed first, then compared with the notes.
    old = tmp_path / "alt.mp4"
    shutil.copy(final(studio, job), old)
    texts = {old.name: shown(studio, job)}
    monkeypatch.setattr(ocr, "timeline", lambda path, step=0.1: texts[path.name])
    (tmp_path / "cases.json").write_text(json.dumps(CASES), encoding="utf-8")
    (tmp_path / "criteria.json").write_text(json.dumps(CRITERIA), encoding="utf-8")
    common = [
        "--manifest",
        str(tmp_path / "cases.json"),
        "--criteria",
        str(tmp_path / "criteria.json"),
    ]
    report = tmp_path / "out" / "baseline.json"
    code = acceptance.main(["--reference", str(old), "--report", str(report), *common])
    body = json.loads(report.read_text("utf-8"))
    rows = {r["id"]: r for r in body["checks"]}
    assert rows["amount"]["result"] == rows["closing"]["result"] == acceptance.FAILED
    assert "2-mal hörbar" in rows["amount"]["observation"]
    assert rows["untertitel"]["result"] == acceptance.FAILED
    assert (
        rows["start"]["result"]
        == rows["notice"]["result"]
        == rows["datei"]["result"]
        == acceptance.PASSED
    )
    # The check worked although the file is bad: two separate statements.
    assert code == 0 and body["summary"]["test_result"].startswith(
        "Fehler wie erwartet erkannt"
    )
    assert body["summary"]["media_verdict"] == "nicht freigabefähig"
    # A note that says „fine“ where the check finds a fault is reported as a difference.
    wrong = json.loads(json.dumps(CASES))
    wrong["checks"][1]["reference_label"] = "pass"
    (tmp_path / "wrong.json").write_text(json.dumps(wrong), encoding="utf-8")
    assert acceptance.main(["--reference", str(old), "--report", str(report), "--manifest", str(tmp_path / "wrong.json"), *common[2:]]) == 1  # fmt: skip

    # The same clip with both confirmed cuts is the new export. Passages are found by content.
    act(
        studio,
        job,
        "cuts",
        cuts=[c["id"] for c in job["suggestions"] if c["kind"] != "pause"],
    )
    new = final(studio, job)
    texts[new.name] = shown(studio, job)
    report = tmp_path / "out" / "vergleich.json"
    code = acceptance.main(
        [
            "--reference",
            str(old),
            "--candidate",
            str(new),
            "--report",
            str(report),
            *common,
        ]
    )
    body = json.loads(report.read_text("utf-8"))
    rows = {r["id"]: r for r in body["checks"]}
    for uid in ("start", "amount", "notice", "closing", "datei", "untertitel"):
        assert rows[uid]["result"] == acceptance.PASSED, rows[uid]
    moved = rows["closing"]
    assert moved["new_ms"][0] < moved["old_ms"][0] - 1000, (
        "found by what is said, not by the old time"
    )
    # What nobody measured is never green, and the run does not end as a success.
    assert (
        rows["unknown"]["result"] == rows["logo-herkunft"]["result"] == acceptance.OPEN
    )
    assert code == 3 and "offene Punkte" in body["summary"]["media_verdict"]
    assert all(r["method"] for r in rows.values() if r["result"] == acceptance.PASSED)
    # Without the old export its times cannot be carried over, so nothing is guessed.
    code = acceptance.main(["--candidate", str(new), "--report", str(report), *common])
    rows = {r["id"]: r for r in json.loads(report.read_text("utf-8"))["checks"]}
    assert (
        rows["closing"]["result"] == acceptance.OPEN
        and "--reference" in rows["closing"]["observation"]
    )


CASES = {
    "id": "synthetic",
    "profile": {"min_seconds": 30, "max_seconds": 60, "language": "en", "hook_seconds": 2, "spoken_notice_end_by_seconds": 10},
    "checks": [
        {"id": "start", "reference_window_ms": [0, 2000], "reference_label": "pass", "expected": "Sauberer Anfang."},
        {"id": "amount", "reference_window_ms": [1500, 6000], "reference_label": "fail", "expected": "Ein Anlauf."},
        {"id": "notice", "reference_window_ms": [0, 10000], "reference_label": "pass", "expected": "Ansage frei."},
        {"id": "closing", "reference_window_ms": [31000, 38700], "reference_label": "fail", "expected": "Ein Anlauf bis zum Ende."},
        {"id": "unknown", "reference_window_ms": [0, 38700], "reference_label": "pass", "expected": "Etwas, das niemand misst."},
    ],
}  # fmt: skip
CRITERIA = {
    "checks": {
        "start": [{"kind": "clean_start"}],
        "amount": [{"kind": "said_once", "phrase": "over ten thousand", "with": ["month"]}],
        "notice": [{"kind": "notice"}],
        "closing": [{"kind": "said_once", "phrase": "definitely over", "then": "over ten thousand per person", "until_end": True}],
    }
}  # fmt: skip


def shown(studio, job):
    """The caption lines as a reader of the pictures would return them."""
    lines = captions_of(studio, job)
    return {
        "step": 0.1,
        "duration": job["duration"],
        "captions": [
            {"start": a, "end": b, "text": t, "variants": [t]} for a, b, t in lines
        ],
        "static": [],
        "passing": [],
        "early_samples": 40,
    }


def test_notice_without_room_is_a_conflict_with_its_time(talk):
    """No pause and no room for a still opening: shown with the second, never released alone."""
    studio, job, _sounds = talk
    job["high"] = 38.2
    words = [{k: w[k] for k in "wse"} for w in rework.load(studio.folder(job))["words"]]
    act(studio, job, "captions", words=words)
    assert job["voice_covers"] and not job["lead"]
    a, b = job["voice_conflict"]
    # Lowering the talk does not solve it: the finished mix is measured again.
    assert job["audit"]["notice"] == "covered"
    placed = job["audit"]["notice_at"]
    assert any(x < placed[1] and placed[0] < y for x, y in job["voiced"])
    # In the decoded sound the notice sits where words of the talk are no longer to be heard.
    heard = pitches(final(studio, job))
    tone = next((x, y) for i, x, y in heard if i == 0)
    assert tone[0] == pytest.approx(placed[0], abs=0.1)
    assert len([i for i, _x, _y in heard if i]) < len(_sounds) - 1
    clash = next(
        f
        for f in job["findings"]
        if f["title"] == "Werbehinweis überlagert das Gespräch"
    )
    assert (
        f"{a:.2f}" in clash["text"]
        and f"{b:.2f}" in clash["text"]
        and clash["level"] == "check"
    )
    over = next(
        f
        for f in job["findings"]
        if f["title"] == "Werbehinweis liegt über hörbarer Sprache"
    )
    assert f"{placed[0]:.2f}" in over["text"]


def test_existing_clip_gets_the_cut_after_listening_again(tmp_path, monkeypatch):
    """A clip cut before the second recognition: the finished sound shows the fault, then the way out."""
    studio, job, sounds = setup(tmp_path, monkeypatch, deaf=True)
    assert "nicht verfügbar" in job["listening"]["error"] and not job["recovered"]
    assert not [c for c in job["suggestions"] if c["kind"] == "repeat"]
    assert job["text"].count("over ten thousand") == 2, (
        "captions as the first recognition left them"
    )
    # The finished sound is compared with the captions: every lost passage is reported.
    open_points = [f for f in job["findings"] if f["kind"] in ("voice", "double")]
    second = next(x for x in sounds if x[0] == "^over")
    at = rework.place(second[1] - 2.0, job["plan"])
    target = next(f for f in open_points if f["t"] - 0.5 <= at <= f["until"] + 0.5)
    assert any(
        f["kind"] == "double" and "definitely" in f["observed"] for f in open_points
    )
    assert any(
        "Wow!" in f.get("observed", "") or f["kind"] == "voice" and f is not target
        for f in open_points
    )
    # Recognise the reported passage again and take the words over.
    act(studio, job, "relisten", finding=target["id"])
    again = [{k: w[k] for k in "wse"} for w in job["heard_again"]["words"]]
    assert [w["w"] for w in again][:3] == ["over", "ten", "thousand"]
    again = again[:3]
    words = [{k: w[k] for k in "wse"} for w in rework.load(studio.folder(job))["words"]]
    act(studio, job, "captions", words=sorted([*words, *again], key=lambda w: w["s"]))
    # Now the second start is in the text, so the cut is offered. It is not applied alone.
    offered = [c for c in job["suggestions"] if c["kind"] == "repeat"]
    assert [c["text"] for c in offered] == ["over ten thousand"] and not offered[0][
        "applied"
    ]
    assert not [
        f
        for f in job["findings"]
        if f["kind"] in ("voice", "double") and f["t"] - 0.5 <= at <= f["until"] + 0.5
    ]
    act(
        studio,
        job,
        "cuts",
        cuts=[c["id"] for c in job["suggestions"] if c["applied"]] + [offered[0]["id"]],
    )
    heard = [i for i, _a, _b in pitches(final(studio, job))]
    first = {index_of(sounds, w) for w in ("over", "ten", "thousand")}
    assert not first & set(heard) and job["text"].count("over ten thousand") == 2


def test_doubtful_proposal_never_replaces_a_proven_opening(talk, monkeypatch):
    studio, job, _sounds = talk
    assert job["hook"] == "Over $4M a month on AI models?" and not job.get(
        "hook_rejected"
    )
    assert polish.hook_check(job["hook"], job["text"]) == []

    def proposal(hook):
        draft = {"titles": ["A", "B", "C", "D", "E"], "best": 1, "reason": "", "description": "Text.",
                 "hashtags": ["#ai"], "hook": hook, "review": "ok", "model": "m", "styles": []}  # fmt: skip
        return {"draft": draft, "title": "A", "description": "Text.",
                "copy_review": {"title": "A", "description": "Text.", "hook": hook, "text": "ok"}}  # fmt: skip

    # The opening of the old export: an amount without its limit and without the month.
    monkeypatch.setattr(editorial, "generate", lambda *_: proposal("$10K per person"))
    studio.generate(job)
    assert job["hook"] == "Over $4M a month on AI models?"
    assert (
        job["hook_rejected"]["text"] == "$10K per person"
        and "verworfen" in job["hook_source"]
    )
    note = next(f for f in job["findings"] if f["kind"] == "hook")
    assert "$10K per person" in note["text"] and note["level"] == "hint"
    # A complete proposal is taken as it is.
    monkeypatch.setattr(
        editorial, "generate", lambda *_: proposal("Over $10,000 a month per person?")
    )
    studio.generate(job)
    assert (
        job["hook"] == "Over $10,000 a month per person?" and not job["hook_rejected"]
    )
    # A person's own text always stays. Its conflict is shown instead of being replaced.
    studio.change_hook(job, "$4M per person")
    assert job["hook"] == "$4M per person" and job["hook_source"] == "Manuell"
    titles = [f["title"] for f in job["findings"] if f.get("field") == "hook"]
    assert any(
        "Einschränkung" in t or "Bezug" in t or "Zeitraum" in t for t in titles
    ), titles


# --- counterexamples without a render ----------------------------------------


def said(text, start=1.0, step=0.4):
    """Words with controlled times. A number with a point is a pause in seconds."""
    words, t = [], start
    for token in text.split():
        if "." in token and token.replace(".", "", 1).isdigit():
            t += float(token)
        else:
            words.append(
                {"w": token, "s": round(t, 3), "e": round(t + step * 0.9, 3), "p": 0.9}
            )
            t += step
    return words


def without(words, cut):
    return " ".join(w["w"] for w in words if not cut["start"] <= w["s"] < cut["end"])


@pytest.mark.parametrize("shift", [0.0, 7.3, 41.9])
@pytest.mark.parametrize(
    ("first", "again"),
    [("ten thousand", "ten thousand"), ("$10,000", "$10,000"), ("four million", "4 million"), ("400", "four hundred"), ("$3M", "3 million")],
)  # fmt: skip
def test_repeated_amount_is_offered_and_keeps_its_limit(shift, first, again):
    words = said(
        f"the team spends over {first} 0.5 over {again} dollars a month", 1.0 + shift
    )
    found = rework.repetitions(words)
    assert len(found) == 1 and not found[0]["clear"], (
        "an amount is never shortened on its own"
    )
    assert without(words, found[0]) == f"the team spends over {again} dollars a month"
    assert found[0]["start"] > 2.0 + shift


@pytest.mark.parametrize(
    ("text", "turns", "clear", "kept"),
    [
        # one speaker, a plain false start
        ("and the thing is 0.3 the thing is that quality matters", (), True, "and the thing is that quality matters"),
        # the same words across a change of speaker are an answer or a follow-up question
        ("and the thing is 0.3 the thing is that quality matters", (2.5,), False, None),
        # a corrected number is the statement, not a repetition
        ("the team spends over ten thousand 0.5 over twelve thousand dollars a month", (), None, None),
        ("it costs $10,000 0.4 $12,000 per person", (), None, None),
        # a point inside a figure is part of the amount: 1.5 is not 15
        ("it costs $1.5M 0.4 $15M per person", (), None, None),
        # deliberate repetitions and a narrowed restart stay
        ("No. No. No. It is fine", (), None, None),
        ("we split that across the United States and Asia, 0.4 across Asia. So how much", (), None, None),
        # a question asked again is offered, never removed alone
        ("How many people? 0.6 How many people do you have now", (), False, None),
    ],
)  # fmt: skip
def test_only_a_plain_false_start_goes_on_its_own(text, turns, clear, kept):
    words = said(text)
    found = rework.repetitions(words, turns)
    if clear is None:
        assert found == []
        return
    assert [c["clear"] for c in found] == [clear]
    if turns:
        assert "Sprecher" in found[0]["reason"]
    if kept:
        assert without(words, found[0]) == kept


def test_refrain_pause_and_uncertain_words():
    refrain = said("la la la 0.2 we go up we go up we go up tonight")
    assert rework.repetitions(refrain), "the pattern is there"
    assert rework.suggest(refrain, 9, [], 3, rap=True) == [], (
        "never touched in an own song"
    )
    # A gap in the text proves no pause: while sound is audible nothing is offered.
    words = said("one two three 2.0 four five six")
    assert rework.pauses(words, 6, [(1.0, 5.0)]) == []
    real = rework.pauses(words, 6, [(1.0, 2.2), (4.1, 5.5)])
    assert len(real) == 1 and not real[0]["clear"]
    # A repetition that rests on a word from the second recognition is never cut alone.
    doubt = said("and the thing is 0.3 the thing is that quality matters")
    doubt[4]["recovered"] = True
    assert [c["clear"] for c in rework.repetitions(doubt)] == [False]


def test_opening_sound_is_a_remainder_only_with_its_word_before_the_clip(monkeypatch):
    """Sound at the first picture goes on its own only when the recording shows its word began earlier."""
    db = np.full(300, -20.0)
    db[30:60] = -70.0
    heard = [(0.0, 0.3), (0.6, 3.0)]
    words = said("Hello there", 0.65)
    source, start = Path("source.mp4"), 12.0

    def cut(ear, before=(source, start)):
        monkeypatch.setattr(media, "hear", ear)
        return media.opening_cut(None, db, [dict(w) for w in words], heard, 3.0, {}, before)  # fmt: skip

    def word(text, a, b):
        return {"w": text, "s": start + a, "e": start + b, "p": 0.9}

    asked = []
    across = [word("expensive", -0.3, 0.3)]
    found = cut(lambda path, a, b, _j: asked.append((path, a, b)) or (across, "Test"))
    assert found["clear"] and found["start"] == 0.0 and 0.3 < found["end"] < 0.6
    assert asked == [(source, start - 2.0, start + found["end"])]
    # No word found there proves nothing: the same recognition loses a short reaction.
    found = cut(lambda *_: ([], "Test"))
    assert not found["clear"] and "Anhören" in found["reason"]
    picked = rework.suggest(words, 40, [], 30, auto=True, extra=[found])
    assert [c["applied"] for c in picked if c["kind"] == "start"] == [False]
    # A whole word at the first picture, alone or behind the end of another one.
    for got in (
        [word("Wow!", 0.0, 0.3)],
        [word("Wow!", -0.05, 0.3)],
        [word("expensive", -0.5, 0.1), word("Wow!", 0.12, 0.3)],
        [word("expensive", -0.5, -0.02)],
    ):
        assert not cut(lambda *_, got=got: (got, "Test"))["clear"], got
    # No way to listen, or no recording before the scene: a person decides.
    none = Mock(side_effect=transcribe.TranscriptionUnavailable("kein Modell"))
    assert not cut(none)["clear"]
    never = Mock(side_effect=AssertionError("nichts anzuhören"))
    assert not cut(never, None)["clear"] and not cut(never, (source, 0.0))["clear"]


def test_passage_found_again_keeps_a_new_repetition():
    def export(text):
        return {"speech": {"words": said(text, 0.2, 0.25)}}

    old = export("hello world 2.0 and then we talk about something else")
    once = acceptance.locate(
        old, export("fine 3.0 hello world 2.0 and then we talk"), (0.0, 2.0)
    )
    assert once[0] == pytest.approx(3.15, abs=0.01) and 4.3 < once[1] < 5.9
    twice = export("fine 3.0 hello world 0.8 hello world 2.0 and then we talk")
    a, b = acceptance.locate(old, twice, (0.0, 2.0))
    region = acceptance.said(twice, a, b)
    assert len(acceptance.occurrences(region, hearing.canon("hello world"))) == 2
    # Said again behind another word, where the old passage had room without words.
    apart = export("fine 3.0 hello world and 0.6 hello world 2.0 and then we talk")
    a, b = acceptance.locate(old, apart, (0.0, 2.0))
    region = acceptance.said(apart, a, b)
    assert len(acceptance.occurrences(region, hearing.canon("hello world"))) == 2
    # Also when the old passage had no such room. Without a repetition it stays narrow.
    a, b = acceptance.locate(old, apart, (0.1, 0.7))
    region = acceptance.said(apart, a, b)
    assert len(acceptance.occurrences(region, hearing.canon("hello world"))) == 2
    tight = acceptance.locate(
        old, export("fine 3.0 hello world 2.0 and then we talk"), (0.1, 0.7)
    )
    assert tight[1] == pytest.approx(3.925 + 0.3, abs=0.01)


def test_cut_list_is_whole_frames_without_drift():
    rng = np.random.default_rng(7)
    for _ in range(200):
        duration = float(rng.uniform(8, 90))
        points = np.sort(rng.uniform(0, duration, 2 * int(rng.integers(0, 6))))
        cuts = [
            {
                "start": float(a),
                "end": float(b),
                "applied": True,
                "kind": "repeat",
                "id": str(i),
            }
            for i, (a, b) in enumerate(zip(points[::2], points[1::2], strict=True))
            if b - a > 0.05
        ]
        edit = {"duration": duration, "cuts": cuts, "words": []}
        lead = float(rng.choice([0.0, 0.5, 1.1333]))
        try:
            plan = rework.plan(edit, lead)
        except rework.Problem:
            continue
        frames = plan["frames"]
        assert all(0 <= a < b for a, b in frames)
        assert all(x[1] <= y[0] for x, y in zip(frames, frames[1:], strict=False))
        # Every kept moment lands on one place and comes back to itself.
        for a, b in rework.parts_of(plan):
            for t in (a, (a + b) / 2, b - 1 / 30):
                there = rework.place(t, plan)
                assert there >= plan["lead"] / 30 - 1e-9
                assert rework.origin(there, plan) == pytest.approx(t, abs=1e-6)
        total = plan["lead"] + sum(b - a for a, b in frames)
        assert rework.place(rework.parts_of(plan)[-1][1], plan) == pytest.approx(
            total / 30
        )
        assert plan == rework.plan(edit, lead), "the same decisions give the same list"
    one = rework.plan({"duration": 20.0, "cuts": [], "words": []}, 0.0)
    two = rework.plan(
        {
            "duration": 20.0,
            "cuts": [{"start": 3.0, "end": 4.0, "applied": True}],
            "words": [],
        },
        0.0,
    )
    assert one["id"] != two["id"] and one["version"] == rework.PLAN


def test_notice_needs_a_real_gap_in_the_sound():
    words = said("one two three 2.0 four five six")
    # The text alone shows a gap of two seconds.
    assert disclosure.placement(words, 0, 6, 1.0) is not None
    # The sound runs through it, so there is no place.
    assert (
        disclosure.placement(
            words, 0, 6, 1.0, [(1.0, 5.0)], hearing.SAFETY, hearing.SAFETY
        )
        is None
    )
    at = disclosure.placement(
        words, 0, 6, 1.0, [(1.0, 2.3), (4.2, 5.4)], hearing.SAFETY, hearing.SAFETY
    )
    assert 2.3 + hearing.SAFETY <= at and at + 1.0 + hearing.SAFETY <= 4.2 + 1e-6
    # A recording that opens with half a second of silence cannot sound before that:
    # the second before the talk is then too short, the later pause is taken.
    talk = [(1.0, 2.3), (4.2, 5.4)]
    safe = (hearing.SAFETY, hearing.SAFETY)
    assert disclosure.placement(words, 0, 6, 0.8, talk, *safe) == 0
    assert disclosure.placement(words, 0, 6, 0.8, talk, *safe, 0.5) >= 2.3


def test_level_decides_when_nothing_was_heard(tmp_path):
    # Two tones with a pause: the level shows the pause, and shows that a tone is none.
    sounds = script("one two 1.5 three four", start=0.5)
    record(tmp_path, sounds, 5, "scene.mp4")
    words = [{"w": text, "s": a, "e": b} for text, a, b, _ in sounds]
    parts, gap = [(0.0, 5.0)], sounds[1][2] + 0.3
    assert media.still(tmp_path / "scene.mp4", parts, words, gap, 0.8)
    assert not media.still(tmp_path / "scene.mp4", parts, words, sounds[0][1], 0.8)
    assert not media.still(tmp_path / "missing.mp4", parts, words, gap, 0.8)


def test_end_of_a_passage_stays_before_the_cut():
    edit = {
        "duration": 5.0,
        "words": [],
        "cuts": [{"start": 1.0, "end": 3.0, "applied": True, "kind": "repeat", "id": "a"}],
    }  # fmt: skip
    plan = rework.plan(edit, 0)
    # The moment of the joint opens the part behind the cut and closes the part before it.
    assert rework.origin(1.0, plan) == pytest.approx(3.0)
    assert rework.origin(1.0, plan, end=True) == pytest.approx(1.0)
    assert rework.origin(0.5, plan, end=True) == pytest.approx(0.5)
    assert rework.origin(1.5, plan, end=True) == pytest.approx(3.5)


def test_older_version_clears_what_it_never_had(tmp_path):
    (tmp_path / "clip.mp4").write_bytes(b"picture")
    (tmp_path / "scene.mp4").write_bytes(b"scene")
    rework.store(tmp_path, {"duration": 1.0, "words": [], "cuts": []})
    known = hashlib.sha256(b"picture").hexdigest()
    job = {"base": "clip.mp4", "base_hash": known, "fingerprint": known, "lead": 0.0}
    row = {"body": history.snapshot(tmp_path, job)}
    fields = history.restore(tmp_path, row)
    # Saved before a cut list and a measured notice existed: both go, the rest stays as it was.
    assert fields["lead"] == 0.0 and "hook" not in fields
    assert all(fields[name] is None for name in history.RENDERED)


def test_final_check_counts_only_the_conversation(tmp_path, monkeypatch):
    (tmp_path / "captions.ass").write_text("", encoding="utf-8")
    notice = said("paid promotion", start=0.2)
    talk = said("one two three", start=3.0)
    job = {"timeline": talk, "voice_span": [0.1, 1.1], "speech": "subtitles"}
    monkeypatch.setattr(
        ocr, "spans", lambda _: [(w["s"], w["e"], w["w"]) for w in talk]
    )
    heard = {"words": notice}
    monkeypatch.setattr(media, "hear_all", lambda path, job: (heard["words"], "test"))
    # Only the notice was recognised: that proves nothing about the conversation.
    quality._spoken.clear()
    assert "open" in quality.speech(tmp_path / "a.mp4", job)
    # Delivered captions are compared like recognised ones.
    quality._spoken.clear()
    heard["words"] = notice + talk
    assert quality.speech(tmp_path / "b.mp4", job) == {
        "model": "test",
        "words": 3,
        "issues": [],
    }
    quality._spoken.clear()


@pytest.mark.parametrize(
    ("hook", "spoken", "reasons"),
    [
        ("Over $4M a month on AI models?", "Internal usage of models a month is over four million.", []),
        ("$10K per person", "a person on the team spends over $10,000 a month", ["limit"]),
        ("Over $4M per person", "usage a month is over four million. We have 400 people.", ["period", "wrong_reference"]),
        ("Over $7M a month?", "usage a month is over four million.", ["missing"]),
        ("Over 250 euros a week?", "we pay over 250 euros a week for it", []),
        ("Over 250 euros a month?", "we pay over 250 euros a week for it", ["wrong_period"]),
        ("Genug Kunden?", "wir haben genug Kunden", []),
        # The opposite limit, a dropped reference and features of two different statements.
        ("Over $10K a month per person?", "We spend under $10,000 a month per person.", ["wrong_limit"]),
        ("Over $10K a month?", "We spend over $10,000 a month per person.", ["reference"]),
        ("Over $10K a month per person?", "We spend over ten thousand, over $10,000 a month per person.", []),
        ("10K pro Monat pro Person", "Das sind 10K pro Monat für die Firma. Und 10K pro Jahr pro Person.", ["mixed"]),
        ("Over $2K a month?", "We spend over $1,000 a month and under $2,000 a year.", ["wrong_limit", "wrong_period"]),
        # Another currency than the one that is said. Without a spoken currency the amount decides.
        ("Over $2K a month?", "We spend over €2,000 a month.", ["wrong_currency"]),
        ("Over $2K a month?", "We spend over 2,000 euros a month.", ["wrong_currency"]),
        ("Over $2K a month?", "We spend over two thousand a month.", []),
    ],
)  # fmt: skip
def test_opening_needs_amount_limit_period_and_reference(hook, spoken, reasons):
    assert sorted(d["reason"] for d in polish.hook_check(hook, spoken)) == sorted(
        reasons
    )


def test_local_opening_from_any_amount():
    text = "We pay over 2,500 euros a week for it."
    hook = polish.amount_hook(text)
    assert hook == "Over €2.5K a week?" and polish.hook_check(hook, text) == []
    # No amount with limit and period in the talk: no opening is made up from it.
    assert polish.amount_hook("Nothing to count here.") == ""
    assert polish.amount_hook("We pay 2,500 euros for it.") == ""
    # Limit, period and reference come from the same amount, and the reference stays.
    assert (
        polish.amount_hook("We spend over $10,000 a month per person.")
        == "Over $10K a month per person?"
    )
    assert (
        polish.amount_hook("We spend over $1,000 a month and under $2,000 a year.")
        == "Under $2K a year?"
    )


def test_short_reaction_gets_its_own_readable_line():
    words = said(
        "is over four million. 1.2 Wow! 0.1 How many people do you have?", step=0.3
    )
    wow = next(w for w in words if w["w"] == "Wow!")
    wow["e"] = wow["s"] + 0.15  # as short as recognised
    chunks = captions.chunk_words(words, 2, sentences=True)
    texts = [" ".join(w["w"] for w in c) for c in chunks]
    assert "Wow!" in texts and "million." in [t.split()[-1] for t in texts]
    assert captions.chunk_words(words, 2) != chunks, (
        "other renders keep their line breaks"
    )


def test_sound_against_captions():
    spoken = said(
        "we spend over ten thousand 0.4 over ten thousand dollars a month 1.5 Wow! 0.5 it is definitely over $10,000 per person"
    )
    by = {w["w"]: w for w in spoken}

    def lines(words):
        return [(w["s"], w["e"], w["w"].upper()) for w in words]

    assert hearing.compare(spoken, lines(spoken)) == []
    # The reaction is audible and not shown.
    shown = [w for w in spoken if w["w"] != "Wow!"]
    found = hearing.compare(spoken, lines(shown))
    assert [(i["kind"], i["text"]) for i in found] == [("uncaptioned", "Wow!")]
    # One attempt is shown, two are audible.
    once = spoken[:2] + spoken[5:]
    found = hearing.compare(spoken, lines(once))
    assert [(i["kind"], i["text"]) for i in found] == [("double", "over ten thousand")]
    # The amount is on screen long before it is said.
    early = [dict(w) for w in spoken]
    amount = next(w for w in early if w["w"] == "$10,000")
    amount["s"] -= 2.2
    found = hearing.compare(spoken, sorted(lines(early)))
    assert [i["kind"] for i in found] == ["sync"] and found[0][
        "ahead"
    ] == pytest.approx(2.2, abs=0.1)
    # A figure keeps its decimal point: 1.5 on the sound is not 15 on screen.
    figure = [
        {"w": w, "s": 1 + 0.4 * i, "e": 1.36 + 0.4 * i}
        for i, w in enumerate("we made 1.5 million".split())
    ]
    found = hearing.compare(figure, [(1.0, 2.6, "WE MADE 15 MILLION")])
    assert [i["text"] for i in found] == ["1.5 million"]
    assert hearing.compare(figure, [(1.0, 2.6, "WE MADE $1.5M")]) == []
    # A word inside another word shows nothing. Captions read without their spaces still count.
    denied = said("we are not selling another company")
    found = hearing.compare(denied, [(1.0, 3.4, "WE ARE SELLING ANOTHER COMPANY")])
    assert ("uncaptioned", "not") in [(i["kind"], i["text"]) for i in found]
    assert (
        hearing.compare(denied, [(1.0, 3.4, "WEARE NOT SELLING ANOTHERCOMPANY")]) == []
    )
    # A caption word nobody said can turn the statement around. A filler cannot.
    plain = said("we are selling")
    found = hearing.compare(plain, [(1.0, 2.2, "WE ARE NOT SELLING")])
    assert [(i["kind"], i["text"], i["shown"]) for i in found] == [("wording", "", "not")]  # fmt: skip
    assert "im Ton nicht erkannt" in acceptance.describe(found[0])
    assert hearing.compare(plain, [(1.0, 2.2, "SO WE ARE SELLING")]) == []
    # Only the main reading of a picture counts for that, not one of its misreadings.
    assert hearing.compare(plain, [(1.0, 2.2, "WE ARE SELLING WE ARE NOT SELLING", "WE ARE SELLING")]) == []  # fmt: skip
    # Neither do its spoken neighbours in another order: a + not + her is not „another“.
    denied = said("not a word to her")
    found = hearing.compare(denied, [(1.0, 3.0, "ANOTHER WORD TO HER")])
    assert "not" in " ".join(i["text"] for i in found)
    # A caption may drop a small spoken word or hold a filler the recogniser lost.
    found = hearing.compare(said("like we are split across"), [(1.0, 3.0, "LIKE WESPLIT ACROSS")])  # fmt: skip
    assert [(i["kind"], i["text"]) for i in found if i["kind"] != "sync"] == [
        ("wording", "are")
    ]
    assert hearing.compare(said("how much do you"), [(1.0, 2.6, "SOHOW MUCH DO YOU")]) == []  # fmt: skip
    # Nothing audible, nothing invented: silence gives no finding and no word.
    assert hearing.compare(shown, lines(shown)) == []
    assert by["Wow!"]["w"] not in " ".join(
        i["text"] for i in hearing.compare(shown, lines(shown))
    )


def test_second_recognition_adds_only_what_is_heard(tmp_path, monkeypatch):
    sounds = script(
        "one two three 1.5 ^Wow! 0.8 four five six 1.5 seven eight", start=0.5
    )
    record(tmp_path, sounds, 8, "scene.mp4")
    scene, job = tmp_path / "scene.mp4", {"language": "en"}
    monkeypatch.setattr(rework, "listen", level_meter)
    heard, words = level_meter(scene), first_pass(sounds)
    assert len(heard) == 4 and "Wow!" not in [w["w"] for w in words]

    # Audible and recognised: added with measured start and end, marked as second recognition.
    monkeypatch.setattr(media, "hear", Ear(sounds).hear)
    merged, added, note = media.second_pass(
        scene, [dict(w) for w in words], heard, 8.0, job
    )
    wow = next(s for s in sounds if s[0] == "^Wow!")
    assert [w["w"] for w in added] == ["Wow!"] and added[0]["recovered"]
    assert added[0]["s"] == pytest.approx(wow[1], abs=0.05) and added[0][
        "e"
    ] == pytest.approx(wow[2], abs=0.05)
    assert [
        w["w"] for w in merged
    ] == "one two three Wow! four five six seven eight".split()
    assert note["added"] == 1

    # Audible, but the recogniser gives no word: nothing is made up, the passage stays open.
    monkeypatch.setattr(media, "hear", Ear(sounds, unknown={wow[3]}).hear)
    merged, added, note = media.second_pass(
        scene, [dict(w) for w in words], heard, 8.0, job
    )
    assert added == [] and [w["w"] for w in merged] == [w["w"] for w in words]
    assert hearing.suspects(merged, heard, 8.0), (
        "still reported as speech without a caption"
    )

    # No local speech model: the same, with the reason.
    def missing(*_):
        raise transcribe.TranscriptionUnavailable("kein Modell")

    monkeypatch.setattr(media, "hear", missing)
    merged, added, note = media.second_pass(
        scene, [dict(w) for w in words], heard, 8.0, job
    )
    assert added == [] and "nicht verfügbar" in note["error"]

    # Silence where a reaction might be expected: no passage, no word, whatever a face shows.
    quiet = script("one two three 3.0 four five six", start=0.5)
    record(tmp_path, quiet, 8, "still.mp4")
    calm = level_meter(tmp_path / "still.mp4")
    monkeypatch.setattr(
        media, "hear", Mock(side_effect=AssertionError("nothing to recognise"))
    )
    merged, added, note = media.second_pass(
        tmp_path / "still.mp4", first_pass(quiet), calm, 8.0, job
    )
    assert added == [] and note == {}


@pytest.mark.parametrize(
    ("question", "sure"),
    [("Can I ask you something?", True), ("Was it worth it?", False)],
)
def test_new_question_at_the_end_is_cut_before_its_first_sound(tmp_path, monkeypatch, question, sure):  # fmt: skip
    """The clip closes on the finished answer. A question that may be rhetorical is offered only."""
    sounds = script(f"we built it in one year. 0.6 {question}", start=0.5)
    (tmp_path / "in").mkdir()
    record(tmp_path / "in", sounds, 7)
    patch(monkeypatch, Ear(sounds))
    job = {
        "demo": False,
        "profile": "speech",
        "low": 2,
        "language": "en",
        "auto_cut": True,
    }
    clip = {"start": 0.0, "end": 6.0, "words": first_pass(sounds)}
    made = media.begin(tmp_path / "in", tmp_path, job, clip)
    cut = next(c for c in made["cuts"] if c["kind"] == "end")
    assert cut["applied"] is sure and cut["text"] == question and ("rhetorisch" in cut["reason"]) is not sure  # fmt: skip
    last = next(s for s in sounds if s[0] == "year.")
    first = sounds[sounds.index(last) + 1]
    assert last[2] <= cut["start"] <= first[1], "neither the answer nor the question is touched"  # fmt: skip
    parts = rework.parts_of(rework.plan(dict(made, cuts=[dict(cut, applied=True)])))
    media.timeline(tmp_path / "scene.mp4", tmp_path / "out.mp4", parts, 0)
    heard = [i for i, _a, _b in pitches(tmp_path / "out.mp4")]
    assert heard == [s[3] for s in sounds if s[3] <= last[3]]
    # Too short without it: the cut is taken back instead of filling up with silence.
    job["low"] = 5
    made = media.begin(tmp_path / "in", tmp_path, job, clip)
    assert not any(c["applied"] for c in made["cuts"])


def test_song_is_neither_completed_nor_shortened(tmp_path, monkeypatch):
    sounds = script(
        "we go up 0.3 we go up 0.3 we go up tonight 1.0 ^yeah 0.5 we go up", start=0.5
    )
    (tmp_path / "in").mkdir()
    record(tmp_path / "in", sounds, 9)
    monkeypatch.setattr(rework, "listen", level_meter)
    monkeypatch.setattr(
        media,
        "hear",
        Mock(side_effect=AssertionError("kein zweiter Durchlauf im Lied")),
    )
    job = {"demo": False, "profile": "rap", "low": 3, "language": "en"}
    clip = {"start": 0.0, "end": 9.0, "words": first_pass(sounds)}
    made = media.begin(tmp_path / "in", tmp_path, job, clip)
    assert made["cuts"] == [] and made["second"] == []
    assert [w["w"] for w in made["words"]] == [w["w"] for w in first_pass(sounds)]


# --- the acceptance run itself --------------------------------------------------


def run(tmp_path, *args):
    cases = tmp_path / "cases.json"
    if not cases.exists():
        cases.write_text(json.dumps(CASES), encoding="utf-8")
        (tmp_path / "criteria.json").write_text(json.dumps(CRITERIA), encoding="utf-8")
    report = tmp_path / "out" / "report.json"
    code = acceptance.main(
        [
            *args,
            "--manifest",
            str(cases),
            "--criteria",
            str(tmp_path / "criteria.json"),
            "--report",
            str(report),
        ]
    )
    return code, json.loads(report.read_text("utf-8")) if report.exists() else None


@pytest.fixture
def small(tmp_path, monkeypatch):
    sounds = script("one two three 0.6 four five six", start=0.5)
    record(tmp_path, sounds, 6, "export.mp4")
    monkeypatch.setattr(rework, "listen", level_meter)
    return tmp_path / "export.mp4", sounds


def test_acceptance_needs_the_requested_file(tmp_path, small, capsys):
    path, _sounds = small
    # A requested reference that is missing is never a success.
    code, body = run(tmp_path, "--reference", str(tmp_path / "fehlt.mp4"))
    assert code == 2 and body is None and "Referenz fehlt" in capsys.readouterr().err
    code, body = run(
        tmp_path, "--reference", str(path), "--candidate", str(tmp_path / "neu.mp4")
    )
    assert code == 2 and "Neuer Export fehlt" in capsys.readouterr().err
    # Another file than the one the catalogue names is not the reference.
    cases = dict(CASES, reference={"sha256": "0" * 64})
    (tmp_path / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
    code, body = run(tmp_path, "--reference", str(path))
    assert code == 2 and "SHA-256" in capsys.readouterr().err
    # Reports hold recognised text and stay out of the repository.
    inside = acceptance.ROOT / "bericht.json"
    code = acceptance.main(
        [
            "--reference",
            str(path),
            "--manifest",
            str(tmp_path / "cases.json"),
            "--report",
            str(inside),
        ]
    )
    assert code == 2 and not inside.exists() and "außerhalb" in capsys.readouterr().err
    # A report never replaces a file it was made from.
    catalogue = (tmp_path / "cases.json").read_bytes()
    for given in (
        tmp_path / "cases.json",
        tmp_path / "." / "sub" / ".." / "cases.json",
    ):
        code = acceptance.main(
            ["--reference", str(path), "--manifest", str(tmp_path / "cases.json"), "--report", str(given)]
        )  # fmt: skip
        assert code == 2 and "überschreiben" in capsys.readouterr().err
    assert (tmp_path / "cases.json").read_bytes() == catalogue
    code = acceptance.main(
        ["--reference", str(path), "--manifest", str(tmp_path / "cases.json"), "--report", str(path)]
    )  # fmt: skip
    assert (
        code == 2
        and "überschreiben" in capsys.readouterr().err
        and path.stat().st_size > 1000
    )


def test_acceptance_without_speech_or_text_recognition_blocks_exactly_those_points(
    tmp_path, small, monkeypatch
):
    path, sounds = small
    # No local speech model (the default of this test run) and no text recognition.
    monkeypatch.setattr(ocr, "engine", lambda: None)
    code, body = run(tmp_path, "--reference", str(path))
    rows = {r["id"]: r for r in body["checks"]}
    assert code == 2 and body["summary"]["test_result"] == "blockiert"
    assert (
        rows["amount"]["result"]
        == rows["notice"]["result"]
        == rows["untertitel"]["result"]
        == acceptance.BLOCKED
    )
    assert "Spracherkennung fehlt" in rows["notice"]["observation"]
    # What needs neither is still measured, and the report says how to repeat the run.
    assert (
        rows["datei"]["result"] == acceptance.FAILED
        and "640×360" in rows["datei"]["observation"]
    )
    assert rows["start"]["result"] == acceptance.OPEN
    assert (
        "studio.acceptance" in body["summary"]["retry"]
        and "nicht beurteilbar" in body["summary"]["media_verdict"]
    )

    # With speech but without text recognition only the reading checks stay blocked.
    monkeypatch.setattr(media, "hear", Ear(sounds).hear)
    code, body = run(tmp_path, "--reference", str(path))
    rows = {r["id"]: r for r in body["checks"]}
    assert code == 2
    assert rows["start"]["result"] == acceptance.PASSED
    assert (
        rows["untertitel"]["result"] == acceptance.BLOCKED
        and "Texterkennung fehlt" in rows["untertitel"]["observation"]
    )
    assert rows["notice"]["result"] == acceptance.OPEN, (
        "no notice heard: a person has to listen"
    )


def test_external_recogniser_and_labels(tmp_path, small, monkeypatch):
    """A local program can stand in for the speech model. Labels never reach the measurement."""
    path, sounds = small
    program = tmp_path / "hear.py"
    words = Ear(sounds).words(path)
    program.write_text(
        "import json, sys\n"
        f"words = {words!r}\n"
        "a, b = float(sys.argv[3]), float(sys.argv[4])\n"
        "json.dump({'words': [w for w in words if a <= w['s'] < b]}, open(sys.argv[2], 'w'))\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ocr, "timeline", lambda p, step=0.1: {
        "step": 0.1, "duration": 6.0, "static": [], "passing": [], "early_samples": 40,
        "captions": [{"start": w["s"], "end": w["e"], "text": w["w"].upper(), "variants": [w["w"].upper()]} for w in words],
    })  # fmt: skip
    seen = []
    real = acceptance.analyse
    monkeypatch.setattr(
        acceptance, "analyse", lambda *a, **k: seen.append(a) or real(*a, **k)
    )
    import sys

    command = f'"{sys.executable}" "{program}" {{media}} {{out}} {{start}} {{end}}'
    code, body = run(tmp_path, "--reference", str(path), "--recognizer", command)
    rows = {r["id"]: r for r in body["checks"]}
    assert rows["untertitel"]["result"] == acceptance.PASSED, rows["untertitel"]
    assert body["methods"]["speech"] == "lokales Programm"
    # The analysis got the file, the language and the recogniser, never the catalogue.
    assert len(seen) == 1 and not any(isinstance(x, dict) for x in seen[0])
    # Notes that call a clean passage faulty are reported as a difference, not adopted.
    assert rows["amount"]["agreement"] in ("nicht entschieden", "Fehler nicht erkannt")
    # A noted fault that the run could not decide is no successful counter-check.
    assert code == 1, body["summary"]
    assert body["summary"]["test_result"].startswith(
        "Angemerkter Fehler nicht nachgewiesen"
    ) or body["summary"]["test_result"].startswith("Prüfung weicht")


def test_prepared_logo_is_compared_unchanged_at_the_same_size_too(
    tmp_path, monkeypatch
):
    """Preparing a finished logo again can change a faint edge without changing its size."""
    logo = np.full((57, 510, 4), 200, np.uint8)
    path, video = tmp_path / "logo.png", tmp_path / "x.mp4"
    cv2.imwrite(str(path), logo)
    again = logo.copy()
    again[:, 0, 3] = 0
    monkeypatch.setattr(briefing, "normalize_logo", lambda _raw: cv2.imencode(".png", again)[1].tobytes())  # fmt: skip
    monkeypatch.setattr(quality, "logo_present", lambda _frame, found, _place: np.array_equal(found, logo))  # fmt: skip
    media.ff.ffmpeg(
        "-f", "lavfi", "-i", "color=c=gray:s=1080x1920:r=5:d=1", "-c:v", "libx264",
        "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(video),
    )  # fmt: skip
    case = acceptance.Case(video, {"video": {"duration": 1.0}}, {}, path)
    assert acceptance.asset(case, {})[0] == acceptance.PASSED


def test_acceptance_rules_on_measured_values(tmp_path, monkeypatch):
    video = {"width": 1080, "height": 1920, "fps": 30.0, "duration": 40.0, "audio": True}  # fmt: skip
    opening = {"text": "Over $4M a month?", "first": 0.0, "last": 2.0, "box": [300, 400, 780, 480]}  # fmt: skip
    label = {"text": "Paid promotion", "share": 1.0, "first": 0.0, "last": 39.0, "box": [40, 60, 400, 100]}  # fmt: skip
    talk = said("we spend over four million a month on models")
    data = {
        "video": video,
        "decodable": True,
        "speech": {"words": talk, "problem": "", "model": "test"},
        "sound": {"heard": [], "cut_in": None, "cut_out": False},
        "text": {"step": 0.1, "static": [label], "passing": [opening], "captions": []},
    }
    profile = {"min_seconds": 30, "max_seconds": 60, "hook_seconds": 2}
    case = acceptance.Case(tmp_path / "x.mp4", data, profile, None)
    rule = {"kind": "hook", "amount": 4000000, "limit": True, "period": "month"}
    assert acceptance.hook(case, rule)[0] == acceptance.PASSED
    # Readable, but not a word was recognised: the sound proves nothing, so nothing is confirmed.
    deaf = dict(data, speech={"words": [], "problem": "kein Modell", "model": ""})
    result = acceptance.hook(acceptance.Case(case.path, deaf, profile, None), rule)
    assert result[0] == acceptance.BLOCKED and "lesbar" in result[1]
    # A file without a picture track fails on its format instead of stopping the run.
    blind = dict(data, video=dict(video, width=None, height=None, fps=None))
    result = acceptance.file_format(
        acceptance.Case(case.path, blind, profile, None), {}
    )
    assert result[0] == acceptance.FAILED and "keine Bildspur" in result[1]
    # A label that only appears after four seconds is not there all the time.
    rule = {"kind": "overlays", "label": "paid promotion"}
    assert acceptance.overlays(case, rule)[0] == acceptance.PASSED
    late = dict(data, text=dict(data["text"], static=[dict(label, first=4.0)]))
    result = acceptance.overlays(acceptance.Case(case.path, late, profile, None), rule)
    assert result[0] == acceptance.FAILED and "nur von 4.0" in result[1]
    # In a new export only checks of the opening keep their time. What is said is found again.
    found = []
    monkeypatch.setattr(
        acceptance,
        "locate",
        lambda old, new, window: found.append(window) or (3.2, 4.5),
    )
    check = {"id": "amount", "reference_window_ms": [0, 2000]}
    row = acceptance.judge(
        case, check, [{"kind": "said_once", "phrase": "over 4 million"}], data, True
    )
    assert found == [[0.0, 2.0]] and row["new_ms"] == [3200, 4500]
    row = acceptance.judge(case, check, [{"kind": "clean_start"}], data, True)
    assert row["new_ms"] == [0, 2000] and len(found) == 1
    # A passage over the whole of a short old export is the whole new export.
    brief = dict(data, video=dict(video, duration=2.0))
    row = acceptance.judge(case, check, [{"kind": "whole"}], brief, True)
    assert row["new_ms"] == [0, 40000] and len(found) == 1
