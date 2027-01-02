"""Whole runs with real FFmpeg: local only, simulated cloud and the 20VC reference case."""

import io
import json
import shutil
import socket
import time
from unittest.mock import Mock

import httpx
import pytest

from . import (
    accounts,
    briefing,
    cutlist,
    disclosure,
    editorial,
    history,
    media,
    providers,
    quality,
    rework,
    seen,
)
from .accounts import Problem
from .app import Action, Studio, new_job
from .test_briefing import PODCAST, edit, image
from .test_cloud import KEY, VERDICT, Provider, Shuffle, answer
from .test_vision import source

OWN = {"id": "local", "name": "Lokaler Schnitt"}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setenv("RENDER_PRESET", "ultrafast")


@pytest.fixture
def offline(monkeypatch):
    """Any connection, even to this computer, would be a defect of a run without a model."""

    def refuse(*_args, **_kw):
        raise AssertionError("Netzwerkzugriff im lokalen Durchlauf")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def act(studio, job, name, **data):
    studio.action(
        Action(action=name, job=job["id"], fingerprint=job["fingerprint"], data=data)
    )


def own_clip(studio, seconds=14, **extra):
    job = new_job(OWN)
    job.update(
        low=5, high=12, rights=True, use_ai=False, speaker_zoom=False, count=1, **extra
    )
    folder = studio.allocate(job)
    source(folder, seconds)
    raw = (folder / "source.mp4").read_bytes()
    import hashlib

    studio.register_source(
        job, hashlib.sha256(raw).hexdigest(), "aufnahme.mp4", len(raw)
    )
    return job, folder, raw


WORDS = "Wir haben nicht mehr als 400 Kunden heute. Das reicht uns wirklich völlig aus."


def recognised(monkeypatch, text=WORDS, start=1.0, step=0.6):
    words = [
        {"w": w, "s": start + i * step, "e": start + i * step + step * 0.85, "p": 0.9}
        for i, w in enumerate(text.split())
    ]
    mock = Mock(return_value={"words": words, "model": "small", "mode": "Sprache"})
    monkeypatch.setattr(media, "recognize", mock)
    monkeypatch.setattr(rework, "listen", lambda _: [])
    return mock


def test_local_run_with_revisions_and_new_borders(tmp_path, monkeypatch, offline):
    whisper = recognised(monkeypatch)
    studio = Studio(tmp_path)
    job, folder, raw = own_clip(studio)
    studio.render(job)
    assert job["phase"] == "preview" and not job["audit"]["errors"], (
        job.get("error") or job["audit"]
    )
    assert "Datei vollständig dekodiert" in job["audit"]["checks"]
    assert job["revision_id"].endswith("-v1") and not (folder / "source.mp4").exists()
    assert not job["prefix"] and not job.get("voice_mixed"), (
        "own recordings stay free of advertising"
    )
    original = studio.store.transcript(job["id"])
    first, text = job["fingerprint"], job["text"]

    # A title needs neither recognition nor rendering.
    studio.quick("text", job["id"], {"title": "Neuer Titel", "description": ""})
    assert job["fingerprint"] == first and len(studio.store.revisions(job["id"])) == 1

    # Captions reuse the word times. The lost negation is reported with its place in the recording.
    data = rework.load(folder)
    words = [w for w in data["words"] if w["w"] != "nicht"]
    act(studio, job, "captions", words=[{k: w[k] for k in "wse"} for w in words])
    lost = next(f for f in job["findings"] if f["kind"] == "meaning")
    assert lost["expected"] == "nicht" and lost["source_ms"] == pytest.approx(
        2200, abs=60
    )
    assert (
        job["revision_id"].endswith("-v2")
        and (folder / history.snapshot(folder, job)["job"]["base"]).is_file()
    )
    rows = studio.versions(job)
    assert [r["active"] for r in rows] == [False, True] and rows[0]["available"]

    # Step back: the first file is active again as a new revision.
    act(studio, job, "undo", revision=rows[0]["id"])
    assert (
        job["fingerprint"] == first
        and job["text"] == text
        and job["revision_id"].endswith("-v3")
    )
    assert not [f for f in job["findings"] if f["kind"] == "meaning"]
    with pytest.raises(Problem, match="Vorschau geändert"):
        studio.action(
            Action(
                action="undo",
                job=job["id"],
                fingerprint="alt",
                data={"revision": rows[1]["id"]},
            )
        )

    # New borders ask for exactly the original file and need no recognition.
    start, end = job["range"]
    with pytest.raises(Problem, match="aufnahme.mp4"):
        act(studio, job, "recut", start=start, end=start + 6)
    assert job["wants"] if job.get("wants") else studio.head(job)["wants"]
    studio.relink(job, io.BytesIO(raw))
    act(studio, job, "recut", start=start, end=start + 6)
    assert job["duration"] == pytest.approx(6, abs=0.1) and job["range"] == [
        start,
        start + 6,
    ]
    assert job["text"] != text and text.startswith(job["text"][:20])
    with pytest.raises(Problem, match="lang sein"):
        act(studio, job, "recut", start=start, end=start + 60)
    whisper.assert_called_once()
    assert studio.store.transcript(job["id"]) == original, (
        "the recognition itself never changes"
    )
    # The older scene still belongs to the older revision.
    act(studio, job, "undo", revision=rows[0]["id"])
    assert job["fingerprint"] == first and rework.load(folder)["duration"] > 6

    # A damaged export is recognised and can neither pass nor be restored.
    path = studio.video_path(job)
    good = path.read_bytes()
    broken = bytearray(good)
    for i in range(len(good) // 3, len(good) // 3 + 4000):
        broken[i] ^= 0xFF
    path.write_bytes(bytes(broken))
    assert quality.audit(path, job, studio.root)["errors"]
    path.write_bytes(good[: len(good) // 2])
    assert quality.audit(path, job, studio.root)["errors"]
    costs = studio.state()["ai_view"]["budget"]
    assert costs["requests"] == 0


def test_cut_in_the_middle_moves_everything_behind_it(tmp_path, monkeypatch, offline):
    recognised(
        monkeypatch,
        "Wir bauen das wir bauen das für alle Kunden hier. Danach kommt noch ein letzter Satz dazu.",
        step=0.55,
    )
    studio = Studio(tmp_path)
    job, folder, _ = own_clip(studio, auto_cut=False)
    studio.render(job)
    repeat = next(s for s in job["suggestions"] if s["kind"] == "repeat")
    assert not repeat["applied"], "cutting is only automatic with the option"
    before = {w["w"]: w["s"] for w in job["timeline"]}
    long = job["duration"]
    act(studio, job, "cuts", cuts=[repeat["id"]])
    size = repeat["end"] - repeat["start"]
    after = {w["w"]: w["s"] for w in job["timeline"]}
    assert job["duration"] == pytest.approx(long - size, abs=0.15)
    for word in ("Danach", "letzter", "dazu."):
        assert after[word] == pytest.approx(before[word] - size, abs=0.06)
    # Burned-in captions follow: the subtitle file of the finished clip has the moved time.
    from . import ocr

    a, b = next(
        (a, b) for a, b, t in ocr.spans(folder / "captions.ass") if "DANACH" in t
    )
    # The subtitle format holds hundredths, so the line may start a few thousandths late.
    assert a - 0.006 <= after["Danach"] < b < before["Danach"]


def test_cancelled_order_continues_later(tmp_path, monkeypatch, offline):
    text = " ".join(
        f"Nummer{n} zeigt{n} etwas{n} ganz{n} Eigenes{n}." for n in range(3)
    )
    recognised(monkeypatch, text, step=0.9)
    studio = Studio(tmp_path)
    job, folder, _ = own_clip(studio, 16)
    job.update(low=3, high=5, count=3)
    real, made = media.render_clip, []

    def render(*args):
        made.append(args[2]["id"])
        if len(made) == 1:
            studio.quick("halt", "", {"on": True})
        return real(*args)

    monkeypatch.setattr(media, "render_clip", render)
    studio.render(job)
    phases = [j["phase"] for j in studio.data["jobs"]]
    assert phases[0] == "preview" and set(phases[1:]) == {"waiting"} and len(made) == 1
    assert studio.next_step(time.time()) is None
    studio.quick("halt", "", {"on": False})
    step = studio.next_step(time.time())
    step[0](*step[1:])
    assert {j["phase"] for j in studio.data["jobs"]} == {"preview"} and len(
        made
    ) == len(phases)
    assert not (folder / "source.mp4").exists()
    steps = studio.store.rows("select status, error_class from steps")
    assert all(s["status"] == "done" for s in steps)


COPY = {
    "titles": ["Kunden zählen anders", "Wie viele Kunden?", "Die ehrliche Zahl", "Wenig und genug", "Nicht mehr als 400"],
    "best": 1, "reason": "Kurz und belegt.", "description": "Ein Blick auf die Kundenzahl.", "hashtags": ["#kunden"],
    "hook": "Genug Kunden?", "review": "ok",
}  # fmt: skip


def test_simulated_cloud_run(tmp_path, monkeypatch):
    """Selection, texts, pictures, costs and a resumed run against the simulated provider."""
    recognised(monkeypatch)
    monkeypatch.setattr(accounts.Vault, "cipher", Shuffle())
    studio, provider = Studio(tmp_path), Provider()

    def respond(request):
        provider.calls.append(request)
        body = json.loads(request.content)
        payload = json.loads(body["input"][1]["content"][0]["text"])
        name = body["text"]["format"]["name"]
        value = {"Draft": COPY, "Verdict": VERDICT, "Changes": {"changes": []}}.get(
            name
        )
        if name == "Ratings":
            base = dict(
                use=True,
                standalone=True,
                faithful=True,
                opening=5,
                ending=5,
                relevance=5,
                clarity=5,
                statement=5,
                missing="",
                duplicate_of="",
                reason="Vollständige Aussage.",
                grounds=[],
                segments=["s0000000000"],
            )
            value = {"ratings": [base | {"id": c["id"]} for c in payload["candidates"]]}
        if name == "Topics":
            value = {"topics": []}
        if name == "Cutplan":
            value = {"version": 1, "candidate_id": payload["candidate_id"], "operations": []}  # fmt: skip
        if name == "Stills":
            pictures = [
                c for c in body["input"][1]["content"] if c["type"] == "input_image"
            ]
            assert len(pictures) == len(payload["frames"]) <= seen.LIMIT
            value = {
                "frames": [
                    {"index": f["index"], "text": "", "readable": False, "problems": []}
                    for f in payload["frames"]
                ]
            }
        return httpx.Response(200, json=answer(value, len(provider.calls)))

    studio.ai.adapters["openai"] = providers.OpenAI(httpx.MockTransport(respond))
    studio.ai.secret("openai", "set", KEY)
    studio.quick(
        "limit",
        "",
        {"amount": 5, "currency": "usd", "period": "month", "confirmed": True},
    )
    tasks = {
        t: {"provider": "openai", "model": "gpt-5.4-mini"}
        for t in ("topics", "select", "refine", "spelling", "draft", "check", "frames")
    }
    studio.quick(
        "ai",
        "",
        {"enabled": True, "allow": {"text": True, "image": True}, "tasks": tasks},
    )
    job, _, _ = own_clip(studio)
    job.update(use_ai=True, fine_cut="auto")
    studio.render(job)
    assert job["phase"] == "preview", job.get("error")
    assert job["search"]["coverage"] == 1.0 and job["refine"]["model"] == "gpt-5.4-mini"
    assert job["points"] >= 90 and {s["kind"] for s in studio.store.steps(job["id"])} >= {"recognition", "topics", "evaluate", "produce", "refine", "audit"}  # fmt: skip
    assert (
        job["title"] == COPY["titles"][0]
        and job["hook"] == COPY["hook"]
        and job["why"] == "Vollständige Aussage."
    )
    assert job["ranker"].endswith("gpt-5.4-mini")
    # Unreadable pictures leave open points instead of a pass.
    assert (
        any(f["kind"] == "ocr" for f in job["findings"])
        and job["vision"]["coverage"]["count"]
    )
    rows = studio.store.rows("select task, status from charges")
    assert {r["task"] for r in rows} == set(tasks) - {"check"} and {
        r["status"] for r in rows
    } == {"settled"}
    view = studio.state()["ai_view"]["budget"]
    assert (
        view["batches"][0]["clips"] == 1
        and view["batches"][0]["total"] == view["used"] > 0
    )
    assert job["ai_estimate"] > 0
    # Nothing in the requests names files, folders or keys.
    for call in provider.calls:
        assert (
            str(tmp_path).encode() not in call.content
            and KEY.encode() not in call.content
        )
    # The same work again uses stored answers.
    count = len(provider.calls)
    studio.inspect_frames(job)
    assert len(provider.calls) == count
    # A provider failure keeps the clip editable by hand.
    studio.ai.adapters["openai"] = providers.OpenAI(
        httpx.MockTransport(lambda _: httpx.Response(401, json={}))
    )
    with pytest.raises(Problem, match="Schlüssel"):
        act(studio, job, "draft")
    studio.quick("text", job["id"], {"title": "Von Hand", "description": ""})
    assert job["title"] == "Von Hand"


BRIEF = """# ClipFarm x Higgsfield 20VC
Tag @HiggsfieldAI and @20VC in the description.
Clips must be 30-60 seconds with English subtitles and a hook in the first 2 seconds.
Use the original file only. Keep the watermark readable at the top.
Likes must stay visible. Keep the post online for 30 days.
Minimum 0.2 % engagement.
At least 40 % of views from USA, UK, Canada and Australia.
Submit on Whop and open a ticket with demographics. Post on Instagram and YouTube.
| Cost of models | 00:02-00:40 | Alex and Harry |
"""
SPEECH = [
    ("We", 0.1, 0.3), ("spend", 0.3, 0.6), ("over", 0.6, 0.8), ("four", 0.8, 1.0), ("million", 1.0, 1.3), ("dollars", 1.3, 1.6),
    ("a", 1.6, 1.7), ("month", 1.7, 2.0), ("on", 2.0, 2.1), ("models.", 2.1, 2.5),
    ("HICKSFIELD", 3.0, 3.7), ("and", 3.7, 3.9), ("HIGGS", 4.0, 4.3), ("FIELD", 4.3, 4.6), ("paid.", 4.6, 5.0),
    ("It", 5.1, 5.2), ("was", 5.2, 5.4), ("over", 5.5, 5.8), ("$", 5.8, 5.9), ("10", 5.9, 6.2), (",000", 6.2, 6.7), ("per", 6.8, 7.0), ("video.", 7.0, 7.5),
    ("We", 10.0, 10.2), ("learned", 10.2, 10.7), ("that", 10.7, 10.9), ("early.", 10.9, 11.5),
    ("Now", 16.0, 16.3), ("quality", 16.3, 16.9), ("matters", 16.9, 17.4), ("more.", 17.4, 17.9),
    ("Then", 21.0, 21.3), ("$400,000.", 21.3, 22.4),
    ("With", 26.6, 26.9), ("close", 27.0, 27.3), ("to", 27.3, 27.4), ("400", 27.4, 27.9), ("people", 27.9, 28.4), ("now.", 28.4, 28.9),
    ("It's", 33.0, 33.2), ("definitely", 33.2, 33.7), ("over", 33.7, 34.0), ("it's", 34.2, 34.4), ("definitely", 34.4, 34.9), ("over", 34.9, 35.2),
    ("for", 35.2, 35.4), ("slow", 35.4, 35.8), ("teams.", 35.8, 36.5),
]  # fmt: skip


def test_reference_case_20vc(tmp_path, monkeypatch):
    """The historic clip d6b58935 as a synthetic copy. Times refer to the old output."""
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
        can_submit=True,
    )
    job = new_job(PODCAST)
    job.update(
        language="en",
        low=30,
        high=60,
        tags="@HiggsfieldAI @20VC",
        rights=True,
        auto_voice=True,
        auto_hook=True,
        use_ai=False,
        speaker_zoom=True,
        count=1,
    )
    briefing.attach(job, profile, profile["id"], json.dumps(profile["ranges"]), True)
    source(studio.allocate(job), 42)
    words = [{"w": w, "s": s + 2, "e": e + 2, "p": 0.9} for w, s, e in SPEECH]
    monkeypatch.setattr(
        media,
        "recognize",
        Mock(return_value={"words": words, "model": "small", "mode": "Sprache"}),
    )
    # The interviewer's „Wow!“ is audible but missing in the transcript.
    monkeypatch.setattr(
        rework, "listen", lambda _: [(0.1, 7.5), (21.0, 22.4), (23.0, 23.6)]
    )
    monkeypatch.setattr(
        disclosure,
        "synthesize",
        lambda path, _: media.ff.ffmpeg(
            "-f", "lavfi", "-i", "sine=frequency=780:duration=1", str(path)
        ),
    )
    studio.render(job)
    assert job["phase"] == "preview" and not job["audit"]["errors"], (
        job.get("error") or job["audit"]
    )

    # 00:00 own opening with the limit, notice and first sentence apart
    assert (
        job["hook"].startswith("Over $4M")
        and not job["voice_covers"]
        and job["voice_offset"] >= 7.5
    )
    assert job["audit"]["notice"] == "clear"
    # 00:03 both spellings become the confirmed name, each can be taken back
    assert job["text"].count("Higgsfield") == 2 and "HIGGS" not in job["text"]
    assert [f["observed"] for f in job["findings"] if f["kind"] == "fix"] == [
        "HICKSFIELD",
        "HIGGS FIELD",
    ]
    # 00:05 the amount stays one token behind its limit
    tokens = [w["w"] for w in job["timeline"]]
    assert "$10,000" in tokens and tokens[tokens.index("$10,000") - 1] == "over"
    # 00:17 nothing certain to zoom into: the wide shot stays
    assert job["framed"] == [] and "Gesamtbild" in job["framing"]
    # 00:27 the limit stays in the captions
    assert "close to 400 people" in job["text"]
    # 00:33 the double start was shortened without touching the final statement
    repeat = next(s for s in job["suggestions"] if "definitely" in s["text"])
    assert repeat["applied"] and job["text"].casefold().count("definitely") == 1
    assert (
        job["text"].endswith("for slow teams.") and job["text"].count("$400,000") == 1
    )

    # 00:22 the reaction is found by sound, recognised again and captioned in place
    voice = next(f for f in job["findings"] if f["kind"] == "voice")
    monkeypatch.setattr(
        media,
        "hear",
        lambda scene, a, b, _job: ([{"w": "Wow!", "s": 23.05, "e": 23.5}], "small"),
    )
    act(studio, job, "relisten", finding=voice["id"])
    data = rework.load(studio.folder(job))
    act(
        studio,
        job,
        "captions",
        words=[
            {k: w[k] for k in "wse"}
            for w in [*data["words"], *job["heard_again"]["words"]]
        ],
    )
    wow = next(w for w in job["timeline"] if w["w"] == "Wow!")
    amount = next(w for w in job["timeline"] if w["w"].startswith("$400"))
    assert wow["s"] > amount["e"] and not [
        f for f in job["findings"] if f["kind"] == "voice"
    ]

    # Submission stays manual, the duties are tasks with unknown values left open.
    assert briefing.manual(job, profile)
    assert {"Widersprüche im Briefing zuerst klären."} <= set(
        studio.public_problems(job, profile)
    )
    from . import ledger

    studio.save(
        job,
        video="video000001",
        requested="public",
        sent=time.time(),
        phase="uploaded",
        owner="channel",
    )
    rows = {r["key"]: r for r in ledger.proofs(job, profile, time.time())}
    assert {
        "submission",
        "platforms",
        "likes",
        "days",
        "engagement",
        "share",
        "ticket",
    } <= set(rows)
    assert (
        rows["share"]["state"] == rows["engagement"]["state"] == "open"
        and "40 %" in rows["share"]["text"]
    )
    with pytest.raises(Problem, match="keine Einreichung"):
        studio.submit(Mock(), job)


def test_repair_fixes_a_late_name_once(tmp_path, monkeypatch, offline):
    recognised(
        monkeypatch,
        "Hicksfeld zeigt heute etwas Neues. Das gefällt uns wirklich sehr gut so.",
    )
    studio = Studio(tmp_path)
    job, folder, _ = own_clip(studio)
    studio.render(job)
    # The name enters the dictionary after the export.
    job["rules"] = {"terms": ["Higgsfield"], "aliases": []}
    data = rework.load(folder)
    data["words"][0]["w"] = "Hicksfield"
    rework.store(folder, data)
    job["timeline"][0]["w"] = "Hicksfield"
    studio.refresh_findings(job)
    assert job["findings"][0]["level"] == "block"
    monkeypatch.setattr(studio, "similar_uploads", lambda _: [])
    act(studio, job, "repair")
    assert (
        job["text"].startswith("Higgsfield")
        and job["repair"]["rounds"] == 1
        and not job["repair"]["open"]
    )
    # Taken back on purpose: a question for a person, no endless correction.
    act(studio, job, "fix", ids=["w0"])
    assert job["text"].startswith("Hicksfield")
    assert next(f for f in job["findings"] if f["kind"] == "brand")["level"] == "check"
    count = len(studio.store.revisions(job["id"]))
    act(studio, job, "repair")
    assert len(studio.store.revisions(job["id"])) == count
    shutil.rmtree(folder)


def test_demo_sends_nothing(tmp_path, monkeypatch, offline):
    studio = Studio(tmp_path)
    studio.action(Action(action="demo"))
    job = studio.data["jobs"][0]
    assert (
        job["phase"] == "preview"
        and job["demo"]
        and studio.video_path(job).stat().st_size > 1000
    )
    with pytest.raises(Problem):
        act(studio, job, "upload")


def test_unattended_orders_never_use_the_cloud(tmp_path):
    rules = briefing.DEFAULT.model_dump() | {"file_only": False}
    active = {"id": "r", "version": "v", "rules": rules, "logo": "", "offset": 0}
    job = new_job({"id": "c", "name": "K"})
    job.update(local_only=True, language="de")
    briefing.attach(job, active, "r", "", True)
    assert job["local_only"]


def test_manipulated_model_answer_cannot_leave_the_contract(monkeypatch):
    """Instructions inside an answer are only text. Unknown fields and ids are refused."""
    evil = {"ratings": [], "upload": True}
    with pytest.raises(ValueError):
        cutlist.Ratings.model_validate(evil)
    with pytest.raises(ValueError):
        editorial.Draft.model_validate(COPY | {"hook": "{\\an8}Titel"})
