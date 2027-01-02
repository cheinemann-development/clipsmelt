"""Offline regression and contract tests. No real accounts or uploads."""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from . import accounts, editorial, media
from .app import ORIGIN, Action, Problem, Studio, build, digest, new_job


class FakeSession:
    def __init__(self, *responses):
        self.items = iter(responses)
        self.calls = []

    async def call_tool(self, name, params):
        self.calls.append((name, params))
        return SimpleNamespace(isError=False, structuredContent=next(self.items))


def test_pages_and_currency():
    first = {
        "id": "cmp_1",
        "name": "A",
        "status": "active",
        "platforms": [
            {"platform": "youtube", "rate": {"currency": "usd", "value": 10}}
        ],
        "type": "cpm",
    }
    second = dict(
        first,
        id="cmp_2",
        platforms=[{"platform": "youtube", "rate": {"currency": "usd", "value": 100}}],
    )
    s = FakeSession(
        {
            "data": [first, dict(first, platforms=None), dict(first, status="paused")],
            "has_more": True,
            "next_cursor": "next",
        },
        {"data": [second], "has_more": False},
    )
    result = asyncio.run(accounts.campaigns(s))
    assert [c["id"] for c in result] == ["cmp_2", "cmp_1"]
    assert s.calls[1][1]["cursor"] == "next"
    s = FakeSession(
        {
            "data": [
                {"status": state, "amount": {"currency": "usd", "value": 70}}
                for state in ("reversed", "paid", "pending")
            ],
            "has_more": False,
        }
    )
    assert asyncio.run(accounts.payouts(s)) == {"usd": {"paid": 70, "pending": 70}}


def test_receipt_must_match():
    valid = {
        "id": "sub_abc",
        "object": "submission",
        "campaign": "cmp_x",
        "status": "pending",
    }
    s = FakeSession(
        {}, dict(valid, campaign="cmp_y"), valid, dict(valid, status="approved")
    )
    job = {
        "url": "https://www.youtube.com/shorts/abcdefghijk",
        "campaign": {"id": "cmp_x"},
        "key": "fixed",
    }
    for _ in range(2):
        with pytest.raises(Problem):
            asyncio.run(accounts.submission(s, job))
    job.update(asyncio.run(accounts.submission(s, job)))
    assert job["receipt"] == "sub_abc"
    assert asyncio.run(accounts.submission(s, job))["review"] == "approved"
    assert s.calls[0] == s.calls[1] == s.calls[2]
    assert s.calls[3][0] == "get_my_submission"


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    s = Studio(tmp_path)
    j = new_job({"id": "cmp_a", "name": "Pilot"})
    path = tmp_path / j["id"] / "clip.mp4"
    path.parent.mkdir()
    path.write_bytes(b"fixture")
    j.update(
        phase="preview",
        fingerprint=digest(path),
        rights=True,
        description="Werbung\n#tag",
    )
    s.save(s.data, jobs=[j], channel={"id": "channel"})
    a = Action(
        action="upload",
        job=j["id"],
        visibility="public",
        approved=True,
        title="Test",
        description=j["description"],
        submit=True,
        channel="channel",
        fingerprint=j["fingerprint"],
    )
    monkeypatch.setattr(s, "current", AsyncMock())
    monkeypatch.setattr(accounts, "youtube", Mock())
    monkeypatch.setattr(accounts, "channel", Mock(return_value={"id": "channel"}))
    monkeypatch.setattr(accounts, "upload", Mock(return_value="abcdefghijk"))
    monkeypatch.setattr(
        accounts,
        "details",
        Mock(
            side_effect=lambda *_: {
                "visibility": "public",
                "processing": "processed",
                "channel": "channel",
                "paid": True,
            }
        ),
    )
    monkeypatch.setattr(s, "receipt", AsyncMock())
    return s, j, a


@pytest.mark.parametrize(
    "change",
    [
        {"approved": False},
        {"channel": "other"},
        {"fingerprint": "changed"},
        {"visibility": "private"},
        {"description": "missing"},
    ],
)
def test_preconditions(prepared, change):
    s, _, a = prepared
    with pytest.raises(Problem):
        s.action(a.model_copy(update=change))
    accounts.upload.assert_not_called()


def test_upload_once(prepared):
    s, _j, a = prepared
    s.action(a)
    s.receipt.assert_awaited_once()
    assert Studio(s.root).data["jobs"][0]["url"].endswith("abcdefghijk")
    with pytest.raises(Problem):
        s.action(a)
    accounts.upload.assert_called_once()
    assert accounts.upload.call_args.kwargs["sponsored"] is True


def test_no_submit_when_youtube_overrides(prepared):
    s, j, a = prepared
    accounts.details.side_effect = lambda *_: {
        "visibility": "private",
        "processing": "processed",
        "channel": "channel",
        "paid": True,
    }
    with pytest.raises(Problem):
        s.action(a)
    s.receipt.assert_not_called()
    assert j["phase"] == "uploaded"


def test_ambiguous_network_failure(prepared):
    s, j, a = prepared
    accounts.upload.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        s.action(a)
    assert j["phase"] == "uncertain"
    with pytest.raises(Problem):
        s.action(a)
    accounts.upload.assert_called_once()
    assert accounts.upload.call_args.kwargs["sponsored"] is True


def test_local_ranker():
    words = [{"w": "Einstieg?", "s": 0, "e": 1}, {"w": "Ende.", "s": 3, "e": 4}]
    assert media.moments(words, [], 5, 3, 5, "")[0]["text"] == "Einstieg? Ende."
    with pytest.raises(Problem):
        media.moments(words, [], 5, 3, 5, "Einstieg")
    with pytest.raises(Problem):
        editorial.inference("", {}, "m", url="http://example.org/v1")


@pytest.mark.parametrize("paid", [True, False])
def test_local_http_and_real_render(tmp_path, monkeypatch, paid):
    monkeypatch.setenv("RENDER_PRESET", "ultrafast")
    monkeypatch.delenv("STUDIO_AI", raising=False)
    media.fixture(tmp_path)
    media.ff.ffmpeg("-f", "lavfi", "-i", "sine=duration=1", str(tmp_path / "voice.wav"))
    with TestClient(build(tmp_path), base_url=ORIGIN) as c:
        assert c.get("/vue.js").status_code == 200
        assert c.get("/state", headers={"Host": "example.org"}).status_code == 403
        assert c.post("/action", json={"action": "demo"}).status_code == 403
        headers = {"Origin": ORIGIN, "X-Studio": c.get("/state").json()["token"]}
        files = {
            "source": ("user.mp4", (tmp_path / "source.mp4").read_bytes()),
            "sub": ("sub.srt", (tmp_path / "captions.srt").read_bytes()),
        }
        fields = {
            "campaign": "local",
            "rights": "true",
            "low": "4",
            "high": "6",
            "language": "de",
        }
        files["voice"] = ("disclosure.wav", (tmp_path / "voice.wav").read_bytes())
        if paid:
            c.app.state.studio.save(
                c.app.state.studio.data,
                campaigns=[{"id": "cmp_voice", "name": "Voice"}],
            )
            fields["campaign"] = "cmp_voice"
        else:
            assert (
                c.post("/render", headers=headers, data=fields, files=files).status_code
                == 400
            )
            del files["voice"]
        r = c.post("/render", headers=headers, data=fields, files=files)
        assert r.status_code == 202, r.text
        for _ in range(600):
            state = c.get("/state").json()
            if not state["busy"]:
                break
            time.sleep(0.1)
        j = state["jobs"][0]
        assert j["phase"] == "preview", state
        assert "Grüße" in j["text"]
        assert j["description"] == ("Werbung · #Ad" if paid else "")
        subs = (tmp_path / j["id"] / "captions.ass").read_text(encoding="utf-8")
        assert ("Werbung" in subs) is paid
        r = c.get("/video/" + j["id"], headers={"Range": "bytes=0-31"})
        assert r.status_code == 206 and len(r.content) == 32
        assert not (tmp_path / j["id"] / "source.mp4").exists()


@pytest.mark.parametrize("sponsored", [True, False])
def test_upload_contract(tmp_path, sponsored):
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"fixture")
    service = Mock()
    insert = service.videos.return_value.insert
    insert.return_value.next_chunk.side_effect = [
        (None, None),
        (None, {"id": "abcdefghijk"}),
    ]
    assert (
        accounts.upload(
            service, source, "Titel", "Werbung", "private", True, sponsored=sponsored
        )
        == "abcdefghijk"
    )
    args = insert.call_args.kwargs
    assert "paidProductPlacementDetails" in args["part"]
    assert (
        args["body"]["paidProductPlacementDetails"]["hasPaidProductPlacement"]
        is sponsored
    )
    assert args["body"]["status"]["privacyStatus"] == "private"
    assert args["body"]["status"]["containsSyntheticMedia"]
    assert not args["notifySubscribers"]


def test_reject_expired(prepared):
    s, j, a = prepared
    s.action(a)
    s.receipt.reset_mock()
    j["sent"] = time.time() - 1801
    with pytest.raises(Problem):
        s.action(Action(action="submit", approved=True, job=j["id"]))
    s.receipt.assert_not_called()


def test_permissions_on_second_page():
    s = Mock()
    s.list_tools = AsyncMock(
        side_effect=[
            SimpleNamespace(tools=[], nextCursor="second"),
            SimpleNamespace(
                tools=[SimpleNamespace(name="create_my_submission")], nextCursor=None
            ),
        ]
    )
    assert asyncio.run(accounts.available(s)) == {"create_my_submission"}


def test_ai_local_only(monkeypatch):
    client = Mock()
    monkeypatch.setattr(editorial.httpx, "Client", lambda **kw: client)
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    monkeypatch.setenv("STUDIO_MODEL", "local-test")
    client.post.return_value.raise_for_status.return_value.json.return_value = {
        "choices": [{"message": {"content": "2"}}]
    }
    answer = editorial.inference("", {"text": "A"}, url="http://127.0.0.1:1234/v1")
    assert answer == ("2", "local-test")
    assert client.post.call_args.args[0] == "http://127.0.0.1:1234/v1/chat/completions"


def test_own_clip_ad_flag_and_legacy_guard(prepared):
    s, j, a = prepared
    j.update(campaign={"id": "local"}, description="", prefix="")
    a = a.model_copy(
        update={"description": "", "submit": False, "visibility": "private"}
    )
    with pytest.raises(Problem, match="Alte Vorschau"):
        s.action(a)
    j.update(base_hash=j["fingerprint"])
    s.action(a)
    assert accounts.upload.call_args.kwargs["sponsored"] is False
    s.receipt.assert_not_called()
