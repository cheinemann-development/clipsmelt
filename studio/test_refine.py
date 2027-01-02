"""Fine cut: a model names words, local rules decide. Pure logic first, then decoded media."""

import json

import numpy as np
import pytest

from . import claims, findings, hearing, media, polish, providers, refine, rework
from .accounts import Problem
from .test_speech import said

CANDIDATE = "k0"


def scene(text, start=0.5, step=0.4, **extra):
    """Edit decisions of a talk with measured times. „0.6“ in the text is a pause in seconds."""
    words = refine.label([dict(w) for w in said(text, start, step)], 100.0)
    end = words[-1]["e"] + 0.5
    heard = []
    for w in words:
        if heard and w["s"] - heard[-1][1] < 0.25:
            heard[-1][1] = w["e"]
        else:
            heard.append([w["s"], w["e"]])
    return dict({"words": words, "duration": round(end, 2), "cuts": [], "heard": heard, "turns": [], "measured": True}, **extra)  # fmt: skip


def level_of(edit):
    """The level of such a talk: speech inside every word, a short dip between two words."""
    db = np.full(round(edit["duration"] / hearing.STEP) + 1, -60.0)
    for w in edit["words"]:
        db[round(w["s"] / hearing.STEP) : round(w["e"] / hearing.STEP)] = -18.0
    return db, -18.0


def operation(edit, kind, first, last, evidence=None, **extra):
    words = edit["words"]
    ids = [refine.uid(w) for w in words]
    if evidence is None:
        evidence = ids[last + 1 : last + 1 + (last - first + 1)]
    return dict({"kind": kind, "first_word_id": ids[first], "last_word_id": ids[last], "keep_evidence": evidence,
                 "reason": "Der zweite Anlauf ist vollständig.", "risks": []}, **extra)  # fmt: skip


def run(edit, *ops, candidate=CANDIDATE, sound=True, **kw):
    plan = refine.Cutplan.model_validate({"version": 1, "candidate_id": candidate, "operations": list(ops)})  # fmt: skip
    db, level = level_of(edit) if sound else (None, None)
    return refine.check(plan, edit, CANDIDATE, db=db, level=level, **kw)


def rest(edit, entry):
    return " ".join(w["w"] for w in edit["words"] if not entry["start"] <= (w["s"] + w["e"]) / 2 <= entry["end"])  # fmt: skip


@pytest.mark.parametrize(
    ("text", "first", "last", "clear", "kept"),
    [
        # A repeated amount with its limit: the complete second version stays.
        ("the team spends over ten thousand over ten thousand dollars a month", 3, 5, True, "the team spends over ten thousand dollars a month"),
        ("yes it's definitely over 0.4 it's definitely over ten thousand per person", 1, 3, True, "yes it's definitely over ten thousand per person"),
        # A corrected ending and a start that begins again in other words.
        ("we sort every file format, 0.3 file formats, folders and so on", 3, 4, True, "we sort every file formats, folders and so on"),
        ("and the the thing is clear", 1, 1, True, "and the thing is clear"),
        # Other words after the same beginning: the first half may say something of its own.
        ("When I started out there, when I was nine my aunt moved in", 0, 4, False, None),
        ("we sold the house, we sold the car and moved", 0, 3, False, None),
        ("I met with John, I met with Paul later", 0, 3, False, None),
        # A real correction is the statement. Nothing of it goes on its own.
        ("it costs ten, sorry, twelve dollars a month", 2, 3, False, None),
        ("we need ten thousand actually twelve thousand dollars", 2, 4, False, None),
        ("we have no no we have one customer", 1, 2, False, None),
        # Something protected would be lost.
        ("we do not sell 0.3 we sell it", 0, 3, False, None),
        ("it is over ten thousand 0.3 it is ten thousand a month", 0, 4, False, None),
        ("ten thousand a month per person ten thousand a month in total", 0, 5, False, None),
        # The same number in two statements, emphasis and a refrain stay.
        ("We pay ten thousand. We pay ten thousand more every year", 0, 3, False, None),
        ("that was very very good for us", 2, 2, False, None),
        ("we go up, we go up, we go up tonight", 3, 5, False, None),
        ("never give up, never give up.", 0, 2, False, None),
    ],
)  # fmt: skip
def test_only_a_provably_redundant_start_is_clear(text, first, last, clear, kept):
    edit = scene(text)
    entries, refused = run(edit, operation(edit, "remove_restart", first, last))
    assert not refused, refused
    assert entries[0]["clear"] is clear, entries[0]["hold"]
    assert clear or entries[0]["hold"], "a doubt always has a reason"
    if kept:
        assert rest(edit, entries[0]) == kept


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda o, e: o.update(first_word_id="w999"), "Unbekannte"),
        (lambda o, e: o.update(first_word_id=o["last_word_id"], last_word_id=o["first_word_id"]), "vertauscht"),
        (lambda o, e: o.update(keep_evidence=["w999"]), "unbekanntes Wort"),
        (lambda o, e: o.update(keep_evidence=[o["first_word_id"]]), "entfernten Stelle"),
        (lambda o, e: o.update(keep_evidence=[]), "nicht belegt"),
        (lambda o, e: o.update(kind="remove_pause"), "Unbekannte"),
    ],
)  # fmt: skip
def test_invalid_operations_are_refused_with_a_reason(change, why):
    edit = scene("the team spends over ten thousand over ten thousand dollars a month")
    op = operation(edit, "remove_restart", 3, 5)
    change(op, edit)
    entries, refused = run(edit, op)
    assert (
        not entries and why in refused[0]["why"] and refused[0]["operation"]["reason"]
    )


def test_foreign_plan_overlap_and_broken_answer():
    edit = scene("the team spends over ten thousand over ten thousand dollars a month")
    op = operation(edit, "remove_restart", 3, 5)
    assert "anderen Ausschnitt" in run(edit, op, candidate="k9")[1][0]["why"]
    entries, refused = run(edit, op, dict(op))
    assert len(entries) == 1 and "Überschneidet" in refused[0]["why"]
    for bad in (
        {"version": 2, "candidate_id": "k0", "operations": []},
        {"version": 1, "candidate_id": "k0", "operations": [op | {"start": 3.2}]},
        {"version": 1, "candidate_id": "k0", "operations": [op | {"kind": "insert_words"}]},
        {"version": 1, "candidate_id": "k0", "operations": [], "text": "neu"},
    ):  # fmt: skip
        with pytest.raises(ValueError):
            refine.Cutplan.model_validate(bad)
    schema = json.dumps(providers.strict_schema(refine.Cutplan))
    assert '"enum": [1]' in schema and '"const"' not in schema


def test_speaker_estimate_risk_and_inaudible_places_stay_proposals():
    text = "the team spends over ten thousand over ten thousand dollars a month"
    for change, why in (
        (lambda e: e.update(turns=[e["words"][6]["s"] - 0.02]), "Sprecher"),
        (lambda e: e["words"][4].update(estimated=True), "nicht gemessen"),
        (lambda e: e.update(measured=False), "nicht gemessen"),
        (lambda e: e["words"][4].update(recovered=True), "Hörprüfung"),
    ):
        edit = scene(text)
        change(edit)
        entries, _ = run(edit, operation(edit, "remove_restart", 3, 5))
        assert not entries[0]["clear"] and why in " ".join(entries[0]["hold"])
    edit = scene(text)
    entries, _ = run(edit, operation(edit, "remove_restart", 3, 5, risks=["könnte Betonung sein"]))  # fmt: skip
    assert "könnte Betonung sein" in entries[0]["hold"][0]
    # A word only the second recognition heard: both attempts are listened to once more.
    edit["words"][4]["recovered"] = True
    asked = []
    entries, _ = run(edit, operation(edit, "remove_restart", 3, 5), confirm=lambda a, b: asked.append((a, b)) or [])  # fmt: skip
    assert entries[0]["clear"] and asked == [(3, 5)]
    # Sound without a caption inside the place may be a reaction.
    edit = scene(
        "the team spends over ten thousand 0.9 over ten thousand dollars a month"
    )
    gap = (edit["words"][5]["e"], edit["words"][6]["s"])
    edit["heard"].append([gap[0] + 0.25, gap[1] - 0.15])
    edit["heard"].sort()
    entries, _ = run(edit, operation(edit, "remove_restart", 3, 5))
    assert "nicht im Untertitel" in " ".join(entries[0]["hold"])


def test_reaction_is_protected_and_fillers_are_told_apart():
    edit = scene("four million a month 0.8 Wow! 0.4 How many people do you have")
    place = next(i for i, w in enumerate(edit["words"]) if w["w"] == "Wow!")
    _, refused = run(edit, operation(edit, "remove_filler", place, place, []))
    assert "geschützte Reaktion" in refused[0]["why"]
    assert (
        refine.uid(edit["words"][place]) in refine.payload(edit, "k0", {})["protected"]
    )
    for text, n, clear in (
        ("so we uh started early", 2, True),
        ("we built, like, a studio", 2, True),
        ("people like you matter", 1, False),
        ("does that work? mhm we tried it", 3, False),
        ("we really built a studio", 1, False),
    ):
        edit = scene(text)
        entries, _ = run(edit, operation(edit, "remove_filler", n, n, []))
        assert entries[0]["clear"] is clear, (text, entries[0]["hold"])


def test_fragment_needs_a_sign_in_text_and_sound():
    edit = scene("we use stru- structures here")
    op = operation(edit, "remove_fragment", 2, 2)
    assert run(edit, op)[0][0]["clear"]
    assert "akustische" in " ".join(run(edit, op, sound=False)[0][0]["hold"])
    edit["words"][2]["e"] = edit["words"][2]["s"] + 1.2
    edit["words"][3]["s"] += 0.9
    edit["words"][3]["e"] += 0.9
    assert not run(edit, op)[0][0]["clear"], "spoken out completely"
    for text, n in (("we use seven structures here", 2), ("we flew to Tokyo", 2), ("made for forty people", 1), ("it is in India", 2)):  # fmt: skip
        edit = scene(text)
        entry = run(edit, operation(edit, "remove_fragment", n, n))[0][0]
        assert not entry["clear"], "two whole words that begin alike"
    # Written like a fragment, but the sound runs on without any break.
    edit = scene("we use stru- structures here")
    plan = refine.Cutplan.model_validate({"version": 1, "candidate_id": CANDIDATE, "operations": [operation(edit, "remove_fragment", 2, 2)]})  # fmt: skip
    entry = refine.check(plan, edit, CANDIDATE, db=np.full(600, -18.0), level=-18.0)[0][
        0
    ]
    assert "kein Abbruch" in " ".join(entry["hold"])


def test_pause_is_cut_only_when_it_is_silent_and_no_reaction():
    def pause(text, **change):
        edit = scene(text, **change)
        gap = refine.gaps(edit["words"])[0]
        op = {"kind": "remove_pause", "first_word_id": gap["id"], "last_word_id": gap["id"], "keep_evidence": [], "reason": "Leerlauf.", "risks": []}  # fmt: skip
        return edit, op

    edit, op = pause("we stopped there. 1.8 Then we started again")
    entry = run(edit, op)[0][0]
    assert (
        entry["clear"] and entry["kind"] == "pause" and "stopped" in rest(edit, entry)
    )
    left = (entry["start"] - edit["words"][2]["e"]) + (edit["words"][3]["s"] - entry["end"])  # fmt: skip
    assert left == pytest.approx(0.45, abs=0.02), "a natural breath stays"
    edit, op = pause("four million a month. 1.8 Wow! 0.4 How many people")
    assert "Reaktion" in run(edit, op)[0][0]["hold"][0]
    edit, op = pause("what did you do? 1.8 we started again")
    assert "Antwort" in run(edit, op)[0][0]["hold"][0]
    edit, op = pause("we stopped there. 1.8 Then we started again")
    edit["heard"] = [[0.5, 4.0]]
    assert "zu hören" in run(edit, op)[0][0]["hold"][0]
    edit, op = pause("we stopped there. 1.8 Then we started again")
    edit["turns"] = [edit["words"][3]["s"] - 0.1]
    assert not run(edit, op)[0][0]["clear"]


def test_one_list_with_local_suggestions_and_the_minimum_length():
    text = "the team spends over ten thousand over ten thousand dollars a month and uh that is it"
    edit = scene(text)
    db, _ = level_of(edit)
    edit["cuts"] = rework.suggest(
        edit["words"], edit["duration"], edit["heard"], 1, auto=True
    )
    assert len(edit["cuts"]) == 1 and not edit["cuts"][0]["applied"], "offered locally"
    filler = next(i for i, w in enumerate(edit["words"]) if w["w"] == "uh")
    ops = operation(edit, "remove_restart", 3, 5), operation(edit, "remove_filler", filler, filler, [])  # fmt: skip
    entries, _ = run(edit, *ops)
    offered = refine.merge(edit, [dict(e) for e in entries], low=1, auto=False)
    assert [c["applied"] for c in offered] == [False, False] and offered[0]["by"] == "Lokal und KI"  # fmt: skip
    done = refine.merge(edit, [dict(e) for e in entries], low=1, auto=True)
    assert [c["applied"] for c in done] == [True, True]
    assert all(a["end"] <= b["start"] for a, b in zip(done, done[1:], strict=False))
    # The clip may not get shorter than the campaign allows: the less useful cut is taken back.
    size = rework.length(dict(edit, cuts=done))
    short = refine.merge(edit, [dict(e) for e in entries], low=size + 0.1, auto=True)
    assert [c["applied"] for c in short] == [True, False] and "kürzer als" in short[1]["hold"][0]  # fmt: skip
    # Applying the same answer once more changes nothing. A new check does not see them again.
    edit["cuts"] = done
    assert len(refine.payload(edit, "k0", {})["words"]) == len(edit["words"]) - 4
    assert "veraltete" in run(edit, ops[0])[1][0]["why"]
    again = refine.merge(edit, [dict(e) for e in entries], low=1, auto=True)
    assert [(c["start"], c["end"], c["applied"]) for c in again] == [(c["start"], c["end"], c["applied"]) for c in done]  # fmt: skip


def test_both_attempts_of_one_repetition_can_never_go():
    """The local rule keeps the first attempt, a model the second. Only one of both is cut."""
    text = "we hire over ten people a month, ten people a month and it grows"
    for person in (True, False):
        edit = scene(text)
        edit["cuts"] = rework.suggest(edit["words"], edit["duration"], edit["heard"], 1)
        local = edit["cuts"][0]
        assert local["start"] > edit["words"][6]["s"], "the limit belongs to the first attempt"  # fmt: skip
        if person:
            assert refine.decide(edit, local["id"], "accept", 1)
        op = operation(edit, "remove_restart", 3, 6)
        entries, refused = run(edit, op)
        edit["cuts"] = refine.merge(edit, entries, low=1, auto=True)
        kept = " ".join(w["w"] for w in refine.current(edit))
        assert kept.count("people a month") == 1, (person, kept)
        assert refused if person else len(edit["cuts"]) == 1
    # By hand neither: the second choice names the first one.
    edit = scene(text)
    edit["cuts"] = rework.suggest(edit["words"], edit["duration"], edit["heard"], 1)
    other = dict(edit["cuts"][0], id="b", start=edit["words"][3]["s"], end=edit["words"][6]["e"],
                 evidence=[refine.uid(w) for w in edit["words"][7:11]])  # fmt: skip
    edit["cuts"].append(other)
    refine.decide(edit, edit["cuts"][0]["id"], "accept", 1)
    with pytest.raises(Problem, match="andere Anlauf"):
        refine.decide(edit, "b", "accept", 1)


def test_two_of_three_attempts_may_go_and_other_findings_stay():
    """The last attempt is kept by both cuts, so they do not exclude each other."""
    edit = scene("and then we and then we and then we started the whole thing again")
    edit["cuts"] = rework.suggest(edit["words"], edit["duration"], edit["heard"], 1)
    repeats = [c for c in edit["cuts"] if c["kind"] == "repeat"]
    assert len(repeats) == 2 and all(c["applied"] for c in repeats)
    assert not any(refine.partner(repeats, c, edit["words"]) for c in repeats)
    assert " ".join(w["w"] for w in refine.current(edit)).count("and then we") == 1
    # One is already gone: the next one is still one of three, so a person decides.
    repeats[1]["applied"] = False
    edit["cuts"] = [repeats[0]]
    live = [refine.uid(w) for w in refine.current(edit)]
    op = {"kind": "remove_restart", "first_word_id": live[0], "last_word_id": live[2], "keep_evidence": live[3:6], "reason": "r", "risks": []}  # fmt: skip
    entries, _ = run(edit, op)
    assert not entries[0]["clear"] and "Dreimal" in " ".join(entries[0]["hold"])
    # A proposal inside the closing question leaves the warning about this question alone.
    edit = scene(
        "we built it all in one year. 0.4 So can I ask you about the the next round?"
    )
    db, _ = level_of(edit)
    ending = media.closing_cut(db, edit["words"], edit["duration"])
    edit["cuts"] = [ending]
    n = next(i for i, w in enumerate(edit["words"]) if w["w"] == "the")
    entries, _ = run(edit, operation(edit, "remove_restart", n, n))
    assert ending["id"] in {
        c["id"] for c in refine.merge(edit, entries, low=1, auto=False)
    }


def test_wider_proposal_of_a_model_stays_valid_after_an_unrelated_edit():
    edit = scene(
        "we started the company uh we started the company in one room that year"
    )
    edit["cuts"] = rework.suggest(edit["words"], edit["duration"], edit["heard"], 1, auto=False)  # fmt: skip
    op = operation(edit, "remove_restart", 0, 4)
    entries, refused = run(edit, op)
    edit["cuts"] = refine.merge(edit, entries, low=1, auto=True)
    plan = refine.Cutplan.model_validate({"version": 1, "candidate_id": "k0", "operations": [op]})  # fmt: skip
    refine.record(
        edit, plan, entries, refused, mode="auto", model="m", provider="local"
    )
    cut = edit["cuts"][0]
    assert cut["applied"] and cut["by"] == "Lokal und KI" and cut["text"].endswith("uh")
    edit["words"][-1]["w"] = "summer"
    assert refine.refresh(edit) == 0 and not edit["cuts"][0].get("stale")


def test_decisions_of_a_person_survive_and_old_proposals_go():
    edit = scene("the team spends over ten thousand over ten thousand dollars a month")
    op = operation(edit, "remove_restart", 3, 5)
    entries, refused = run(edit, op)
    edit["cuts"] = refine.merge(edit, entries, low=1, auto=True)
    plan = refine.Cutplan.model_validate({"version": 1, "candidate_id": "k0", "operations": [op]})  # fmt: skip
    refine.record(
        edit, plan, entries, refused, mode="auto", model="m", provider="local"
    )
    cut = edit["cuts"][0]
    assert refine.decide(edit, cut["id"], "decline", 1) is True and not cut["applied"]
    # Checked again by a model: what was declined stays declined.
    edit["cuts"] = refine.merge(edit, run(edit, op)[0], low=1, auto=True)
    assert len(edit["cuts"]) == 1 and edit["cuts"][0]["declined"]
    job = {"timeline": edit["words"], "campaign": {"id": "local"}, "demo": False, "text": "x"}  # fmt: skip
    assert not [f for f in findings.collect(job, edit) if f["kind"] == "repeat"]
    assert refine.decide(edit, cut["id"], "reset", 1) is False
    assert [f for f in findings.collect(job, edit) if f["kind"] == "repeat"], "a question again"  # fmt: skip
    assert refine.decide(edit, cut["id"], "accept", 1) is True
    with pytest.raises(Problem, match="kürzer"):
        refine.decide(edit, cut["id"], "decline", 1)
        refine.decide(edit, cut["id"], "accept", 99)
    assert refine.decide(edit, "fremd", "accept", 1) is None
    # Another word under an open proposal: the proposal is outdated.
    refine.decide(edit, cut["id"], "reset", 1)
    edit["words"][4]["w"] = "twelve"
    assert refine.refresh(edit) == 1 and edit["cuts"] == [] and edit["refine"]["stale"]
    # Under an applied cut the finished clip stays as it is, but is looked at again.
    edit = scene("the team spends over ten thousand over ten thousand dollars a month")
    edit["cuts"] = refine.merge(edit, run(edit, op)[0], low=1, auto=True)
    refine.record(edit, plan, [], [], mode="auto", model="m", provider="local")
    edit["words"][4]["w"] = "twelve"
    assert refine.refresh(edit) == 0 and edit["cuts"][0]["stale"]
    assert any(f["kind"] == "stale" for f in findings.collect(job, edit))


def test_payload_holds_words_times_and_signs_only():
    edit = scene("over ten thousand 1.4 over ten thousand dollars", turns=[2.0])
    edit["words"][1]["p"] = 0.2
    data = refine.payload(edit, "k0", {"language": "en", "id": "geheim"}, {"before": "davor", "after": "danach"})  # fmt: skip
    assert [w[3] for w in data["words"]][:2] == ["over", "ten"] and len(
        data["pauses"]
    ) == 1
    assert data["unsure"] == [refine.uid(edit["words"][1])] and len(data["turns"]) == 1
    assert "geheim" not in json.dumps(data) and data["before"] == "davor"
    ids = [w[0] for w in data["words"]]
    assert len(ids) == len(set(ids)) and ids == [w[0] for w in refine.payload(edit, "k0", {})["words"]]  # fmt: skip


# --- a smoothed second start, heard in two halves --------------------------------------


def test_break_inside_one_word_uncovers_the_second_start():
    """The recogniser reads „file format, file formats“ as one long word."""
    words = [{"w": w, "s": a, "e": b, "p": 0.9} for w, a, b in (("every", 1.0, 1.4), ("file", 1.45, 1.7), ("formats,", 1.75, 3.3), ("folders.", 3.35, 3.9))]  # fmt: skip
    db = np.full(450, -60.0)
    for a, b in ((1.0, 2.1), (2.4, 3.9)):
        db[round(a * 100) : round(b * 100)] = -18.0
    assert [i for i, _ in hearing.breaks(words, db, -18.0)] == [2]
    truth = [("every", 1.0, 1.4), ("file", 1.45, 1.7), ("format,", 1.75, 2.1), ("file", 2.4, 2.7), ("formats,", 2.75, 3.3), ("folders.", 3.35, 3.9)]  # fmt: skip

    def hear(a, b):
        return [{"w": w, "s": s, "e": e} for w, s, e in truth if a <= (s + e) / 2 <= b]

    fixed, unclear = hearing.deepen(words, db, -18.0, 4.5, hear)
    assert [w["w"] for w in fixed] == [w for w, _, _ in truth] and not unclear
    # A reading that loses the neighbours proves nothing, the place stays open.
    fixed, unclear = hearing.deepen(words, db, -18.0, 4.5, lambda a, b: [])
    assert [w["w"] for w in fixed] == [w["w"] for w in words] and unclear == [
        [1.75, 3.3]
    ]
    # Ordinary long words without a break are left alone.
    assert hearing.breaks(words, np.full(450, -18.0), -18.0) == []


def test_split_figures_are_one_amount():
    words = [{"w": w, "s": s, "e": s + 0.2} for w, s in (("over", 1.0), ("$10", 1.3), (",000", 1.5), ("a", 1.8), ("month", 2.0))]  # fmt: skip
    assert [w["w"] for w in hearing.whole(words)] == ["over", "$10,000", "a", "month"]
    assert hearing.whole(words)[1]["e"] == 1.7


@pytest.mark.parametrize(
    ("text", "found", "sure"),
    [
        ("We won the match. Can I ask you a question?", "Can I ask you a question?", True),
        ("We won the match. So let me ask you something. What is next?", "So let me ask you something. What is next?", True),
        ("We won the match. But was it worth it?", "But was it worth it?", False),
        ("We won the match, right?", None, None),
        ("How many people? We have four hundred.", None, None),
        ("What did you do?", None, None),
        ("Das war schwer. Darf ich dich etwas fragen?", "Darf ich dich etwas fragen?", True),
        ("We won the match. Next question. How", "Next question. How", True),
        # No full stop was recognised in front of the question.
        ("we won the match and so 0.7 Can I ask you a question?", "Can I ask you a question?", True),
        ("we won the match and so on Can I ask you a question?", "Can I ask you a question?", True),
        ("we never knew why they can ask for more", None, None),
        # A pause inside a question does not cut it in half, a late tag is no question.
        ("That was the end. So what would you 0.7 tell your younger self?", "So what would you tell your younger self?", False),
        ("We built it and it works, 0.7 right?", None, None),
    ],
)  # fmt: skip
def test_new_question_at_the_end_and_a_rhetorical_one(text, found, sure):
    tail = rework.tail_question(said(text))
    assert (tail and tail["text"], tail and tail["sure"]) == (found, sure)
    if tail and not sure:
        # Asked by another voice it opens the next subject, whatever the words are.
        assert rework.tail_question(said(text), [tail["s"] - 0.02])["sure"]


@pytest.mark.parametrize(
    ("hook", "reasons"),
    [
        ("Before age nine", ["wrong_relation"]),
        ("Travelling since nine", []),
        ("At nine he had a plan", []),
        ("His sister ran two shops", []),
        ("His sister had two boats", ["noun"]),
        ("His brother ran two shops", ["person"]),
        ("Rich thanks to two shops", ["cause"]),
        ("Two shops for one trip", []),
    ],
)
def test_opening_keeps_time_relation_noun_person_and_cause(hook, reasons):
    spoken = "Since I was nine my aunt told me to travel. My sister had to run two shops for my trips."
    assert [d["reason"] for d in polish.hook_check(hook, spoken)] == reasons


def test_since_and_ago_are_different_in_german():
    spoken = "Ich programmiere seit acht Jahren."
    assert claims.twisted("Seit acht Jahren dabei", spoken) == []
    assert claims.twisted("Vor acht Jahren aufgehört", spoken)[0]["reason"] == "wrong_relation"  # fmt: skip


def test_highlight_of_an_amount_is_measured_against_the_sound():
    spoken = [{"w": w, "s": s, "e": s + 0.3} for w, s in (("definitely", 3.0), ("over", 3.4), ("$10,000", 3.8), ("per", 4.5))]  # fmt: skip

    def shown(shift):
        return [
            dict(w, s=w["s"] + (shift if w["w"] == "$10,000" else 0)) for w in spoken
        ]

    def sync(words):
        lines = [(w["s"], w["e"], w["w"].upper()) for w in words]
        return [i for i in hearing.compare(spoken, lines, words) if i["kind"] == "sync"]

    assert hearing.leads(spoken, shown(0)) == [] and sync(shown(0)) == []
    assert hearing.leads(spoken, shown(-0.35))[0]["lead"] == pytest.approx(0.35)
    assert sync(shown(-0.35)) == [], "noted, not a fault"
    assert sync(shown(-0.9))[0]["ahead"] == pytest.approx(0.9)
    # Said twice close together: no assignment is guessed.
    double = spoken + [dict(spoken[2], s=5.2, e=5.5)]
    assert hearing.leads(double, shown(-0.35)) == []
