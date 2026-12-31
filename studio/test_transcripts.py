"""Offline regression tests for time-bounded recognition and persistent reuse."""

import json
import sys
import wave
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from . import briefing, media, transcripts
from .app import LOCAL, Action, Problem, Studio, new_job


def source(tmp_path):
    studio = Studio(tmp_path)
    job = new_job(LOCAL)
    job.update(whisper="medium", low=3, high=6)
    folder = studio.allocate(job)
    (folder / "source.mp4").write_bytes(b"fixture")
    return studio, job, folder


def cut(start, end):
    return {"start": start, "end": end, "label": "Example", "note": ""}


def fake_model(monkeypatch, speech=None):
    seen = []
    word = SimpleNamespace(start=0.1, end=1.5, word="Test", probability=1)
    seg = SimpleNamespace(start=0.1, end=1.5, text="Test", words=[word])

    def recognize(audio, **options):
        seen.append((audio, options))
        return iter([seg]), SimpleNamespace(language="de")

    model = Mock(return_value=SimpleNamespace(transcribe=speech or recognize))
    monkeypatch.setitem(
        sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=model)
    )
    monkeypatch.setattr(
        media.transcribe, "_decode_16k_mono", lambda _src, **kw: kw.get("window")
    )
    return model, seen


def test_decode_only_requested_audio(tmp_path):
    # A quiet first second, positive second, negative third. An offset-only
    # regression could otherwise pass a test that just checks duration.
    path = tmp_path / "local file.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(
            np.repeat(np.array([0, 8192, -8192], dtype="<i2"), 16000).tobytes()
        )
    audio = media.transcribe._decode_16k_mono(path, window=(1.25, 2.25))
    assert len(audio) == 16000
    assert np.allclose(audio[:12000], 0.25)
    assert np.allclose(audio[12000:], -0.25)


def test_one_model_noncontiguous_order_absolute_word_times(tmp_path, monkeypatch):
    s, j, folder = source(tmp_path)
    model, seen = fake_model(monkeypatch)
    j["cuts"] = [cut(62.5, 67.5), cut(1.25, 5.25)]
    monkeypatch.setattr(
        media.ff,
        "probe",
        lambda _: SimpleNamespace(width=10, height=10, duration=100, has_audio=True),
    )
    monkeypatch.setattr(
        media.ff, "audio_energy_per_second", Mock(side_effect=AssertionError)
    )
    _, result, clips, _ = media.prepare(folder, j, s.progress, report=s.report)
    assert s.state()["meter"] is None
    assert [a for a, _ in seen] == [(62.5, 67.5), (1.25, 5.25)]
    assert model.call_count == 1 and result["cache_hits"] == 0
    assert [c["words"][0]["s"] for c in clips] == [62.6, 1.35]
    j["cuts"] = [cut(1.25, 5.25), cut(18, 23)]
    second = media.recognize(folder, j, 100, s.progress)
    assert second["cache_hits"] == 1 and seen[-1][0] == (18, 23) and len(seen) == 3
    assert "1/2 aus Cache" in second["mode"]


def test_empty_list_full_once_and_reuse_after_restart(tmp_path, monkeypatch):
    s, j, folder = source(tmp_path)
    _, seen = fake_model(monkeypatch)
    j["campaign"] = {"id": "test", "name": "Example"}
    active = {
        "rules": dict(briefing.DEFAULT.model_dump(), file_only=False),
        "id": "id",
        "version": "v",
        "offset": 0,
    }
    briefing.attach(j, active, "id", json.dumps([]), False)
    assert not j.get("cuts")
    assert media.recognize(folder, j, 12, s.progress)["cache_hits"] == 0
    second = Studio(tmp_path)
    again = dict(j, id="newjob")
    newdir = second.allocate(again)
    (newdir / "source.mp4").write_bytes(b"fixture")
    assert media.recognize(newdir, again, 12, s.progress)["cache_hits"] == 1
    again["cuts"] = [cut(0.5, 4)]
    result = media.recognize(newdir, again, 12, s.progress)
    assert result["cache_hits"] == 1 and result["words"][0]["s"] == 0.5
    assert len(seen) == 1 and seen[0][0] is None


def test_no_cross_source_model_or_profile_reuse(tmp_path, monkeypatch):
    s, j, folder = source(tmp_path)
    _, seen = fake_model(monkeypatch)
    for change in [
        {},
        {"language": "en"},
        {"whisper": "large-v3-turbo"},
        {"profile": "rap"},
        {"cache": False},
    ]:
        assert (
            media.recognize(folder, dict(j, **change), 12, s.progress)["cache_hits"]
            == 0
        )
    (folder / "source.mp4").write_bytes(b"different")
    assert media.recognize(folder, j, 12, s.progress)["cache_hits"] == 0
    assert len(seen) == 6
    (folder / "captions.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nManual")
    assert media.recognize(folder, j, 12, s.progress)["words"][0]["w"] == "Manual"
    assert len(seen) == 6


def test_timing_at_adjacent_boundaries_and_partial_failure(tmp_path, monkeypatch):
    s, j, folder = source(tmp_path)
    j["cuts"] = [cut(0, 4), cut(4, 8)]

    def reply(text):
        return {"words": [{"w": text, "s": 0, "e": 4.05}], "model": "medium"}

    fn = Mock(
        side_effect=[
            reply("First"),
            media.transcribe.TranscriptionUnavailable("offline"),
            reply("Second"),
        ]
    )
    monkeypatch.setattr(media.transcribe, "transcribe", fn)
    with pytest.raises(media.transcribe.TranscriptionUnavailable):
        media.recognize(folder, j, 10, s.progress, report=s.report)
    assert s.state()["meter"] is None
    result = media.recognize(folder, j, 10, s.progress)
    assert result["cache_hits"] == 1
    clips = briefing.timed_clips(j["cuts"], result["words"], "")
    assert [c["text"] for c in clips] == ["First", "Second"]
    assert fn.call_count == 3


def test_invalid_cache_fallback_and_cleanup(tmp_path, monkeypatch):
    s, j, folder = source(tmp_path)
    _, seen = fake_model(monkeypatch)
    media.recognize(folder, j, 8, s.progress)
    cache = transcripts.cache_dir(tmp_path)
    path = next(cache.glob("words-*.json"))
    path.write_text("invalid")
    media.recognize(folder, j, 8, s.progress)
    assert len(seen) == 2 and json.loads(path.read_text())["model"] == "medium"
    extra = cache / "keep.json"
    extra.write_text("not a transcript")
    with pytest.raises(Problem):
        s.action(Action(action="clear_cache"))
    assert path.is_file()
    s.action(Action(action="clear_cache", approved=True))
    assert extra.is_file() and not path.exists() and (folder / "source.mp4").exists()
    monkeypatch.setattr(transcripts, "MAX_BYTES", 1)
    media.recognize(folder, j, 8, s.progress)
    assert not path.exists() and extra.is_file()


def test_no_cache_for_fallback_and_read_only_cache(tmp_path, monkeypatch):
    s, j, folder = source(tmp_path)
    fn = Mock(
        return_value={
            "model": "tiny",
            "fallback": True,
            "words": [{"w": "A", "s": 0, "e": 1}],
        }
    )
    monkeypatch.setattr(media.transcribe, "transcribe", fn)
    result = media.recognize(folder, j, 8, s.progress)
    assert result["fallback"] and not list(
        transcripts.cache_dir(tmp_path).glob("*.json")
    )
    monkeypatch.setattr(transcripts, "cache_dir", Mock(side_effect=OSError))
    assert "Cache nicht verfügbar" in media.recognize(folder, j, 8, s.progress)["mode"]


def test_meter_measures_work_without_charging_cache_hits(monkeypatch):
    now = Mock(return_value=10)
    monkeypatch.setattr(transcripts, "time", SimpleNamespace(monotonic=now))
    meter = transcripts.Meter("Whisper", 60, cached=20)
    assert meter.snapshot()["eta"] is None
    now.return_value = 15
    meter.advance(30)
    assert meter.snapshot()["percent"] == 50 and meter.snapshot()["eta"] == 15
    now.return_value = 20
    meter.advance(15)
    assert meter.snapshot()["eta"] == 10
    meter.advance(63)
    assert meter.snapshot()["percent"] == 100 and meter.snapshot()["eta"] == 0
