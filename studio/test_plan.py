"""Selection, meaning, corrections and briefings. Pure logic, no media."""

import json

import numpy as np
import pytest

from . import (
    briefing,
    claims,
    cutlist,
    editorial,
    evidence,
    findings,
    insight,
    layout,
    media,
    ocr,
    polish,
    repair,
    seen,
    speaker,
)
from .accounts import Problem
from .test_vision import release  # noqa: F401 - shared fixture


def said(text, start=0.0, step=0.5):
    return cutlist.label(
        [
            {
                "w": w,
                "s": start + i * step,
                "e": start + i * step + step * 0.8,
                "p": 0.9,
            }
            for i, w in enumerate(text.split())
        ]
    )


TALK = said(
    "We started small. Nobody believed in it. Then revenue grew over four million dollars. That changed everything for us. "
    "People ask about hiring. We hire slowly. Good teams need time. That is the whole secret. But not always."
)


def clip(a, b):
    words = [w for w in TALK if a <= w["s"] < b]
    return cutlist.attach(
        {"start": a, "end": b, "words": words, "text": "", "why": ""}, TALK
    )


def rating(uid, **kw):
    base = dict(
        id=uid,
        use=True,
        standalone=True,
        faithful=True,
        opening=4,
        ending=4,
        relevance=4,
        clarity=4,
        statement=4,
        missing="",
        duplicate_of="",
        reason="Klare Aussage.",
        grounds=[],
        segments=[],
    )
    return base | kw


def decide(clips, allowed, *rows, **kw):
    options = dict(low=3, high=12, limit=10, words=TALK) | kw
    return cutlist.decide(
        clips, cutlist.Ratings(ratings=list(rows)), allowed, **options
    )


def test_ids_are_stable_and_traceable():
    parts = cutlist.segments(TALK)
    assert [p["id"] for p in parts] == [p["id"] for p in cutlist.segments(TALK)]
    assert len({p["id"] for p in parts}) == len(parts)
    words = polish.grouped(
        said("HIGGS FIELD spent $ 10 ,000 today"), {"rules": {"terms": ["Higgsfield"]}}
    )
    assert [w["w"] for w in words] == ["Higgsfield", "spent", "$10,000", "today"]
    assert words[0]["ids"] == ["w0", "w1"] and words[0]["was"] == "HIGGS FIELD"
    assert words[2]["ids"] == ["w3", "w4", "w5"]


def test_rating_keeps_reasons_and_limits():
    clips = [clip(0, 6), clip(6, 10), clip(10, 16)]
    _, allowed = cutlist.payload(clips, TALK, {})
    chosen, refused = decide(
        clips, allowed,
        rating("c1", opening=2), rating("c2", standalone=False, reason="Beginnt mitten im Gedanken."), rating("c3"), rating("c9"),
        limit=1,
    )  # fmt: skip
    assert [c["start"] for c in chosen] == [10]
    assert [r["reason"] for r in refused] == [
        "KI: Beginnt mitten im Gedanken.",
        "Mehr gute Passagen als gewünschte Clips",
    ]
    # Without a rating the local choice stays visibly unrated instead of being approved.
    chosen, _ = decide(clips[:1], allowed)
    assert chosen[0]["rating"] is None and "ohne KI-Bewertung" in chosen[0]["why"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda ids: [*ids[:1], "sffffffffff"], "unbekannte"),
        (lambda ids: ids[:2][::-1], "lückenlos"),
        (lambda ids: [ids[0], ids[2]], "lückenlos"),
        (lambda ids: ids[:1], "außerhalb"),
    ],
)
def test_invalid_segments_are_refused(change, message):
    target = clip(0, 6)
    _, allowed = cutlist.payload([target], TALK, {})
    ids = [s["id"] for s in allowed["c1"]]
    found, note = cutlist.proposal(
        target,
        change(ids),
        allowed["c1"],
        3 if message != "außerhalb" else 30,
        31 if message == "außerhalb" else 12,
    )
    if message == "außerhalb":
        # Too short for the profile: refused instead of padded with silence or the next sentence.
        found, note = cutlist.proposal(
            dict(target, window=[0, 6]), ids[:1], allowed["c1"], 30, 60
        )
    assert found is None and message in note
    chosen, _ = decide([target], allowed, rating("c1", segments=["sffffffffff"]))
    assert chosen[0]["start"] == 0 and "unbekannte" in chosen[0]["refused_cut"]


def test_window_of_the_briefing_is_a_hard_border():
    target = dict(clip(4, 9), window=[4, 9])
    _, allowed = cutlist.payload([target], TALK, {})
    assert all(
        s["words"][0]["s"] >= 3.9 and s["words"][-1]["e"] <= 9.1 for s in allowed["c1"]
    )


def test_model_answer_is_strictly_validated():
    for bad in (
        {"ratings": [rating("c1", opening=9)]},
        {"ratings": [rating("c1") | {"befehl": "rm"}]},
        {"ratings": "x"},
    ):
        with pytest.raises(ValueError):
            cutlist.Ratings.model_validate(bad)


def test_second_recognition_never_invents_measured_times():
    words = said("over for million dollars a month")
    merged, changed = cutlist.merge_text(words, "over four million dollars a month")
    assert merged[1]["w"] == "four" and merged[1]["heard"] == "for" and changed == 1
    assert (merged[1]["s"], merged[1]["e"]) == (
        words[1]["s"],
        words[1]["e"],
    ) and "estimated" not in merged[1]
    merged, _ = cutlist.merge_text(
        said("we saw highs field yesterday again today"),
        "we saw Higgsfield yesterday again today",
    )
    assert [w.get("estimated", False) for w in merged] == [
        False,
        False,
        True,
        False,
        False,
        False,
    ]
    # A completely different text is not trusted.
    assert cutlist.merge_text(words, "something else entirely was said here")[1] == 0


@pytest.mark.parametrize(
    ("claim", "reasons"),
    [
        ("Over $4M a month", []),
        ("$4 million a month", ["limit"]),
        ("5 million a month", ["missing"]),
        ("Close to 400 people", []),
        ("400 people work here", ["limit"]),
        ("$10,000 for one video", []),
        ("Why teams fail", []),
    ],
)
def test_claims_need_evidence(claim, reasons):
    spoken = "It is over four million dollars a month with close to 400 people and $10,000 per clip"
    assert [r["reason"] for r in claims.unsupported(claim, spoken)] == reasons


def test_lost_negation_and_number_are_reported():
    original = said("It is not over 400 people today")
    current = [dict(w) for w in original if w["w"] != "not"]
    current[2]["w"] = "over"
    current[3] = dict(current[3], w="4000")
    lost, added = claims.changed_meaning(original, current, [(0, 10)])
    assert {x["w"] for x in lost} == {"not", "400"} and [x["w"] for x in added] == [
        "4000"
    ]
    cut = {"start": 0.9, "end": 1.6}
    assert claims.lost_by_cut(original, cut) == ["not"]


def test_manual_captions_stay_untouched():
    job = {
        "rules": {"terms": ["Higgsfield"], "aliases": ["Hicks=Higgsfield"]},
        "campaign": {"id": "c"},
    }
    words = said("Hicksfield is HIGGS FIELD here")
    done, edits, _ = polish.prepare({"words": words}, job, "", False, manual=True)
    assert [w["w"] for w in done["words"]] == [
        "Hicksfield",
        "is",
        "HIGGS",
        "FIELD",
        "here",
    ] and not edits
    done, edits, _ = polish.prepare({"words": words}, job, "", False)
    assert done["text"] == "Higgsfield is Higgsfield here" and edits
    assert done["words"][0]["was"] == "Hicksfield"


def test_correction_rounds_end():
    found = [{"id": "a", "kind": "brand", "level": "block"}]
    versions = iter("abcdefgh")
    calls = []
    # The proposal changes the clip every time, but never fixes the finding.
    result = repair.run(
        lambda: found, lambda f: [1], calls.append, lambda: next(versions)
    )
    assert (
        result["rounds"] == 1
        and "dieselben Befunde" in result["reason"]
        and result["open"] == 1
    )
    # Findings keep changing: the fixed number of rounds is the limit.
    ids = iter("abcdefgh")
    result = repair.run(
        lambda: [{"id": next(ids)}],
        lambda f: [1],
        calls.append,
        lambda v=iter("abcdefgh"): next(v),
    )
    assert result["rounds"] == repair.ROUNDS
    # Back to an earlier version.
    result = repair.run(lambda: found, lambda f: [1], calls.append, lambda: "same")
    assert result["rounds"] == 1 and "früheren Fassung" in result["reason"]

    def broken(_):
        raise Problem("Budget")

    assert (
        "Budget"
        in repair.run(lambda: found, lambda f: [1], broken, lambda: 1)["reason"]
    )
    assert repair.run(lambda: found, lambda f: [], broken, lambda: 1)["rounds"] == 0


def test_finding_has_the_agreed_structure():
    job = {
        "timeline": [{"w": "Hicksfield", "s": 3.0, "e": 3.7}],
        "rules": {"terms": ["Higgsfield"]},
        "campaign": {"id": "c"},
        "demo": False,
        "revision_id": "abc-v2",
    }
    item = next(f for f in findings.collect(job) if f["kind"] == "brand")
    wanted = {"rule": "brand.spelling", "severity": "block", "start_ms": 3000, "end_ms": 3700, "expected": "Higgsfield",
              "observed": "Hicksfield", "evidence": "frame-3000", "action": "replace_confirmed_alias", "clip_revision": "abc-v2"}  # fmt: skip
    assert {k: item[k] for k in wanted} == wanted and item["id"] and item["method"]
    job["timeline"][0]["intended"] = True
    assert (
        next(f for f in findings.collect(job) if f["kind"] == "brand")["level"]
        == "check"
    )


def test_failed_picture_check_is_never_positive():
    job = {"timeline": [], "campaign": {"id": "c"}, "demo": False, "fingerprint": "neu"}
    job["vision"] = {"fingerprint": "neu", "error": "Zeitüberschreitung"}
    assert findings.collect(job)[0]["level"] == "check"
    job["vision"] = {"fingerprint": "alt", "misses": [], "problems": []}
    assert "frühere Fassung" in findings.collect(job)[0]["title"]


def test_selected_pictures_cover_critical_moments():
    frames = seen.pick(
        38,
        captions=[(5.0, "$10,000"), (9.0, "hello")],
        zooms=[(17.0, 17.5, 0.5)],
        cuts=[22.0],
        hook=True,
        limit=40,
    )
    reasons = {r for _, r in frames}
    assert {
        "Einstieg",
        "Zahl",
        "vor Zoomwechsel",
        "bei Zoomwechsel",
        "nach Szenenwechsel",
        "Stichprobe",
    } <= reasons
    assert (
        len(frames) <= 40
        and seen.coverage([t for t, _ in frames], 38)["longest_gap"] < 4
    )
    assert len(seen.pick(60, captions=[(i, "1") for i in range(60)], limit=10)) == 10


def test_picture_answer_is_compared_locally():
    job = {"rules": {"terms": ["Higgsfield"]}, "campaign": {}, "hook": ""}
    frames = [(3.0, "Zahl"), (5.0, "Zahl"), (7.0, "Stichprobe"), (9.0, "Stichprobe")]
    lines = [(2, 4, "HIGGSFIELD"), (4, 6, "$10,000 TODAY"), (6, 8, "FINE HERE")]
    row = lambda i, text, ok=True: {
        "index": i,
        "text": text,
        "readable": ok,
        "problems": [],
    }  # noqa: E731
    answer = seen.Stills(
        frames=[row(0, "HICKSFIELD"), row(1, "$10 TODAY"), row(2, "FINE HERE")]
    )
    misses, _ = seen.compare(frames, answer, job, lines)
    assert [(m["t"], m["sure"]) for m in misses] == [
        (3.0, True),
        (5.0, False),
        (9.0, False),
    ]
    assert misses[2]["why"] == "nicht beantwortet"


def test_wrong_name_in_picture_needs_two_readings(monkeypatch, tmp_path):
    """The subtitle file is right, the burned-in letters are not."""
    (tmp_path / "captions.ass").write_text(
        "Dialogue: 0,0:00:00.00,0:00:01.00,Cap,,0,0,0,,HIGGSFIELD\n"
    )
    media.ff.ffmpeg(
        "-f", "lavfi", "-i", "color=black:s=64x64:d=1", str(tmp_path / "clip.mp4")
    )
    monkeypatch.setattr(ocr, "engine", lambda: True)
    readings = iter(["HICKSFIELD", "HICKSFIELD", "HICKSFIELD", "HIGGSFIEL0"])
    monkeypatch.setattr(ocr, "lines", lambda *_: next(readings))
    job = {
        "rules": {"terms": ["Higgsfield"]},
        "campaign": {"id": "c"},
        "demo": False,
        "timeline": [],
    }
    area = np.s_[0:64, 0:64]
    for level, kind in (("block", "rendered"), ("check", "ocr")):
        job["audit"] = {"reading": ocr.read(tmp_path / "clip.mp4", job, 25, area, area)}
        item = next(
            f for f in findings.collect(job) if f["kind"] in ("rendered", "ocr")
        )
        assert (item["level"], item["kind"]) == (level, kind)


def test_elements_do_not_cover_each_other():
    place = {"caption": 1250, "hook": 350}
    used = layout.elements(place, logo=(300, 222, 480, 114), notice=True, hook=True)
    assert not layout.collisions(used)
    used["Logo"] = (300, 1200, 480, 114)
    assert layout.collisions(used) == [("Untertitel", "Logo")]


def test_zoom_needs_more_to_start_than_to_continue():
    left, none = 0.4, None
    assert speaker.shots([left, left, none, none] * 2, 2) == ()
    assert speaker.shots([left, left, left, none, left, left, none, none], 2) == (
        (0.0, 2.0, 0.4),
    )
    # Two people far apart with one short uncertain hit in the empty middle.
    samples = [none] * 8 + [0.5] + [none] * 7
    assert speaker.shots(samples, 4) == ()
    clear = [0.45] * 16
    assert speaker.shots(clear, 4) == ((0.0, 4.0, 0.45),)


BRIEF = """# Testkampagne
Clips must be 30-60 seconds. Longer clips of 60-90 s are fine for the blog.
Submit on Whop. Submissions also run through Content Rewards.
Do not mention "Konkurrent GmbH" or "giveaway".
Guests: Erika Muster, Max Beispiel
Reference video: https://www.youtube.com/watch?v=abcdefghijk
Original footage: https://files.example.com/folge.mp4
Keep the watermark at the top. No AI tools from third parties.
| Erste Idee | 01:00-01:40 | Teil eins |
| Zweite Idee | 01:30-02:10 | überlappt |
| Dritte Idee | 03:00-03:10 und 04:00-04:30 | zwei Teile |
"""


def test_conflicting_briefing_is_explained(tmp_path):
    campaign = {"id": "x", "name": "Test"}
    found = briefing.proposal(campaign, BRIEF.encode(), "", use_ai=False)
    rules = found["rules"]
    assert rules["banned"] == ["Konkurrent GmbH", "giveaway"] and rules["persons"] == [
        "Erika Muster",
        "Max Beispiel",
    ]
    assert rules["reference_url"].endswith("abcdefghijk") and rules[
        "source_url"
    ].startswith("https://files")
    texts = " ".join(found["conflicts"])
    assert "Längenangaben" in texts and "Whop" in texts and "überschneiden" in texts
    for text in found["conflicts"]:
        assert found["conflict_sources"][text], text
    both = next(v for k, v in found["conflict_sources"].items() if "Whop" in k)
    assert {q["line"] for q in both} == {3}
    assert (
        "Mehrteilige Idee" in found["ranges"][2]["note"] and len(found["ranges"]) == 4
    )
    # Overlapping windows cannot be ordered together, a missing logo cannot be confirmed.
    spec = {k: found[k] for k in ("rules", "ranges", "offset", "checked")}
    spec["rules"] = dict(rules, low=30, high=60, watermark=True)
    with pytest.raises(Problem, match="Wasserzeichen"):
        briefing.confirm(tmp_path, campaign, found, json.dumps(spec), None)
    spec["rules"]["watermark"] = False
    for row in spec["ranges"][:2]:
        row["selected"] = True
    profile = briefing.confirm(tmp_path, campaign, found, json.dumps(spec), None)
    with pytest.raises(Problem, match="überschneidet"):
        briefing.plan(briefing.Edit.model_validate(spec))
    origins = {r["field"]: r["origin"] for r in evidence.table(profile)}
    assert (
        origins["length"] == "user"
        and origins["banned"] == "briefing"
        and origins["days"] == "default"
    )


def test_defaults_do_not_fulfil_a_duty(release):  # noqa: F811
    studio, jobs, *_ = release
    from .test_vision import automatic

    profile = automatic(studio, jobs, None)
    assert not studio.public_problems(jobs[0], profile)
    profile["evidence"] = {}
    assert "Ohne Fundstelle" in " ".join(studio.public_problems(jobs[0], profile))


def test_changed_rules_name_the_affected_part():
    old = briefing.DEFAULT.model_dump()
    rows = evidence.changes(
        old, dict(old, days=30, position="bottom", banned=["x"], low=5), "", ""
    )["rules"]
    assert {r["field"]: r["impact"] for r in rows} == {
        "days": "proof",
        "position": "render",
        "banned": "text",
        "length": "source",
    }


def test_banned_terms_block_texts_and_speech():
    words = said("This giveaway is great")
    job = {
        "timeline": words,
        "rules": {"banned": ["giveaway"]},
        "campaign": {"id": "c"},
        "demo": False,
        "title": "Giveaway heute",
        "text": "",
    }
    found = [f for f in findings.collect(job) if f["kind"] == "banned"]
    assert len(found) == 2 and {f["level"] for f in found} == {"block"}
    assert next(f for f in found if "Gespräch" in f["title"])["t"] == 0.5


def test_comparison_states_sample_and_uncertainty():
    def job(views, hook, n):
        return {"owner": "c", "requested": "public", "sent": 100, "sample": {"style": "Frage", "views": views}, "hook": hook,
                "duration": 30, "campaign": {"name": "K"}, "id": n}  # fmt: skip

    jobs = [job(1000 + n, "x", n) for n in range(5)] + [
        job(100 + n, "", n) for n in range(4)
    ]
    result = insight.compare(jobs, "c", 200)
    assert (
        not result["advice"]
        and not next(r for r in result["rows"] if r["name"] == "Ohne Texteinblender")[
            "enough"
        ]
    )
    jobs.append(job(104, "", 9))
    assert any("kein Beweis" in a for a in insight.compare(jobs, "c", 200)["advice"])
    assert insight.compare(jobs, "anderer", 200)["clips"] == 0
    assert insight.compare(jobs, "c", 200 + 91 * 86400)["clips"] == 0


def test_cloud_shapes_of_existing_tasks():
    from . import providers

    for model in (
        editorial.Draft,
        editorial.Verdict,
        editorial.Changes,
        briefing.Extract,
        cutlist.Ratings,
        seen.Stills,
    ):
        schema = providers.strict_schema(model)
        text = json.dumps(schema)
        assert "pattern" not in text and '"default"' not in text
        for node in [schema, *schema.get("$defs", {}).values()]:
            if "properties" in node:
                assert (
                    node["required"] == list(node["properties"])
                    and node["additionalProperties"] is False
                )
