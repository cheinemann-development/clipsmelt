"""Regression cases for split currency, local fallbacks and the actual MP4."""

import json
from unittest.mock import Mock

import pytest

from clipagent.media import captions

from . import briefing, disclosure, editorial, media, polish, quality, speaker
from .accounts import Problem
from .app import LOCAL, Studio, new_job
from .test_briefing import CAMPAIGN, edit, image


def timed(text):
    return [
        {"s": i * 0.22, "e": i * 0.22 + 0.21, "w": word}
        for i, word in enumerate(text.split())
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("at Higgs field, person", ["at", "Higgsfield,", "person"]),
        ("over $10 ,000 a month", ["over", "$10,000", "a", "month"]),
        ("over $ 10 , 000 per person", ["over", "$10,000", "per", "person"]),
        ("over 4 million.", ["over", "4 million."]),
        ("80 % plus", ["80%", "plus"]),
        ("12 ,5 Prozent.", ["12,5 Prozent."]),
        ("10.000 Euro", ["10.000 Euro"]),
        ("10 20 30", ["10", "20", "30"]),
        ("You Tube at 20 VC", ["YouTube", "at", "20VC"]),
    ],
)
def test_grouping(text, expected):
    words = timed(text)
    result = polish.grouped(words, {})
    assert [w["w"] for w in result] == expected
    assert (result[0]["s"], result[-1]["e"]) == (0, words[-1]["e"])
    assert " ".join(w["w"] for w in words) == text


def test_corrections_preserve_meaning_and_clock(monkeypatch):
    job = new_job(CAMPAIGN)
    job["rules"] = {"content": "Higgsfield"}
    words = timed("Higsfield, over $10 ,000 not true")
    response = {
        "changes": {
            "0": "Higgsfield",
            "1": "under",
            "2": "$50",
            "3": "now",
            "4": "<b>",
            "70": "unknown",
        }
    }
    ai = Mock(return_value=(json.dumps(response), "local"))
    monkeypatch.setattr(editorial, "inference", ai)
    clip, edits, warning = polish.prepare({"words": words}, job, "test", True)
    assert not warning and len(edits) == 1
    assert clip["text"] == "Higgsfield, over $10,000 not true"
    assert words[0]["w"] == "Higsfield," and clip["words"][0]["e"] == words[0]["e"]
    assert ai.call_args.args[1]["rules"] == job["rules"]
    ai.side_effect = Problem("offline")
    clip, edits, warning = polish.prepare({"words": words}, job, "test", True)
    # Protected names are corrected even without a running model.
    assert edits == ["Higsfield, → Higgsfield,"] and warning == "offline"
    assert "$10,000" in clip["text"]


def test_speaker_switch_and_ambiguous():
    assert speaker.shots([0.2] * 8 + [None] * 4 + [0.8] * 4, 4) == (
        (0, 2, 0.2),
        (3, 4, 0.8),
    )
    assert not speaker.shots([None, 0.1, None, 0.9], 1)
    assert speaker.focus([(50, None, 25)], []) is None


def test_voice_priority_and_own(tmp_path, monkeypatch):
    synth = Mock(side_effect=Problem("Stimme fehlt"))
    monkeypatch.setattr(disclosure, "synthesize", synth)
    assert not disclosure.prepare(tmp_path, dict(new_job(LOCAL), auto_voice=True))
    synth.assert_not_called()
    job = dict(new_job(CAMPAIGN), auto_voice=True)
    assert "voice_error" in disclosure.prepare(tmp_path, job)
    (tmp_path / "voice.wav").write_bytes(b"recording")
    assert disclosure.prepare(tmp_path, job)["voice_source"] == "Eigene WAV"
    synth.assert_called_once()
    assert disclosure.placement([{"s": 0, "e": 1}, {"s": 3, "e": 4}], 0, 5, 1) == 1.03


def test_render_and_reject_wrong_export(tmp_path, monkeypatch):
    monkeypatch.setenv("RENDER_PRESET", "ultrafast")
    profile = briefing.proposal(CAMPAIGN, b"Sample 00:01-00:05", "", use_ai=False)
    spec = edit(profile)
    spec["rules"].update(low=3, high=6, language="de", hook=True, watermark=True)
    spec["ranges"][0]["selected"] = True
    profile = briefing.confirm(tmp_path, CAMPAIGN, profile, json.dumps(spec), image())
    studio = Studio(tmp_path)
    studio.data.update(profiles={"test": profile})
    job = dict(new_job(CAMPAIGN), auto_voice=True, auto_hook=True, use_ai=True)
    briefing.attach(job, profile, profile["id"], json.dumps(profile["ranges"]), True)
    folder = studio.allocate(job)
    media.fixture(folder)
    monkeypatch.setattr(editorial, "inference", Mock(side_effect=Problem("offline")))

    def fake_speech(path, language):
        assert language == "de"
        media.ff.ffmpeg("-f", "lavfi", "-i", "sine=frequency=780:duration=1", str(path))

    monkeypatch.setattr(disclosure, "synthesize", fake_speech)
    studio.render(job)
    assert (
        "Werbespur im Mix" in job["audit"]["checks"]
        and job["hook"]
        and job["ai_error"] == "offline"
    )
    assert not job["audit"]["errors"], job["audit"]
    assert studio.video_path(job).name.startswith("opening-")
    wrong = quality.audit(folder / "clip.mp4", job, tmp_path)
    assert any("Einstieg" in issue for issue in wrong["errors"])


def test_single_caption_layer_per_timing(tmp_path):
    path = tmp_path / "captions.ass"
    words = polish.grouped(timed("over $10 ,000 a month"), {})
    captions.build(words, 0, 3, path, safe_layout=True, words_per_caption=2)
    lines = [s for s in path.read_text().splitlines() if s.startswith("Dialogue:")]
    assert len(lines) == len(words)
    assert all("$10,000" in s for s in lines[:2])
    assert all("pos(505,1250)" in s for s in lines)


def test_speaker_filter_keeps_wide_intervals(tmp_path, monkeypatch):
    from clipagent.media import render

    monkeypatch.setenv("RENDER_PRESET", "ultrafast")
    rf = speaker.Reframe("speaker", segments=((0, 1, 0.25), (2, 3, 0.75)))
    graph = render.video_filter(rf, 640, 360, None)
    media.ff.ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=640x360:r=10:d=3",
        "-filter_complex",
        graph,
        "-map",
        "[v]",
        "-f",
        "null",
        "-",
    )


def test_hook_comes_from_clip_not_briefing():
    job = {
        "language": "en",
        "is_20vc": True,
        "text": "How much do you spend on models per month? Over four million.",
    }
    assert "$4M" in polish.fallback(job)
    job["text"] = "We might spend less than that."
    assert "$4M" not in polish.fallback(job)
