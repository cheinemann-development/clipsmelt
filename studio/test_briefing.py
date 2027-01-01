"""Campaign rules, timecodes and video checks with local fixtures only."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from . import accounts, briefing, editorial, media
from .app import ORIGIN, Action, Problem, Studio, build, new_job

CAMPAIGN = {"id": "test", "name": "Example"}
PODCAST = {"id": "example", "name": "Higgsfield 20VC"}


def image(alpha=255):
    pixels = np.full((60, 180, 4), (255, 0, 255, alpha), np.uint8)
    return cv2.imencode(".png", pixels)[1].tobytes()


def edit(profile):
    return {k: profile[k] for k in ("rules", "ranges", "offset")}


def test_markdown_and_fallback(monkeypatch, tmp_path):
    mock = Mock(side_effect=Problem("offline"))
    monkeypatch.setattr(editorial, "inference", mock)
    doc = "**@HiggsfieldAI @20VC**\n| Topic | 59:30&ndash;1:00:15 + 1:00:18—1:01:00 | Context |\nNext 30:05 - 30:10"
    profile = briefing.proposal(PODCAST, doc.encode(), "local")
    assert profile["warning"] and profile["is_20vc"]
    assert len(profile["ranges"]) == 3
    assert "Mehrteilige" in profile["ranges"][0]["note"]
    assert not any(c["selected"] for c in profile["ranges"])
    assert profile["rules"]["language"] == "en" and profile["rules"]["manual"]
    e = edit(profile)
    with pytest.raises(Problem, match="Original-PNG"):
        briefing.confirm(tmp_path, PODCAST, profile, json.dumps(e), None)
    e["ranges"][0]["selected"] = True
    e["offset"] = 1.25
    active = briefing.confirm(tmp_path, PODCAST, profile, json.dumps(e), image())
    assert briefing.plan(briefing.Edit(**e))[0]["end"] == 3616.25
    j = new_job(PODCAST)
    j.update(language="en", low=30, high=60, tags=" ".join(briefing.HANDLES))
    with pytest.raises(Problem, match="importieren"):
        briefing.attach(j, None, "", "", True)
    with pytest.raises(Problem, match="Originaldatei"):
        briefing.attach(
            dict(j, source_id="123456789ab"), active, active["id"], "", True
        )
    with pytest.raises(Problem, match="geändert"):
        briefing.attach(j, active, "stale", "", True)
    briefing.attach(j, active, active["id"], json.dumps(e["ranges"]), True)
    assert j["count"] == 1 and j["cuts"][0]["start"] == 3571.25
    e["ranges"][2]["selected"] = True
    with pytest.raises(Problem, match="Länge"):
        briefing.plan(briefing.Edit(**e))
    assert (
        briefing.confirm(tmp_path, PODCAST, active, json.dumps(e), None)["version"]
        == active["version"]
    )
    e["rules"]["manual"] = False
    with pytest.raises(Problem, match="20VC"):
        briefing.confirm(tmp_path, PODCAST, active, json.dumps(e), None)


@pytest.mark.parametrize(
    "value", ["00:60", "1:60:09", "-1:00", "00:12.5", "3", "00:00:00:01"]
)
def test_bad_clock(value):
    with pytest.raises(Problem):
        briefing.seconds(value)


def test_cut_validation(monkeypatch, tmp_path):
    row = briefing.timecodes("A 00:01 to 00:05")[0]
    row["selected"] = True
    for rows in [[], [row] * 11, [row, row]]:
        with pytest.raises(Problem):
            briefing.plan(briefing.Edit(rules=briefing.DEFAULT, ranges=rows, offset=0))
    cuts = briefing.plan(briefing.Edit(rules=briefing.DEFAULT, ranges=[row], offset=0))
    words = [
        {"s": 0, "e": 1, "w": "Before"},
        {"s": 2, "e": 4, "w": "Inside"},
        {"s": 5, "e": 6, "w": "After"},
    ]
    assert briefing.timed_clips(cuts, words, "")[0]["text"] == "Inside"
    for tokens, deny in [(words, "inside"), ([], "")]:
        with pytest.raises(Problem):
            briefing.timed_clips(cuts, tokens, deny)
    monkeypatch.setattr(
        media.ff,
        "probe",
        lambda _: SimpleNamespace(width=10, height=10, duration=4, has_audio=True),
    )
    with pytest.raises(Problem, match="Videoende"):
        media.prepare(tmp_path, dict(new_job(CAMPAIGN), cuts=cuts), lambda _: None)
    for png in [image(0), b"not an image"]:
        with pytest.raises(Problem):
            briefing.normalize_logo(png)


def test_import_and_profile_http(monkeypatch, tmp_path):
    obj = briefing.DEFAULT.model_dump()
    obj.update(watermark=True, tags=["#Tag"], low=3, high=6)
    model = Mock(return_value=(json.dumps(obj), "local"))
    monkeypatch.setattr(editorial, "inference", model)
    with TestClient(build(tmp_path), base_url=ORIGIN) as c:
        s = c.app.state.studio
        s.data["campaigns"] = [CAMPAIGN]
        monkeypatch.setattr(s, "start", lambda fn, *args: s.worker(fn, args))
        c.headers.update({"Origin": ORIGIN, "X-Studio": s.token})
        data = {"campaign": "test"}
        assert (
            c.post(
                "/briefing", data=data, files={"brief": ("a.exe", b"data")}
            ).status_code
            == 400
        )
        raw = b"Test 00:00-00:04"
        assert (
            c.post(
                "/briefing", data=data, files={"brief": ("test.md", raw)}
            ).status_code
            == 202
        )
        proposal = c.get("/state").json()["proposal"]
        assert model.call_args.args[1]["briefing"] == raw.decode()
        assert proposal["model"] == "local" and proposal["rules"] == obj
        fields = dict(
            data,
            revision=proposal["id"],
            data=json.dumps(edit(proposal)),
            confirmed=True,
        )
        assert c.post("/profile", data=fields).status_code == 400
        assert c.post(
            "/profile", data=fields, files={"logo": ("logo.png", image())}
        ).is_success
        assert c.post("/profile", data=fields).status_code == 409
        profile = Studio(tmp_path).data["profiles"]["test"]
        fields = dict(
            data,
            brief_id=profile["id"],
            low=3,
            high=6,
            rights=True,
            language="auto",
            original=True,
            tags="#Tag",
            source_id="abcdefghijk",
        )
        assert c.post("/render", data=fields).status_code == 400
        assert not s.data["jobs"]


def test_watermark_and_preflight(tmp_path, monkeypatch):
    monkeypatch.setenv("RENDER_PRESET", "ultrafast")
    obj = briefing.DEFAULT.model_dump()
    obj.update(watermark=True, tags=["#Tag"], low=3, high=6, hook=True, language="de")
    monkeypatch.setattr(
        editorial, "inference", Mock(return_value=(json.dumps(obj), "local"))
    )
    proposal = briefing.proposal(CAMPAIGN, b"Sample 00:01-00:05", "")
    proposal["ranges"][0]["selected"] = True
    profile = briefing.confirm(
        tmp_path, CAMPAIGN, proposal, json.dumps(edit(proposal)), image()
    )
    s = Studio(tmp_path)
    s.data.update(profiles={"test": profile}, channel={"id": "test"})
    j = new_job(CAMPAIGN)
    j.update(rights=True, tags="#Tag")
    briefing.attach(j, profile, profile["id"], json.dumps(profile["ranges"]), True)
    folder = s.allocate(j)
    media.fixture(folder)
    s.render(j)
    assert j["phase"] == "preview" and j["start"] == 1 and j["cut"]["label"] == "Sample"
    assert (
        j["rendered_logo"] == profile["logo"] and not (folder / "campaign.png").exists()
    )
    assert "Einstieg fehlt." in s.state()["checks"][j["id"]]
    s.change_hook(j, "Ein neuer Einstieg")
    assert not s.state()["checks"][j["id"]]
    video = cv2.VideoCapture(str(s.video_path(j)))
    try:
        for index in (0, 60, int(video.get(cv2.CAP_PROP_FRAME_COUNT)) - 1):
            video.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = video.read()
            assert ok
            b, g, r = frame[250:290, 480:600].mean(axis=(0, 1))
            assert b > 220 and g < 30 and r > 220
    finally:
        video.release()
    a = Action(
        action="upload",
        job=j["id"],
        title="Sample",
        description=j["description"],
        approved=True,
        channel="test",
        fingerprint=j["fingerprint"],
        verified=True,
        spoken=True,
    )
    monkeypatch.setattr(accounts, "youtube", Mock())
    monkeypatch.setattr(accounts, "channel", Mock(return_value={"id": "test"}))
    monkeypatch.setattr(accounts, "upload", Mock(return_value="abcdefghijk"))
    monkeypatch.setattr(s, "inspect", Mock())
    monkeypatch.setattr(
        editorial, "inference", Mock(return_value=("Hinweise zum Inhalt", "local"))
    )
    with pytest.raises(Problem, match="Textprüfung"):
        s.publish(j, a)
    with pytest.raises(Problem, match="Textprüfung"):
        s.publish(j, a.model_copy(update={"title": "New"}))
    a.title = "New"
    # Unsure observations need a person, they cannot be skipped silently.
    with pytest.raises(Problem, match="Satz endet"):
        s.publish(j, a)
    for item in j["findings"]:
        s.quick("seen", j["id"], {"finding": item["id"]})
    for changed in [
        {"verified": False},
        {"spoken": False},
        {"submit": True},
        {"description": "No tag"},
    ]:
        with pytest.raises(Problem):
            s.publish(j, a.model_copy(update=changed))
    for changes in [
        {"rendered_logo": ""},
        {"brief_id": "old"},
        {"language": "en"},
        {"source_confirmed": False},
        {"duration": 61},
    ]:
        with pytest.raises(Problem):
            s.publish(dict(j, **changes), a)
    with pytest.raises(Problem):
        s.submit(None, dict(j, requested="public"))
    accounts.youtube.assert_not_called()
    accounts.upload.assert_not_called()
    s.publish(j, a)
    accounts.upload.assert_called_once()


@pytest.mark.parametrize(
    ("stage", "expected"),
    [
        ("list", "Modellliste nach 30 s"),
        ("model", "seit 600 s"),
        ("connect", "Verbindung zur lokalen KI"),
    ],
)
def test_timeout_stages(monkeypatch, tmp_path, stage, expected):
    for key in ("STUDIO_AI", "STUDIO_MODEL"):
        monkeypatch.delenv(key, raising=False)
    s = Studio(tmp_path)
    calls = []

    def respond(request):
        state = s.state()
        assert state["brief_elapsed"] >= 0
        calls.append(request.method)
        if request.method == "GET":
            assert request.extensions["timeout"]["read"] == 30
            assert state["busy"] == "Modellliste abrufen"
            if stage == "list":
                raise httpx.ReadTimeout("private details")
            return httpx.Response(200, json={"data": [{"id": "local"}]})
        assert "Regeln auslesen" in state["busy"]
        assert request.extensions["timeout"]["read"] == 600
        assert request.extensions["timeout"]["connect"] == 5
        if stage == "connect":
            raise httpx.ConnectTimeout("private details")
        raise httpx.ReadTimeout("private details")

    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    s.worker(s.import_brief, (PODCAST, b"@HiggsfieldAI @20VC\nTopic 01:00-01:40"))
    assert not s.busy and not s.error and s.state()["brief_elapsed"] is None
    assert calls == (["GET"] if stage == "list" else ["GET", "POST"])
    profile = s.proposal
    assert (
        expected in profile["warning"] and "private details" not in profile["warning"]
    )
    assert profile["rules"]["watermark"] and len(profile["ranges"]) == 1
    assert profile["elapsed"] >= 0 and not profile["model"]


def test_import_without_model_and_compact_retry(monkeypatch):
    raw = b"@HiggsfieldAI @20VC\n| Topic | 01:00-01:40 | Details |\n| --- | --- | --- |\nUse English."
    model = Mock(return_value=(briefing.DEFAULT.model_dump_json(), "test"))
    monkeypatch.setattr(editorial, "inference", model)
    offline = briefing.proposal(PODCAST, raw, "", use_ai=False)
    model.assert_not_called()
    assert "20VC-Regeln" in offline["warning"] and offline["rules"]["low"] == 30
    online = briefing.proposal(PODCAST, raw, "")
    assert (
        online["ranges"] == offline["ranges"]
        and online["ranges"][0]["note"] == "Details"
    )
    assert online["model"] == "test" and not online["warning"]
    assert model.call_args.args[1]["briefing"] == "@HiggsfieldAI @20VC\nUse English."
    assert "Details" in briefing.rule_text(raw.decode(), False)
