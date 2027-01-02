"""Acceptance criteria of the product vision. Real FFmpeg, no accounts, no network."""

import json
import shutil
import sqlite3
import time
from unittest.mock import AsyncMock, Mock

import pytest

from . import (
    accounts,
    briefing,
    cutlist,
    disclosure,
    editorial,
    evidence,
    fit,
    ledger,
    media,
    ocr,
    rework,
    search,
    store,
)
from .accounts import Problem
from .app import Action, Studio, new_job
from .test_briefing import PODCAST, edit, image

BRIEF = """# ClipFarm x Higgsfield
Tag @HiggsfieldAI and @20VC in the description.
Clips must be 30-60 seconds with English subtitles and a hook.
Use the original file only. Keep the watermark readable at the top.
Likes must stay visible. Keep the post online for 30 days.
Minimum 0.2 % engagement.
At least 40 % of views from USA, UK, Canada and Australia.
Submit on Whop and open a ticket with demographics. Post on Instagram and YouTube.
| Cost of models | 00:02-00:36 | Alex and Harry |
"""
SPEECH = [
    # word, start, end - a shortened stand-in for the 20VC passage
    ("Hicksfield", 0.1, 0.6), ("spends", 0.6, 1.0), ("over", 1.0, 1.3), ("four", 1.3, 1.6),
    ("million.", 1.6, 2.1), ("Four", 2.2, 2.5), ("million", 2.5, 3.0), ("dollars", 3.0, 3.5),
    ("a", 3.5, 3.6), ("month", 3.6, 4.0), ("on", 4.0, 4.2), ("models.", 4.2, 4.8),
    ("And", 9.0, 9.2), ("the", 9.2, 9.4), ("thing", 9.4, 9.8), ("is", 9.8, 10.0),
    ("the", 10.1, 10.3), ("thing", 10.3, 10.7), ("is", 10.7, 10.9), ("that", 10.9, 11.1),
    ("quality", 11.1, 11.6), ("matters", 11.6, 12.1), ("more", 12.1, 12.4), ("than", 12.4, 12.6),
    ("price.", 12.6, 13.2), ("We", 20.0, 20.2), ("learned", 20.2, 20.7), ("that", 20.7, 20.9),
    ("early.", 20.9, 21.5), ("It", 30.0, 30.2), ("works.", 30.2, 30.9),
]  # fmt: skip


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setenv("RENDER_PRESET", "ultrafast")


def source(folder, seconds=40):
    media.ff.ffmpeg(
        "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=250:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(folder / "source.mp4"),
    )  # fmt: skip


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    """One real export, shared by the tests below as a copy."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("RENDER_PRESET", "ultrafast")
        root = tmp_path_factory.mktemp("podcast")
        return root, prepare(root, patch)


@pytest.fixture
def podcast(rendered, tmp_path, monkeypatch):
    root, recognize = rendered
    target = tmp_path / "copy"
    shutil.copytree(root, target)
    with sqlite3.connect(target / store.NAME) as db:
        db.execute(
            "update jobs set body=replace(body, ?, ?)",
            (json.dumps(str(root)), json.dumps(str(target))),
        )
    db.close()
    studio = Studio(target)
    # Any further recognition would be a defect.
    monkeypatch.setattr(media, "recognize", recognize)
    return studio, studio.data["jobs"][0], recognize


def act(studio, job, name, **data):
    studio.action(
        Action(action=name, job=job["id"], fingerprint=job["fingerprint"], data=data)
    )


def prepare(tmp_path, monkeypatch):
    """Recognition and voice output are replaced, the rest is real."""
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
        auto_voice=True, auto_hook=True, use_ai=False, speaker_zoom=True, count=1,
    )  # fmt: skip
    briefing.attach(job, profile, profile["id"], json.dumps(profile["ranges"]), True)
    folder = studio.allocate(job)
    source(folder)
    words = [{"w": w, "s": s + 2, "e": e + 2, "p": 0.9} for w, s, e in SPEECH]
    recognize = Mock(return_value={"words": words, "model": "small", "mode": "Sprache"})
    monkeypatch.setattr(media, "recognize", recognize)
    # Harry's short reaction at second 15 is audible but missing in the transcript.
    monkeypatch.setattr(
        rework, "listen", lambda _: [(0.1, 4.8), (9.0, 13.2), (15.0, 15.6)]
    )
    monkeypatch.setattr(
        disclosure,
        "synthesize",
        lambda path, _: media.ff.ffmpeg(
            "-f", "lavfi", "-i", "sine=frequency=780:duration=1", str(path)
        ),
    )
    studio.render(job)
    return recognize


def kinds(job):
    return [f["kind"] for f in job["findings"]]


def test_20vc_acceptance(podcast):
    studio, job, recognize = podcast
    assert job["phase"] == "preview" and not job["audit"]["errors"], job["audit"]
    # The protected brand is corrected before the export.
    assert job["text"].startswith("Higgsfield spends over four million.")
    assert job["corrections"] == ["Hicksfield → Higgsfield"]
    # The notice uses a real pause instead of covering the first sentence.
    assert job["voice_offset"] >= 4.8 and not job["voice_covers"]
    # An unfinished start is removed, the repeated amount is only offered for comparison.
    repeat = {s["text"]: s for s in job["suggestions"] if s["kind"] == "repeat"}
    assert (
        repeat["the thing is"]["applied"]
        and "the thing is the thing" not in job["text"]
    )
    amount = repeat["four million."]
    assert not amount["applied"] and "over" in amount["reason"]
    # The reaction is reported with its second.
    voice = next(f for f in job["findings"] if f["kind"] == "voice")
    assert voice["t"] == pytest.approx(15 - 1.1, abs=0.3)

    # Comparing and applying a shorter version keeps „over“ with the amount.
    wanted = [s["id"] for s in job["suggestions"] if s["applied"]] + [amount["id"]]
    before = job["fingerprint"]
    act(studio, job, "variant", cuts=wanted)
    assert job["fingerprint"] == before and job["variant"]["duration"] < job["duration"]
    act(studio, job, "cuts", cuts=wanted)
    assert "over four million. dollars a month" in job["text"]

    assert not job["audit"]["errors"], job["audit"]


def test_captions_without_whisper_or_source(podcast):
    """Add the missing reaction and correct a brand from the clip folder alone."""
    studio, job, recognize = podcast
    words = rework.load(studio.folder(job))["words"]
    words.append({"w": "Wow!", "s": 15.05, "e": 15.6})
    act(studio, job, "captions", words=words)
    assert "Wow!" in job["text"] and "voice" not in kinds(job)
    recognize.assert_called_once()
    assert not (studio.folder(job) / "source.mp4").exists()
    assert not job["audit"]["errors"], job["audit"]
    shown = [t for _, t in ocr.captions(studio.folder(job) / "captions.ass")]
    assert any("WOW!" in t for t in shown) and any("HIGGSFIELD" in t for t in shown)

    # A wrong brand entered later blocks the release until it is corrected.
    words[0]["w"] = "HICKSFIELD"
    act(studio, job, "captions", words=words)
    block = job["findings"][0]
    assert (
        block["level"] == "block" and block["term"] == "Higgsfield" and block["t"] < 1
    )
    with pytest.raises(Problem, match="nur durch eine Korrektur"):
        studio.quick("seen", job["id"], {"finding": block["id"]})
    assert any("Markenname" in p for p in studio.problems(job))
    act(studio, job, "fix_brand", finding=block["id"])
    assert "brand" not in kinds(job) and "Higgsfield" in job["text"]


def test_state_is_available_while_rendering(podcast):
    studio, job, _ = podcast
    studio.save(job, audit=None, variant=None)
    state = studio.state()
    assert "MP4-Prüfung ausstehend." in state["blockers"][job["id"]]


def test_framing_by_hand(podcast):
    studio, job, _ = podcast
    act(
        studio,
        job,
        "framing",
        shots=[
            {"start": 0.0, "end": 3.0, "x": 0.2},
            {"start": 3.0, "end": 6.0, "x": None},
        ],
    )
    assert "von Hand" in job["framing"] and not job["audit"]["errors"]
    assert job["revisions"] == 1


def test_profile_change_reruns_only_affected_steps(podcast):
    studio, job, recognize = podcast
    profile = studio.data["profiles"][PODCAST["id"]]
    spec = json.loads(json.dumps(edit(profile)))
    spec["rules"]["tags"] = [*spec["rules"]["tags"], "#AI"]
    new = briefing.confirm(studio.root, PODCAST, profile, json.dumps(spec), None)
    studio.save(studio.data, profiles={PODCAST["id"]: new})
    assert "geändert" in studio.problems(job)[0]
    video = job["fingerprint"]
    studio.action(Action(action="recheck_all", data={"campaign": PODCAST["id"]}))
    assert job["fingerprint"] == video and "#AI" in job["description"].split()
    assert not any("geändert" in p for p in studio.problems(job))
    spec["rules"]["position"] = "center"
    new = briefing.confirm(studio.root, PODCAST, new, json.dumps(spec), None)
    studio.save(studio.data, profiles={PODCAST["id"]: new})
    studio.action(Action(action="recheck", job=job["id"]))
    assert job["fingerprint"] != video and not job["audit"]["errors"]
    recognize.assert_called_once()


def test_ocr_reports_unreadable_caption(podcast):
    studio, job, _ = podcast
    captions = studio.folder(job) / "captions.ass"
    captions.write_text(
        captions.read_text("utf-8").replace("HIGGSFIELD", "SOMETHING"), "utf-8"
    )
    info = media.ff.probe(studio.video_path(job))
    import numpy as np

    y = job["layout"]["caption"]
    result = ocr.read(
        studio.video_path(job), dict(job, hook=""), info.fps,
        np.s_[y - 80 : y + 80, 75:935], np.s_[0:1, 0:1],
    )  # fmt: skip
    first = result["unreadable"][0]
    assert "SOMETHING" in first["expected"] and "HIGGSFIELD" in first["read"].upper()


def test_speaker_corrections_are_kept():
    def words(text):
        return [
            {"w": w, "s": i * 0.3, "e": i * 0.3 + 0.28}
            for i, w in enumerate(text.split())
        ]

    assert not rework.repetitions(
        words("we pay four million no sorry four million euros")
    )
    assert not rework.repetitions(words("this is very very good"))
    clear = rework.repetitions(words("so I think that so I think that works"))
    assert clear[0]["clear"]
    later = rework.repetitions(words("four million over four million dollars"))[0]
    assert not later["clear"] and later["end"] == pytest.approx(0.6 - 0.04)
    assert rework.near("Higgsfield's", ["Higgsfield"]) is None
    assert not rework.certain("clouds", ("Claude", 0.8))


def test_notice_opens_before_speech_without_a_pause(tmp_path):
    job = new_job({"id": "c", "name": "C"})
    job.update(low=3, high=12, voice_source="Windows-Stimme", language="en")
    source(tmp_path, 6)
    media.ff.ffmpeg("-f", "lavfi", "-i", "sine=duration=1", str(tmp_path / "voice.wav"))
    words = [{"w": f"word{i}", "s": i * 0.5, "e": i * 0.5 + 0.5} for i in range(12)]
    clip = {"start": 0.0, "end": 6.0, "words": words, "text": ""}
    meta = media.render_clip(tmp_path, tmp_path, job, None, {"model": ""}, clip, "")
    assert (
        meta["lead"] > 1 and meta["timeline"][0]["s"] >= 1 and not meta["voice_covers"]
    )
    assert meta["duration"] == pytest.approx(6 + meta["lead"], abs=0.1)


def test_batch_prefers_complete_thoughts():
    words, t = [], 0.0
    topics = [
        "Autos Motoren Reifen Straßen Tempo",
        "Kuchen Zucker Butter Mehl Backofen",
    ]
    for text in [topics[0], topics[1], topics[0]]:
        for w in (text + " erklärt ausführlich jemand heute hier.").split():
            words.append({"w": w, "s": t, "e": t + 0.8})
            t += 0.85
        t += 1
    report = []
    clips = media.moments(words, [], t, 7, 11, "", 10, report)
    assert len(clips) == 2 and any("dasselbe" in r["reason"] for r in report)


# --- briefing -----------------------------------------------------------------


def test_rules_have_sources_and_differences():
    first = briefing.proposal(PODCAST, BRIEF.encode(), "", use_ai=False)
    rules = first["rules"]
    assert rules["share"] == 40 and rules["countries"] == ["US", "GB", "CA", "AU"]
    assert rules["likes"] and rules["platforms"] == ["youtube", "instagram"]
    assert first["evidence"]["length"]["line"] == 3
    assert "0.2 %" in first["evidence"]["engagement"]["quote"]
    assert any("Instagram" in c for c in first["conflicts"])
    assert not evidence.unclear(first)
    other = {"id": "x", "name": "Andere"}
    old = briefing.proposal(
        other, b"Clips 20-40 seconds. Stay online for 10 days.", "", use_ai=False
    )
    new = briefing.proposal(
        other,
        b"Clips 20-40 seconds. Stay online for 20 days.",
        "",
        use_ai=False,
        active=old,
    )
    assert [(r["old"], r["new"]) for r in new["changes"]["rules"]] == [
        ("10 Tage", "20 Tage")
    ]
    assert len(new["changes"]["lines"]) == 2
    assert "language" in evidence.unclear(new)
    assert any(
        "Mehrere Längen" in c
        for c in evidence.conflicts("15-30 seconds or 30-60 seconds", rules)
    )


def test_model_quotes_must_exist(monkeypatch):
    answer = dict(
        briefing.DEFAULT.model_dump(),
        evidence={"language": "Only English please", "hook": "invented"},
    )
    monkeypatch.setattr(
        editorial, "inference", Mock(return_value=(json.dumps(answer), "m"))
    )
    result = briefing.proposal(
        {"id": "a", "name": "A"}, b"Intro\nOnly English please.", ""
    )
    assert (
        result["evidence"]["language"]["line"] == 2 and "hook" not in result["evidence"]
    )


def test_profiles_from_earlier_versions_stay_valid(tmp_path):
    campaign = {"id": "a", "name": "A"}
    profile = briefing.proposal(campaign, b"x", "", use_ai=False)
    for field in (
        "terms",
        "countries",
        "share",
        "likes",
        "platforms",
        "external_approval",
        "deadline",
    ):
        profile["rules"].pop(field)
    profile = {
        k: profile[k] for k in ("campaign", "id", "rules", "ranges", "offset")
    } | {"version": "v1", "logo": ""}
    job = dict(new_job(campaign), rules=dict(profile["rules"]), brief_id="v1")
    saved = briefing.confirm(
        tmp_path, campaign, profile, json.dumps(edit(profile)), None
    )
    assert saved["version"] == "v1"
    assert "Profil" not in " ".join(briefing.issues(job, saved, "t", ""))


# --- releases, restart and uncertain uploads ------------------------------------

CAMPAIGN = {
    "id": "cmp",
    "name": "Pilot",
    "kind": "cpm",
    "rate": {"value": 200, "currency": "usd"},
}


def clip(studio, n, **extra):
    job = new_job(CAMPAIGN)
    folder = studio.allocate(job)
    (folder / "clip.mp4").write_bytes(b"clip%d" % n)
    from .app import digest

    job.update(
        phase="preview", fingerprint=digest(folder / "clip.mp4"), rights=True, title=f"Clip {n}",
        description="Werbung", prefix="Werbung", text="Test", duration=20, **extra,
    )  # fmt: skip
    return job


@pytest.fixture
def release(tmp_path, monkeypatch):
    studio = Studio(tmp_path)
    jobs = [clip(studio, n) for n in range(3)]
    studio.save(
        studio.data, jobs=jobs, campaigns=[CAMPAIGN], channel={"id": "channel", "name": "K"}, can_submit=True,
        policies={"cmp": {"mode": "batch"}},
    )  # fmt: skip
    monkeypatch.setattr(studio, "start", lambda fn, *args: studio.worker(fn, args))
    monkeypatch.setattr(studio, "current", AsyncMock())
    monkeypatch.setattr(accounts, "youtube", Mock())
    monkeypatch.setattr(accounts, "channel", Mock(return_value={"id": "channel"}))
    upload = Mock(side_effect=[f"video00000{n}" for n in range(1, 9)])
    monkeypatch.setattr(accounts, "upload", upload)
    monkeypatch.setattr(
        accounts, "details",
        lambda *_: {"visibility": "public", "processing": "processed", "channel": "channel", "paid": True},
    )  # fmt: skip
    plan = Action(
        action="approve", approved=True,
        data={"ids": [j["id"] for j in jobs], "channel": "channel", "visibility": "public", "gap": 30},
    )  # fmt: skip
    return studio, jobs, upload, plan


def test_batch_release_is_bound_and_scheduled(release):
    studio, jobs, upload, plan = release
    with pytest.raises(Problem, match="ausdrücklich"):
        studio.action(plan.model_copy(update={"approved": False}))
    studio.data["policies"]["cmp"]["mode"] = "guided"
    with pytest.raises(Problem, match="Stapelbetrieb"):
        studio.action(plan)
    studio.data["policies"]["cmp"]["mode"] = "batch"
    studio.action(plan)
    now = time.time()
    studio.quick("pause", "", {"on": True})
    assert not studio.tick(now + 1)
    studio.quick("pause", "", {"on": False})
    assert studio.tick(now + 1) and jobs[0]["video"]
    assert not studio.tick(now + 2) and upload.call_count == 1
    # A new title cancels the approval of this clip only.
    studio.quick("text", jobs[1]["id"], {"title": "Anders", "description": "Werbung"})
    assert (
        jobs[1]["release"]["status"] == "held"
        and "Titel" in jobs[1]["release"]["reason"]
    )
    studio.tick(now + 3602)
    assert upload.call_count == 2 and jobs[2]["video"] and not jobs[1].get("video")


def test_missed_appointment_waits_for_a_person(release):
    studio, jobs, upload, plan = release
    studio.action(plan)
    assert not studio.tick(time.time() + 3 * 3600)
    assert all(j["release"]["status"] == "held" for j in jobs)
    upload.assert_not_called()


def test_timeout_after_upload_never_uploads_twice(release, monkeypatch):
    studio, jobs, upload, plan = release
    upload.side_effect = [TimeoutError(), "video000002", "video000003"]
    found = Mock(return_value=[])
    monkeypatch.setattr(accounts, "find_uploads", found)
    studio.action(plan)
    now = time.time()
    studio.tick(now + 1)
    assert jobs[0]["phase"] == "uncertain" and found.call_count == 1
    assert jobs[0]["release"]["status"] == "held"
    with pytest.raises(Problem, match="15 Minuten"):
        studio.action(Action(action="confirm_absent", approved=True, job=jobs[0]["id"]))
    # A failed connection does not count as a comparison and never unlocks the clip.
    studio.save(jobs[0], sent=now - 3600, reconciled={"at": now, "tries": 1})
    with pytest.raises(Problem, match="Zuerst den Upload"):
        studio.action(Action(action="confirm_absent", approved=True, job=jobs[0]["id"]))
    # The rest of the batch continues on schedule.
    studio.tick(now + 1802)
    assert jobs[1]["video"] == "video000002"
    # A later comparison finds the video and adopts it.
    found.return_value = [{"id": "foundvideo1", "at": now}]
    studio.tick(now + 1900)
    assert jobs[0]["video"] == "foundvideo1" and jobs[0]["phase"] == "uploaded"
    studio.tick(now + 3602)
    assert upload.call_count == 3


def test_interrupted_upload_is_reconciled_immediately(release, monkeypatch):
    studio, jobs, upload, plan = release
    upload.side_effect = TimeoutError()
    monkeypatch.setattr(
        accounts, "find_uploads", lambda *_: [{"id": "foundvideo1", "at": time.time()}]
    )
    studio.action(plan)
    studio.tick(time.time() + 1)
    assert jobs[0]["video"] == "foundvideo1" and jobs[0]["release"]["status"] == "done"
    assert not studio.error


def test_find_uploads_contract():
    service = Mock()
    service.channels.return_value.list.return_value.execute.return_value = {
        "items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU"}}}]
    }
    service.playlistItems.return_value.list.return_value.execute.return_value = {
        "items": [{"contentDetails": {"videoId": v}} for v in "abcd"]
    }

    def video(uid, title, at, length):
        return {
            "id": uid,
            "snippet": {"title": title, "publishedAt": at},
            "contentDetails": {"duration": length},
        }

    service.videos.return_value.list.return_value.execute.return_value = {
        "items": [
            video("a", "T", "2027-01-01T10:00:05Z", "PT35S"),
            video("b", "T", "2026-12-01T10:00:05Z", "PT35S"),
            video("c", "Other", "2027-01-01T10:00:05Z", "PT35S"),
            video("d", "T", "2027-01-01T10:00:05Z", "PT1M5S"),
        ]
    }
    hits = accounts.find_uploads(service, "T", 1798797600, 35.2)
    assert [h["id"] for h in hits] == ["a"]


def test_batch_continues_after_restart(tmp_path, monkeypatch):
    studio = Studio(tmp_path)
    job = new_job({"id": "local", "name": "Lokal"})
    job.update(low=3, high=5, count=3, use_ai=False, speaker_zoom=False, rights=True)
    folder = studio.allocate(job)
    source(folder, 18)
    words = [
        {"w": w, "s": n * 6 + i * 0.7, "e": n * 6 + i * 0.7 + 0.6}
        for n in range(3)
        for i, w in enumerate(
            f"Nummer{n} zeigt{n} etwas{n} ganz{n} Eigenes{n}.".split()
        )
    ]
    recognize = Mock(return_value={"words": words, "model": "small", "mode": "Sprache"})
    monkeypatch.setattr(media, "recognize", recognize)
    real = media.render_clip
    calls = []

    def crash(*args):
        calls.append(args[2]["id"])
        if len(calls) == 2:
            raise KeyboardInterrupt  # the process is gone, no cleanup of states
        return real(*args)

    monkeypatch.setattr(media, "render_clip", crash)
    unlink = type(folder).unlink
    monkeypatch.setattr(
        type(folder),
        "unlink",
        lambda self, **kw: (
            None if self.name in ("source.mp4", "plan.json") else unlink(self, **kw)
        ),
    )
    with pytest.raises(KeyboardInterrupt):
        studio.render(job)
    monkeypatch.setattr(type(folder), "unlink", unlink)

    again = Studio(tmp_path)
    assert [j["phase"] for j in again.data["jobs"]] == ["preview", "waiting", "waiting"]
    first = again.data["jobs"][0]["fingerprint"]
    monkeypatch.setattr(again, "start", lambda fn, *args: again.worker(fn, args))
    assert again.tick()
    assert not again.error, again.error
    assert [j["phase"] for j in again.data["jobs"]] == ["preview"] * 3
    assert again.data["jobs"][0]["fingerprint"] == first
    recognize.assert_called_once()
    assert not (folder / "source.mp4").exists() and not again.tick()


def test_new_order_is_queued_while_busy(tmp_path):
    from fastapi.testclient import TestClient

    from .app import ORIGIN, build

    with TestClient(build(tmp_path), base_url=ORIGIN) as client:
        studio = client.app.state.studio
        studio.busy = "Anderer Auftrag"
        answer = client.post(
            "/render",
            headers={"Origin": ORIGIN, "X-Studio": studio.token},
            data={
                "campaign": "local",
                "rights": "true",
                "low": 4,
                "high": 6,
                "language": "de",
            },
            files={"source": ("a.mp4", b"video")},
        )
        assert answer.status_code == 202
        job = Studio(tmp_path).data["jobs"][0]
        assert job["phase"] == "waiting"
        assert (tmp_path / job["id"] / "source.mp4").read_bytes() == b"video"
        assert not studio.tick()
        studio.busy = ""
        assert studio.next_step(0)[1]["id"] == job["id"]


def test_upload_is_not_repeated_after_restart(release):
    studio, jobs, _, plan = release
    studio.action(plan)
    studio.save(jobs[0], phase="uploading", owner="channel", sent=time.time())
    again = Studio(studio.root)
    assert again.data["jobs"][0]["phase"] == "uncertain"
    assert again.data["jobs"][0]["release"]["status"] == "held"


# --- automation -----------------------------------------------------------------


def automatic(studio, jobs, monkeypatch):
    profile = briefing.proposal(
        CAMPAIGN,
        b"Clips 15-30 seconds in English. Use the original file. No watermark. Tag #ad. Submit here.",
        "",
        use_ai=False,
    )
    spec = edit(profile)
    spec["rules"].update(
        low=15, high=30, language="en", manual=False, tags=["#ad"], terms=[]
    )
    profile = briefing.confirm(studio.root, CAMPAIGN, profile, json.dumps(spec), None)
    profile["conflicts"] = []
    studio.save(studio.data, profiles={"cmp": profile}, policies={})
    for job in jobs:
        text = {"title": job["title"], "description": "Ad\n#ad", "hook": ""}
        job.update(
            rules=profile["rules"], brief_id=profile["version"], language="en", prefix="Ad\n#ad", description="Ad\n#ad",
            source_confirmed=True, voice_mixed=True, auto="p", audit={"errors": [], "checks": []}, findings=[],
            copy_review=dict(text, text="ok", verdict={"violations": [], "unsure": [], "met": [], "standalone": True}),
        )  # fmt: skip
    return profile


RULE = {
    "mode": "rule",
    "channel": "channel",
    "daily": 1,
    "gap": 60,
    "start_hour": 0,
    "end_hour": 24,
    "submit": True,
    "confirmed": True,
}


def test_rule_mode_needs_proof_and_respects_limits(release, monkeypatch):
    studio, jobs, upload, _ = release
    studio.unattended = True  # released in code only, see Flow.unattended
    automatic(studio, jobs, monkeypatch)
    with pytest.raises(Problem, match="angenommenen Clip"):
        studio.quick("policy", "cmp", RULE)
    studio.save(
        jobs[2],
        phase="submitted",
        video="old",
        owner="channel",
        requested="public",
        sent=1,
        decision={"state": "accepted"},
    )
    studio.quick("policy", "cmp", RULE)
    assert studio.tick() and studio.tick()
    times = sorted(j["release"]["at"] for j in jobs[:2])
    days = [time.strftime("%j", time.localtime(t)) for t in times]
    assert len(set(days)) == 2, "one clip per day"
    upload.assert_not_called()
    # Changed rules stop the order although it was already scheduled.
    due = min(jobs[:2], key=lambda j: j["release"]["at"])
    studio.data["policies"]["cmp"]["version"] = "older"
    studio.tick(times[0] + 1)
    assert due["release"]["status"] == "held" and "Pflichtregeln" in due["hold"][0]
    upload.assert_not_called()


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"voice_mixed": False}, "Werbehinweis"),
        ({"text": "Nur ein Gewinnspiel"}, "Gewinnspiel"),
        ({"copy_review": {}}, "Textprüfung"),
        (
            {
                "findings": [
                    {"id": "a", "level": "check", "title": "Zahl unsicher", "t": 1}
                ]
            },
            "Zahl unsicher",
        ),
    ],
)
def test_rule_mode_stops_when_unsure(release, monkeypatch, change, reason):
    studio, jobs, _, _ = release
    automatic(studio, jobs, monkeypatch)
    studio.save(
        jobs[2],
        phase="submitted",
        video="old",
        owner="channel",
        requested="public",
        sent=1,
        decision={"state": "accepted"},
    )
    studio.quick("policy", "cmp", dict(RULE, exceptions="Gewinnspiel"))
    assert not studio.auto_holds(jobs[0])
    jobs[0].update(change)
    assert reason.casefold() in studio.auto_holds(jobs[0])[0].casefold()


@pytest.mark.parametrize(
    ("change", "audit", "reason"),
    [
        ({"voice_covers": True, "voice_conflict": [3.2, 4.2]}, {}, "Werbehinweis liegt nicht frei (3.20–4.20 s)"),
        ({}, {"notice": "covered", "notice_at": [6.21, 6.77]}, "Werbehinweis liegt nicht frei (6.21–6.77 s)"),
        ({}, {"notice": "late", "notice_at": [9.6, 10.4]}, "Werbehinweis liegt nicht frei"),
        ({}, {"speech": {"issues": [{"kind": "double", "t": 6.9, "until": 7.7, "text": "over ten"}]}}, "Ton und Untertitel"),
        ({}, {"speech": {"open": "Lokales Sprachmodell nicht verfügbar."}}, "Ton und Untertitel"),
        # A differing small word is a finding for a person, not a reason of its own.
        ({}, {"speech": {"issues": [{"kind": "wording", "t": 1.0, "until": 1.1, "text": "are"}]}}, ""),
    ],
)  # fmt: skip
def test_rule_mode_stops_on_sound_that_is_not_proven(
    release, monkeypatch, change, audit, reason
):
    studio, jobs, _, _ = release
    automatic(studio, jobs, monkeypatch)
    studio.save(
        jobs[2], phase="submitted", video="old", owner="channel", requested="public", sent=1,
        decision={"state": "accepted"},
    )  # fmt: skip
    studio.quick("policy", "cmp", RULE)
    assert not studio.auto_holds(jobs[0])
    jobs[0].update(change, audit=dict(jobs[0].get("audit") or {}, **audit))
    holds = studio.auto_holds(jobs[0])
    assert any(reason in h for h in holds) if reason else not holds


def test_rule_mode_runs_from_folder_to_submission(release, tmp_path, monkeypatch):
    studio, jobs, upload, _ = release
    studio.unattended = True  # released in code only, see Flow.unattended
    automatic(studio, jobs, monkeypatch)
    studio.save(
        jobs[2],
        phase="submitted",
        video="old",
        owner="channel",
        requested="public",
        sent=1,
        decision={"state": "accepted"},
    )
    studio.save(studio.data, jobs=[jobs[2]])
    box = tmp_path / "material"
    box.mkdir()
    source(box, 24)
    (box / "source.mp4").rename(box / "folge.mp4")
    import os

    os.utime(box / "folge.mp4", (1, 1))
    studio.quick("policy", "cmp", dict(RULE, folder=str(box)))
    text = "People build great tools because careful testing always saves them time later on.".split()
    words = [
        {"w": w, "s": i * 1.4 + 2, "e": i * 1.4 + 3, "p": 1.0}
        for i, w in enumerate(text)
    ]
    monkeypatch.setattr(
        media,
        "recognize",
        Mock(return_value={"words": words, "model": "s", "mode": "Sprache"}),
    )
    monkeypatch.setattr(rework, "listen", lambda _: [])
    monkeypatch.setattr(
        disclosure,
        "synthesize",
        lambda p, _: media.ff.ffmpeg("-f", "lavfi", "-i", "sine=f=780:d=0.3", str(p)),
    )
    copy = {
        "titles": ["Testing saves time", "Why test early?", "The quiet habit", "Slow start, fast end", "Time back"],
        "best": 1, "reason": "Passt.", "description": "Why testing pays off.", "hashtags": ["#testing"], "hook": "Testing saves time", "review": "ok",
    }  # fmt: skip
    verdict = {
        "violations": [],
        "unsure": [],
        "met": ["Tag"],
        "standalone": True,
        "summary": "Gut.",
    }

    def model(system, payload, *_args, **_kw):
        if "changes" in system:
            return '{"changes":{}}', "m"
        if system == search.TOPICS:
            return '{"topics":[]}', "m"
        if system == cutlist.PROMPT:
            # Without a rating the clip would wait for a person.
            good = dict(use=True, standalone=True, faithful=True, missing="", opening=4, ending=4, relevance=4, clarity=4,
                        statement=4, duplicate_of="", reason="Vollständig.", grounds=[], segments=[])  # fmt: skip
            return json.dumps({"ratings": [good | {"id": c["id"]} for c in payload["candidates"]]}), "m"  # fmt: skip
        return json.dumps(copy if "Kurzvideo-Redakteur" in system else verdict), "m"

    monkeypatch.setattr(editorial, "inference", model)
    monkeypatch.setattr(
        studio,
        "receipt",
        AsyncMock(
            side_effect=lambda job: studio.save(
                job, receipt="sub_1", review="pending", phase="submitted"
            )
        ),
    )
    assert studio.tick(), "takes the new file"
    job = next(j for j in studio.data["jobs"] if j.get("auto"))
    assert job["phase"] == "preview", (job.get("error"), studio.error)
    assert studio.tick(), "schedules it"
    assert job.get("release"), job.get("hold")
    assert studio.tick(job["release"]["at"] + 1)
    assert job["receipt"] == "sub_1" and not studio.error, studio.error
    assert upload.call_count == 1 and not studio.tick(time.time()), (
        "each file is used once"
    )


# --- campaign choice, proofs and figures ------------------------------------------


def test_campaign_ranking_explains_itself():
    rich = dict(
        CAMPAIGN, id="rich", name="Rich", rate={"value": 900, "currency": "usd"}
    )
    euro = dict(
        CAMPAIGN,
        id="euro",
        name="Euro",
        rate={"value": 300, "currency": "eur"},
    )
    rules = dict(
        briefing.DEFAULT.model_dump(),
        language="en",
        share=40,
        countries=["US"],
        manual=False,
        file_only=False,
    )
    data = {
        "jobs": [], "campaigns": [rich, CAMPAIGN, euro], "channel": {"id": "c"},
        "audience": {"languages": ["en"], "countries": {"US": 5.0}},
        "profiles": {
            "rich": {"rules": rules, "version": "1"},
            "cmp": {"rules": dict(rules, share=0), "version": "1"},
        },
    }  # fmt: skip
    rows = fit.rank(data, True)
    # Currencies are listed separately, an unsuitable campaign always comes last.
    assert [r["id"] for r in rows] == ["euro", "cmp", "rich"]
    row = next(r for r in rows if r["id"] == "rich")
    assert (
        row["state"] == "fail"
        and "Höher vergütet" in row["reasons"][0]
        and "5 %" in " ".join(row["reasons"])
    )
    budget = next(c for c in rows[0]["checks"] if c["label"] == "Restbudget")
    assert budget["state"] == "open" and "Unbekannt" in budget["text"]
    assert rows[0]["estimate"]["n"] == 0


def test_proofs_keep_missing_numbers_open():
    rules = dict(
        briefing.DEFAULT.model_dump(),
        days=30,
        engagement=0.2,
        share=40,
        countries=["US"],
        likes=True,
        approval="Ticket",
    )
    job = dict(
        new_job(CAMPAIGN),
        rules=rules,
        video="v",
        requested="public",
        sent=0,
        phase="uploaded",
    )
    state = lambda j, now=10 * 86400: {
        p["key"]: p["state"] for p in ledger.proofs(j, None, now)
    }  # noqa: E731
    assert state(job) == {
        "submission": "due",
        "likes": "open",
        "days": "later",
        "engagement": "open",
        "share": "open",
        "ticket": "later",
    }
    job.update(
        views=1000,
        likes=1,
        comments=0,
        checked=1,
        visibility="public",
        countries={"US": 50.0},
        proofs={"submission": {"note": "x"}, "engagement": {"note": "x"}},
    )
    now = state(job, 31 * 86400)
    assert (
        now["engagement"] == "fail"
        and now["share"] == "ok"
        and now["days"] == "ok"
        and now["submission"] == "ok"
    )
    assert state(dict(job, visibility="private"))["days"] == "fail"


def test_states_and_figures_stay_separate(release):
    studio, jobs, _, _ = release
    studio.save(
        jobs[0],
        phase="uploaded",
        video="v",
        requested="public",
        visibility="public",
        processing="processed",
        sent=time.time() - 9999,
    )
    status = studio.state()["statuses"][jobs[0]["id"]]
    assert (
        status["publication"][1] == "Öffentlich geprüft"
        and status["submission"][1] == "Frist verstrichen"
    )
    studio.quick("decision", jobs[0]["id"], {"state": "accepted"})
    for _ in range(30):
        studio.quick("effort", jobs[0]["id"], {"seconds": 120})
    assert studio.state()["figures"]["all"]["total"]["per_hour"] == {}
    with pytest.raises(Problem, match="Beleg"):
        studio.quick("payment", jobs[0]["id"], {"state": "credited", "amount": 500})
    studio.quick(
        "payment",
        jobs[0]["id"],
        {"state": "credited", "amount": 500, "note": "Beleg 1"},
    )
    studio.quick("cost", "", {"amount": 100, "currency": "usd", "campaign": "cmp"})
    total = studio.state()["figures"]["all"]["total"]
    assert (
        total["per_hour"] == {"usd": 400}
        and total["minutes_per_clip"] == 60
        and total["decided"] == 1
    )
    # Cleaning up keeps the history of a published clip.
    studio.action(Action(action="discard", job=jobs[0]["id"], approved=True))
    assert (
        jobs[0]["removed"]
        and jobs[0]["payment"]["amount"] == 500
        and len(jobs[0]["events"]) >= 3
    )


def test_documented_provider_answers():
    """Fields as published in the campaign, payout and submission objects."""
    import asyncio
    from types import SimpleNamespace

    from .test_studio import FakeSession

    usd = lambda value: {"currency": "usd", "value": value}  # noqa: E731
    platform = {
        "platform": "youtube",
        "rate": None,
        "max_payout": usd(50000),
        "min_payout": usd(500),
        "min_views": None,
        "country_rates": {
            "groups": [
                {"name": "US & UK", "countries": ["US", "GB"], "rate": usd(400)}
            ],
            "other_countries": usd(50),
            "unknown_country": usd(50),
        },
    }
    item = {
        "id": "cmp_1",
        "name": "A",
        "description": "B",
        "status": "active",
        "type": "cpm",
        "platforms": [platform],
    }
    campaign = asyncio.run(
        accounts.campaigns(FakeSession({"data": [item], "has_more": False}))
    )[0]
    assert campaign["cap"] == usd(50000) and campaign["least"] == usd(500)
    assert fit.effective(campaign, {})[0] == {}
    rate, _ = fit.effective(campaign, {"countries": {"US": 20.0, "DE": 60.0}})
    assert rate == {"value": 120.0, "currency": "usd"}
    assert fit.estimate(campaign, [1000, 1000, 1000], rate)["mid"] == 0
    assert fit.estimate(campaign, [10000] * 3, rate)["mid"] == 1200

    rows = [
        {"status": "paid", "amount": usd(70), "submission": "sub_1"},
        {"status": "pending", "amount": usd(30), "submission": "sub_1"},
        {"status": "paid", "amount": usd(5), "submission": None},
    ]
    booked = {}
    session = FakeSession({"data": rows, "has_more": False})
    assert asyncio.run(accounts.payouts(session, booked))["usd"]["paid"] == 75
    assert booked == {"sub_1": {"paid": 70, "pending": 30, "currency": "usd"}}

    job = {"campaign": {"id": "cmp_1"}, "receipt": "sub_1"}
    answer = {
        "id": "sub_1",
        "object": "submission",
        "campaign": "cmp_1",
        "status": "rejected",
        "deleted": False,
        "flagged": False,
        "review_comment": "Logo fehlt",
    }
    result = asyncio.run(accounts.submission(FakeSession(answer), job))
    assert (
        result["review_reason"] == "Logo fehlt"
        and ledger.decision(result) == "rejected"
    )
    held = asyncio.run(
        accounts.submission(
            FakeSession(dict(answer, status="approved", flagged=True)), job
        )
    )
    assert ledger.decision(held) == "requested"

    error = (
        '{"code":"permission_denied","detail":"Join the campaign first","status":403}'
    )
    refuse = SimpleNamespace(
        call_tool=AsyncMock(
            return_value=SimpleNamespace(
                isError=True, content=[SimpleNamespace(text=error)]
            )
        )
    )
    with pytest.raises(accounts.Refused, match="Join the campaign") as caught:
        asyncio.run(accounts.call(refuse, "create_my_submission", "x"))
    assert caught.value.code == "permission_denied"


@pytest.mark.parametrize(
    ("code", "renewed"), [("permission_denied", True), ("timeout", False)]
)
def test_new_key_only_after_a_final_refusal(release, monkeypatch, code, renewed):
    import asyncio
    from contextlib import asynccontextmanager

    studio, jobs, _, _ = release

    @asynccontextmanager
    async def creator(_):
        yield None

    monkeypatch.setattr(accounts, "creator", creator)
    monkeypatch.setattr(
        accounts, "submission", AsyncMock(side_effect=accounts.Refused("x", code))
    )
    job, key = jobs[0], jobs[0]["key"]
    job["sent"] = time.time()
    with pytest.raises(Problem):
        asyncio.run(studio.receipt(job))
    assert (job["key"] != key) is renewed


def test_zoom_needs_a_face_and_no_hard_cut():
    from . import speaker

    wide = speaker.WIDTH
    # A tiny hit in the empty middle of the table never triggers a zoom.
    assert speaker.focus([(wide // 2, None, 30)], []) is None
    seen = [[0.2 * wide]] * 16 + [[]] * 8
    shots = ((0, 4, 0.2), (4, 6, 0.5))
    assert speaker.verified(shots, seen, []) == ((0, 4, 0.2),)
    assert speaker.verified(shots, seen, [2.0]) == ()
