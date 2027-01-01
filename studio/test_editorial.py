"""Offline local inference, preview, storage and channel measurement contracts."""

import itertools
import json
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from . import accounts, editorial, media
from .accounts import Problem
from .app import LOCAL, ORIGIN, Action, Studio, build, digest, new_job

COPY = {
    "titles": [
        "Ein Test",
        "Läuft es?",
        "Was passiert beim Test",
        "Test ohne Upload",
        "Der letzte Test",
    ],
    "best": 2,
    "reason": "Greift die Frage aus dem Clip auf.",
    "description": "So läuft der Test.",
    "hashtags": ["#Test", "#Video"],
    "hook": "Läuft es schon?",
    "review": "Pflichttext vorhanden. Ton prüfen.",
}


def ready(campaign=LOCAL):
    job = new_job(campaign)
    job.update(text="Läuft der Test?", duration=5, prefix="", tags="#Test")
    return job


def test_magnitude_protocol(monkeypatch):
    for key in ("STUDIO_MODEL", "STUDIO_AI"):
        monkeypatch.delenv(key, raising=False)
    calls = []

    def respond(request):
        calls.append(str(request.url))
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "embedding"},
                        {"id": "other"},
                        {"id": "Muse Glimmer"},
                    ]
                },
            )
        data = json.loads(request.content)
        assert data["model"] == "Muse Glimmer"
        user = json.loads(data["messages"][1]["content"])
        assert user["own_video"] and user["brief"] == ""
        assert len(user["statistics"]) == 1
        assert "key" not in user
        answer = "invalid" if len(calls) == 2 else json.dumps(COPY)
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}}]})

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    result = editorial.generate(
        ready(),
        [{"count": 3, "median": 30, "style": "Frage"}, {"count": 2, "style": "Direkt"}],
        "",
    )
    assert result["title"] == "Läuft es?"
    assert result["description"].count("#Test") == 1
    assert "Werbung" not in result["description"]
    assert (
        calls
        == [editorial.MAGNITUDE + "/models"]
        + [editorial.MAGNITUDE + "/chat/completions"] * 2
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org",
        "http://127.0.0.1@other",
        "http://localhost.example/v1",
        "http://127.0.0.1:10100?url=other",
    ],
)
def test_only_loopback(url):
    with pytest.raises(Problem):
        editorial.inference("test", {}, url=url)


@pytest.mark.parametrize(
    "change",
    [
        {"best": 0},
        {"titles": ["dup"] * 5},
        {"description": "Werbung · #Ad"},
        {"hook": "{bad}"},
        {"hashtags": ["<bad>"]},
    ],
)
def test_bad_proposals_are_rejected(monkeypatch, change):
    monkeypatch.setattr(
        editorial,
        "inference",
        Mock(return_value=(json.dumps(dict(COPY, **change)), "model")),
    )
    with pytest.raises(Problem, match="KI-Antwort"):
        editorial.local(editorial.generate, ready(), [], "")


def test_review_changes(monkeypatch):
    job = ready({"id": "cmp_one", "brief": "Nenne #Test"})
    job["prefix"] = "Werbung · #Ad\n#Test"
    call = Mock(side_effect=[(json.dumps(COPY), "local"), ("Ton prüfen.", "local")])
    monkeypatch.setattr(editorial, "inference", call)
    proposal = editorial.generate(job, [], "")
    assert proposal["description"].startswith(job["prefix"] + "\n")
    assert proposal["description"].count("#Test") == 1
    job["hook"] = "Andere Frage"
    refresh = editorial.check(job, "Neu", "Text", "")
    assert call.call_args.args[1]["hook"] == "Andere Frage"
    assert refresh["title"] == "Neu" and refresh["text"] == "Ton prüfen."


def test_storage_and_hook_export(tmp_path, monkeypatch):
    app = build(tmp_path / "data")
    studio = app.state.studio
    output = tmp_path / "Videos ä"
    studio.action(Action(action="storage", directory=str(output)))
    job = ready()
    folder = studio.allocate(job)
    assert folder.parent == output
    path = folder / "clip.mp4"
    path.write_bytes(b"base")
    job.update(
        phase="preview", fingerprint=digest(path), base_hash=digest(path), hook=""
    )
    studio.save(studio.data, jobs=[job])
    assert Studio(studio.root).folder(job) == folder
    with pytest.raises(Problem):
        studio.set_storage(str(folder / "nested"))
    with pytest.raises(Problem):
        studio.set_storage("relative")
    studio.set_storage("")
    assert studio.folder(job) == folder
    assert studio.folder(ready()).parent == studio.root

    def output_clip(directory, text, *_):
        edited = directory / "opening-0123456789abcdef0123456789abcdef.mp4"
        edited.write_bytes(text.encode())
        return edited.name

    monkeypatch.setattr(media, "opening", output_clip)
    action = Action(action="hook", job=job["id"], hook="Test", fingerprint=digest(path))
    studio.action(action)
    with pytest.raises(Problem, match="geändert"):
        studio.action(action)
    with TestClient(app, base_url=ORIGIN) as c:
        assert c.get("/video/" + job["id"]).content == b"Test"
    assert path.read_bytes() == b"base"
    studio.action(Action(action="discard", job=job["id"], approved=True))
    assert not folder.exists() and output.exists()


def test_selection_and_timing():
    assert media.batch_count(0, 599, 15) == 9
    assert media.batch_count(0, 1200, 15) == 10
    assert media.batch_count(10, 36, 15) == 2
    candidates = [
        {"start": s, "end": e, "score": sc}
        for s, e, sc in [(0, 5, 1), (3, 7, 9), (5, 10, 1)]
    ]
    assert media.non_overlapping(candidates, 2) == [candidates[0], candidates[2]]
    words = [{"w": "Satz.", "s": i + 0.15, "e": i + 0.9} for i in range(600)]
    clips = media.moments(words, [], 600, 15, 45, "", 10)
    assert len(clips) == 10
    assert all(a["end"] <= b["start"] for a, b in itertools.pairwise(clips))


def test_partial_batch_and_offline_ai(tmp_path, monkeypatch):
    studio = Studio(tmp_path)
    job = ready()
    job.update(count=3, use_ai=True)
    folder = studio.allocate(job)
    (folder / "source.mp4").write_bytes(b"one")
    once = Mock(return_value=(None, None, [1, 2, 3], "batch"))
    monkeypatch.setattr(media, "prepare", once)

    def render(source, target, job, info, transcript, clip, ranker):
        assert (source / "source.mp4").read_bytes() == b"one"
        if clip == 2:
            raise OSError("private")
        (target / "clip.mp4").write_bytes(bytes([clip]))
        return {"text": "Test", "duration": 5, "prefix": ""}

    monkeypatch.setattr(media, "render_clip", render)
    offline = Mock(side_effect=httpx.ConnectError("private"))
    monkeypatch.setattr(editorial, "inference", offline)
    with pytest.raises(Problem, match="1 von 3"):
        studio.render(job)
    once.assert_called_once()
    offline.assert_called_once()
    jobs = studio.data["jobs"]
    assert [j["phase"] for j in jobs] == ["preview", "failed", "preview"]
    assert len({j["key"] for j in jobs}) == 3
    assert "private" not in jobs[1]["error"]
    assert "Magnitude" in jobs[0]["ai_error"]
    # The source stays until the failed clip was repeated. Finished clips are kept.
    assert (folder / "source.mp4").exists() and jobs[1]["resumable"]
    monkeypatch.setattr(
        media,
        "render_clip",
        lambda src, target, *_: (
            (target / "clip.mp4").write_bytes(b"again")
            and {"text": "Test", "duration": 5, "prefix": ""}
        ),
    )
    first = jobs[0]["fingerprint"]
    studio.action(Action(action="resume", job=jobs[1]["id"]))
    step = studio.next_step(0)
    step[0](*step[1:])
    once.assert_called_once()
    assert [j["phase"] for j in studio.data["jobs"]] == ["preview"] * 3
    assert jobs[0]["fingerprint"] == first
    assert not (folder / "source.mp4").exists()


def test_measurement_by_channel_and_style():
    jobs = []
    for views in (30, 50, 9000):
        job = {
            "owner": "A",
            "sent": 0,
            "requested": "public",
            "title": COPY["titles"][1],
            "draft": COPY,
        }
        stats = {"actual_title": job["title"], "views": views, "visibility": "public"}
        assert "sample" not in editorial.metrics(job, stats.copy(), 100)
        assert "sample" not in editorial.metrics(job, stats.copy(), 2 * editorial.DAY)
        assert "sample" not in editorial.metrics(
            job, dict(stats, actual_title="Changed"), editorial.DAY
        )
        assert "sample" not in editorial.metrics(
            job, dict(stats, visibility="private"), editorial.DAY
        )
        job.update(editorial.metrics(job, stats.copy(), editorial.DAY))
        assert "sample" not in editorial.metrics(
            job, dict(stats, views=20000), editorial.DAY + 1
        )
        jobs.append(job)
    assert editorial.feedback(jobs, "B") == []
    assert editorial.feedback(jobs, "A") == [
        {"style": "Frage", "count": 3, "median": 50}
    ]


def test_public_metrics_only_for_selected_channel(tmp_path, monkeypatch):
    studio = Studio(tmp_path)
    base = {"requested": "public", "owner": "A", "title": "Test", "sent": 0}
    jobs = [
        dict(base, id="1", video="one"),
        dict(base, id="2", video="two", requested="private"),
        dict(base, id="3", owner="B", video="three"),
    ]
    studio.save(studio.data, channel={"id": "A"}, jobs=jobs)
    monkeypatch.setattr(accounts, "youtube", Mock(return_value="local"))
    monkeypatch.setattr(accounts, "channel", Mock(return_value={"id": "A"}))
    lookup = Mock(
        return_value=[("one", {"views": 123, "channel": "A", "visibility": "public"})]
    )
    monkeypatch.setattr(accounts, "video_stats", lookup)
    studio.action(Action(action="metrics"))
    lookup.assert_called_once_with("local", ["one"])
    assert jobs[0]["views"] == 123 and "views" not in jobs[1]


def test_batch_export_only_ready_files(tmp_path):
    studio = Studio(tmp_path / "data")
    jobs = [ready() for _ in range(3)]
    for n, job in enumerate(jobs, 1):
        studio.allocate(job)
        job.update(batch="abc", position=n)
        if n != 2:
            file = studio.video_path(job)
            file.write_bytes(bytes([n]))
            job.update(fingerprint=digest(file))
    studio.save(studio.data, jobs=jobs)
    output = tmp_path / "exports"
    studio.set_storage(str(output))
    studio.action(Action(action="export_batch", job=jobs[0]["id"]))
    target = next(output.iterdir())
    assert (target / "Clip-01.mp4").read_bytes() == bytes([1])
    assert (target / "Clip-03.mp4").read_bytes() == bytes([3])
    assert not (target / "Clip-02.mp4").exists()
    assert studio.video_path(jobs[0]).exists()
    studio.video_path(jobs[0]).write_bytes(b"changed")
    with pytest.raises(Problem, match="verändert"):
        studio.export_batch(jobs[0])
    assert list(output.iterdir()) == [target]


def test_cleanup_rechecks_folders_and_keeps_history(tmp_path):
    studio = Studio(tmp_path)
    missing, restored, offline, uploaded = [ready() for _ in range(4)]
    for job in [missing, restored, offline, uploaded]:
        job.update(phase="preview")
    offline["directory"] = str(tmp_path / "disconnected")
    uploaded.update(
        phase="submitted", receipt="sub_123", video="abcdefghijk", fingerprint="abc"
    )
    studio.save(studio.data, jobs=[missing, restored, offline, uploaded])
    studio.action(Action(action="scan"))
    assert studio.scan_result == {
        "ids": [missing["id"], restored["id"], uploaded["id"]],
        "offline": 1,
    }
    studio.allocate(restored)
    clean = Action(action="cleanup", ids=studio.scan_result["ids"])
    with pytest.raises(Problem):
        studio.action(clean)
    studio.action(clean.model_copy(update={"approved": True}))
    assert Studio(tmp_path).data["jobs"] == [restored, offline, uploaded]
    assert uploaded["removed"] and uploaded["receipt"] == "sub_123"
    assert studio.folder(restored).exists()
    assert studio.scan_result == {"ids": [], "offline": 1}


def test_discard_batch_preserves_user_files(tmp_path):
    studio = Studio(tmp_path)
    jobs = [ready() for _ in range(4)]
    for j in jobs:
        j.update(batch="t", phase="preview")
    jobs[-1]["batch"] = "other"
    for j in jobs[1:]:
        studio.allocate(j)
        studio.video_path(j).write_bytes(b"mp4")
    keep = studio.folder(jobs[2]) / "Meine Kopie.mp4"
    keep.write_bytes(b"saved")
    studio.save(studio.data, jobs=list(jobs))
    studio.action(Action(action="discard_batch", job=jobs[0]["id"], approved=True))
    assert studio.data["jobs"] == jobs[3:]
    assert studio.video_path(jobs[3]).exists()
    assert keep.read_bytes() == b"saved"
    assert not studio.folder(jobs[1]).exists()
