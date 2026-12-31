"""Offline regression tests for fast speech and mixed source material."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from . import media
from .app import LOCAL, ORIGIN, build, new_job


def test_fast_tokens_do_not_disappear():
    rows = [
        {"w": "Das", "s": 0.0, "e": 0.19},
        {"w": "ist", "s": 0.19, "e": 0.19},
        {"w": "ein", "s": 0.19, "e": 0.19},
        {"w": "Test.", "s": 0.19, "e": 0.55},
        {"w": "Okay", "s": 0.55, "e": 0.55},
        {"w": "Ende", "s": 3.0, "e": 3.4},
        {"w": "!", "s": 3.4, "e": 3.4},
    ]
    timed = media.repair_timing(rows, 3.4)
    assert [w["w"] for w in timed] == [w["w"] for w in rows]
    assert all(0 <= w["s"] < w["e"] <= 3.4 for w in timed)
    assert timed[4]["e"] < 1 and timed[5]["s"] == 3.0
    assert rows[1]["s"] == rows[1]["e"]


def test_selection_does_not_burn_adjacent_words():
    words = [
        {"w": text, "s": i * 0.5, "e": (i + 1) * 0.5}
        for i, text in enumerate(["Vorher.", "Jetzt", "geht", "es", "los.", "Danach"])
    ]
    clip = media.moments(words, [], 3, 2, 2.4, "Vorher")[0]
    assert clip["start"] < 0.5 and clip["end"] > 2.5
    assert (
        " ".join(w["w"] for w in clip["words"]) == clip["text"] == "Jetzt geht es los."
    )


@pytest.mark.parametrize(
    ("vocal", "mode"), [(False, "Rap · Mix"), (True, "Rap · Gesangsspur")]
)
def test_rap_uses_selected_audio_for_recognition_only(
    tmp_path, monkeypatch, vocal, mode
):
    job = new_job(LOCAL)
    job["profile"] = "rap"
    if vocal:
        (tmp_path / "vocals.wav").touch()
    monkeypatch.setattr(
        media.ff, "probe", lambda _: SimpleNamespace(duration=6, has_audio=True)
    )
    fake = Mock(return_value={"words": [], "model": "medium"})
    monkeypatch.setattr(media.transcribe, "transcribe", fake)
    result = media.recognize(tmp_path, job, 6, lambda *_: None)
    assert result["mode"] == mode
    assert fake.call_args.args[0] == tmp_path / (
        "vocals.wav" if vocal else "source.mp4"
    )
    opts = fake.call_args.kwargs
    assert not opts["vad"] and not opts["allow_fallback"]
    assert opts["focus_mix"] is not vocal
    assert opts["model_size"] == "medium" and opts["language"] == "de"


def test_reject_out_of_sync_stem(tmp_path, monkeypatch):
    (tmp_path / "vocals.wav").touch()
    monkeypatch.setattr(
        media.ff, "probe", lambda _: SimpleNamespace(duration=3, has_audio=True)
    )
    with pytest.raises(media.Problem, match="Gesangsspur"):
        media.recognize(tmp_path, {"profile": "rap"}, 8, print)


def test_no_silent_fallback_for_selected_model(tmp_path, monkeypatch):
    model = Mock(side_effect=RuntimeError("unavailable"))
    monkeypatch.setitem(
        sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=model)
    )
    monkeypatch.setattr(media.transcribe, "_decode_16k_mono", lambda *_: None)
    with pytest.raises(media.transcribe.TranscriptionUnavailable):
        media.transcribe.transcribe(
            tmp_path / "file", model_size="medium", allow_fallback=False
        )
    assert model.call_count == 1


def test_rap_filters_are_limited_to_analysis(tmp_path):
    media.fixture(tmp_path)
    src = tmp_path / "source.mp4"
    source_bytes = src.read_bytes()
    plain = media.transcribe._decode_16k_mono(src)
    filtered = media.transcribe._decode_16k_mono(src, focus_mix=True)
    assert len(plain) == len(filtered) > 0
    assert (plain != filtered).any()
    assert src.read_bytes() == source_bytes


def test_studio_routes_and_stem_cleanup(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    app = build(tmp_path)
    studio = app.state.studio
    monkeypatch.setattr(studio, "start", lambda fn, *args: fn(*args))

    def fake(source_folder, folder, job, info, transcript, clip, ranker):
        assert (folder / "vocals.wav").read_bytes() == b"vocals"
        assert job["profile"] == "rap" and job["whisper"] == "medium"
        (folder / "clip.mp4").write_bytes(b"preview")
        return {"text": "Test"}

    monkeypatch.setattr(media, "prepare", Mock(return_value=(None, None, [{}], "Test")))
    monkeypatch.setattr(media, "render_clip", fake)
    with TestClient(app, base_url=ORIGIN) as c:
        headers = {"Origin": ORIGIN, "X-Studio": studio.token}
        files = {"source": ("video.mp4", b"data"), "vocals": ("voice.wav", b"vocals")}
        data = {
            "profile": "rap",
            "whisper": "medium",
            "language": "de",
            "low": 5,
            "high": 10,
            "campaign": "local",
            "rights": "true",
        }
        assert (
            c.post("/render", data=data, files=files, headers=headers).status_code
            == 202
        )
        assert not list(tmp_path.glob("*/vocals.wav"))
        files["sub"] = ("test.srt", b"srt")
        assert (
            c.post("/render", data=data, files=files, headers=headers).status_code
            == 400
        )
