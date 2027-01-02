"""Automatic selection: coverage, rating in packets, rounds and reasons. No media, no network.

The simulated provider answers from the schema and the payload it really receives, so a
test shows which passages reach the rating at all.
"""

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from . import accounts, ai, briefing, costs, cutlist, evidence, media, providers, search
from .accounts import Problem
from .app import Action, Studio, new_job
from .test_cloud import KEY, Shuffle, answer, charges
from .work import Stop

OWN = {"id": "local", "name": "Lokaler Schnitt"}


def talk(*paragraphs, start=1.0, word=0.4, pause=1.6):
    """Words with measured times. Every paragraph is one topic, a pause separates them."""
    words, t = [], start
    for text in paragraphs:
        for token in text.split():
            words.append(
                {"w": token, "s": round(t, 3), "e": round(t + word * 0.85, 3), "p": 0.9}
            )
            t += word
        t += pause
    return words


def topic(mark, sentences=8, question=False):
    """About 30 seconds on one subject. Every word belongs to this subject only."""
    first = f"Warum gilt {mark}eins als {mark}zwei für {mark}drei? " if question else ""
    return first + " ".join(
        f"{mark}{n}a {mark}{n}b zeigt {mark}{n}c und {mark}{n}d ganz {mark}{n}e {mark}{n}f."
        for n in range(sentences)
    )


def fill(schema, defs=None):
    """A valid neutral value for every required field, whatever the schema version is."""
    defs = defs or schema.get("$defs", {})
    if "$ref" in schema:
        return fill(defs[schema["$ref"].split("/")[-1]], defs)
    if "enum" in schema:
        return schema["enum"][0]
    if "anyOf" in schema:
        return fill(schema["anyOf"][0], defs)
    kind = schema.get("type")
    if kind == "object":
        return {k: fill(v, defs) for k, v in schema["properties"].items()}
    return {"string": "", "boolean": True, "integer": schema.get("minimum", 0), "number": 0, "array": []}[kind]  # fmt: skip


class Judge:
    """Simulated text model. `rules` maps a marker word to the rating of passages with it."""

    def __init__(self, rules, topics=None):
        self.rules, self.topics = rules, topics
        self.calls, self.seen, self.sections = [], [], []

    def __call__(self, request):
        body = json.loads(request.content)
        form = body["text"]["format"]
        payload = json.loads(body["input"][1]["content"][0]["text"])
        self.calls.append((form["name"], payload))
        if form["name"] == "Ratings":
            self.seen.append([c["text"] for c in payload["candidates"]])
            item = form["schema"]["$defs"]["Rating"]
            value = {
                "ratings": [
                    fill(item, form["schema"]["$defs"])
                    | dict(opening=3, ending=3, relevance=3, clarity=3, reason="ok")
                    | self.rate(c)
                    | {"id": c["id"]}
                    for c in payload["candidates"]
                ]
            }
        elif form["name"] == "Topics":
            self.sections.append(payload)
            value = {"topics": self.topics(payload) if self.topics else []}
        else:
            value = fill(form["schema"])
        return httpx.Response(200, json=answer(value, len(self.calls)))

    def rate(self, candidate):
        for mark, rating in self.rules.items():
            if mark in candidate["text"]:
                return rating(candidate) if callable(rating) else rating
        return {}


NO = dict(use=False, standalone=False, reason="Ohne Vorwissen unverständlich.")
GOOD = dict(opening=4, ending=4, relevance=4, clarity=4, reason="Gute Aussage.")
BEST = dict(opening=5, ending=5, relevance=5, clarity=5, reason="Starke Geschichte.")


def prepare(tmp_path, monkeypatch, words, judge, seconds=None, tasks=("select",), allow=("text",), **extra):  # fmt: skip
    """A studio with a simulated provider and a recording that consists of `words`."""
    monkeypatch.setattr(accounts.Vault, "cipher", Shuffle())
    studio = Studio(tmp_path)
    studio.ai.adapters["openai"] = providers.OpenAI(httpx.MockTransport(judge))
    studio.ai.sleep = lambda _: None
    studio.ai.secret("openai", "set", KEY)
    limit = {"amount": 5, "currency": "usd", "period": "month", "confirmed": True}
    studio.quick("limit", "", limit)
    chosen = {t: {"provider": "openai", "model": "gpt-transcribe" if t == "transcribe" else "gpt-5.4-mini"} for t in tasks}  # fmt: skip
    for task in {"topics", "spelling", "draft", "refine"} & set(ai.TASKS) - set(tasks):
        # Never ask a model server that happens to run on this computer.
        chosen[task] = {"provider": "none", "model": ""}
    studio.quick("ai", "", {"enabled": True, "allow": {k: True for k in allow}, "tasks": chosen})  # fmt: skip
    length = seconds or words[-1]["e"] + 1
    info = SimpleNamespace(width=1920, height=1080, has_audio=True, duration=length, fps=30)  # fmt: skip
    monkeypatch.setattr(media.ff, "probe", lambda _: info)
    monkeypatch.setattr(media.ff, "audio_energy_per_second", lambda _: [])
    heard = {"words": words, "model": "small", "mode": "Sprache"}
    monkeypatch.setattr(media, "recognize", Mock(return_value=heard))
    job = new_job(OWN)
    job.update(low=20, high=35, rights=True, use_ai=True, speaker_zoom=False, count=1, **extra)  # fmt: skip
    folder = studio.allocate(job)
    (folder / "source.mp4").write_bytes(b"x")
    return studio, job, folder


def test_best_admissible_candidate_wins_for_one_clip(tmp_path, monkeypatch):
    """The locally strongest passage is unusable. The run has to look at the others."""
    words = talk(topic("alpha", question=True), topic("beta"), topic("gamma"))
    judge = Judge({"alpha": NO, "beta": GOOD, "gamma": BEST})
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge)
    plan = studio.analyse(job, folder, None)
    reached = " ".join(t for packet in judge.seen for t in packet)
    assert all(mark in reached for mark in ("alpha", "beta", "gamma"))
    assert len(plan["clips"]) == 1 and "gamma" in plan["clips"][0]["text"]
    assert plan["clips"][0]["why"] == "Starke Geschichte."


def test_failed_first_round_is_followed_by_other_passages(tmp_path, monkeypatch):
    """Everything of the first round is refused, a later round holds the one good story."""
    bad = [topic(f"alpha{chr(97 + n)}", question=True) for n in range(14)]
    words = talk(*bad, topic("gamma"))
    judge = Judge({"alpha": NO, "gamma": BEST})
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge)
    plan = studio.analyse(job, folder, None)
    first = " ".join(judge.seen[0])
    assert "gamma" not in first, "the local order really puts it behind the first round"
    assert len(plan["clips"]) == 1 and "gamma" in plan["clips"][0]["text"]


# --- search over the whole transcript -------------------------------------------------


def section_topics(mark, n=0, size=7):
    """Topic answers: the sentences with this marker in a section, if it has any."""

    def find(payload):
        rows = payload["before"] + payload["sentences"] + payload["after"]
        ids = [r[0] for r in rows if mark in r[2]]
        if not ids:
            return []
        part = ids[n : n + size]
        return [dict(first=part[0], last=part[-1], evidence=part[1:3], topic="Fund", statement="Kern.", strength=5)]  # fmt: skip

    return find


@pytest.mark.parametrize("place", [0, 7, 19])
def test_topic_is_found_at_the_start_a_border_and_the_end(tmp_path, monkeypatch, place):
    """The local score puts the story last. Only the topic search brings it to the rating early."""
    subjects = [topic(f"alpha{chr(97 + n)}", question=True) for n in range(20)]
    subjects[place] = topic("gamma").replace(".", ";").replace("gamma7f;", "gamma7f.")
    subjects[place] = subjects[place].replace("gamma3f;", "gamma3f.")
    words = talk(*subjects)
    judge = Judge({"alpha": NO, "gamma": BEST}, section_topics("gamma", size=9))
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge, tasks=("select", "topics"))  # fmt: skip
    plan = studio.analyse(job, folder, None)
    assert "gamma" in plan["clips"][0]["text"] and job["search"]["rounds"] == 1
    assert "KI-Themensuche" in plan["clips"][0]["origin"]
    assert job["search"]["coverage"] == 1.0 and job["search"]["sections"]["done"] > 2


def test_sections_cover_every_sentence_once_and_overlap():
    words = cutlist.label(talk(*[topic(f"t{n}x") for n in range(30)]))
    sentences = cutlist.segments(words)
    parts = search.sections(sentences)
    cores = [k for p in parts for k in range(p["core"][0], p["core"][1] + 1)]
    assert cores == list(range(len(sentences)))
    for a, b in zip(parts, parts[1:], strict=False):
        assert a["to"] > a["core"][1] and b["from"] < b["core"][0], (
            "context on both sides"
        )
        # The border lies at the pause between two subjects, not inside one.
        end, start = sentences[a["core"][1]], sentences[b["core"][0]]
        assert start["words"][0]["s"] - end["words"][-1]["e"] > 1
        assert search._clock(sentences, *a["core"]) <= search.SECTION[1]
    assert search.covered(sentences, parts) == 1.0
    assert 0 < search.covered(sentences, parts[:1]) < 0.5
    # A limited budget reads sections over the whole length instead of only the beginning.
    few = search.spread(parts, 3)
    assert few[0] is parts[0] and few[-1] is parts[-1] and len(few) == 3


def test_invented_and_swapped_sentences_are_refused_with_a_reason():
    words = cutlist.label(talk(topic("a"), topic("b"), topic("c")))
    sentences = cutlist.segments(words)
    part = search.sections(sentences)[0]
    ids = [s["id"] for s in sentences]

    def answer_of(first, last, *evidence):
        return cutlist.Topics(topics=[dict(first=first, last=last, evidence=evidence, topic="T", statement="S", strength=3)])  # fmt: skip

    for bad in (answer_of("sffffffffff", ids[3]), answer_of(ids[5], ids[2]), answer_of(ids[1], ids[3], ids[9])):  # fmt: skip
        good, refused = search.found(bad, part, sentences, 10, 30)
        assert not good and refused[0]["code"] == "invalid" and refused[0]["reason"]
    # Too short: completed with whole sentences, never with silence. Too long even in its core: refused.
    good, _ = search.found(answer_of(ids[1], ids[2]), part, sentences, 20, 35)
    size = good[0]["end"] - good[0]["start"]
    assert 20 <= size <= 35 and good[0]["words"][-1]["w"].endswith(".")
    assert good[0]["end"] - good[0]["words"][-1]["e"] <= 0.2
    _, refused = search.found(answer_of(ids[0], ids[7], ids[0], ids[7]), part, sentences, 5, 9)  # fmt: skip
    assert refused[0]["code"] == "length"


def test_fifty_candidates_in_packets_give_three_clips(tmp_path, monkeypatch):
    """Ten wanted, three good: packets within the limits, one ranking, no filling up."""
    names = [f"m{chr(97 + n // 26)}{chr(97 + n % 26)}q" for n in range(60)]
    words = talk(*[topic(n) for n in names])
    good = {names[50]: GOOD, names[7]: BEST, names[31]: GOOD}

    def rating(candidate):
        # A passage that only reaches into a good subject from the one before is none.
        return next((r for m, r in good.items() if candidate["text"].startswith(m)), NO)

    judge = Judge({"q": rating})
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge)
    job["count"] = 10
    plan = studio.analyse(job, folder, None)
    assert [names.index(c["text"].split()[0][:-2]) for c in plan["clips"]] == [
        7,
        31,
        50,
    ]
    asked = [c["id"] for name, p in judge.calls for c in p["candidates"]]
    assert len(asked) == len(set(asked)) >= 50, "ids are unique over all packets"
    assert all(len(p["candidates"]) <= 20 for _, p in judge.calls)
    for _, payload in judge.calls:
        body = json.dumps(payload, ensure_ascii=False).encode()
        assert len(body) < costs.CATALOG.models["gpt-5.4-mini"].max_input
    assert job["search"]["chosen"] == 3 and job["search"]["wanted"] == 10
    assert "10 Clips angefordert" in job["search"]["sentence"]


def test_everything_refused_keeps_the_report_and_the_recording(tmp_path, monkeypatch):
    words = talk(topic("alpha"), topic("beta"), topic("delta"))
    judge = Judge({"alpha": NO, "beta": dict(use=False, reason="Werbliche Aussage."), "delta": dict(use=False, faithful=False, reason="Die Einschränkung fehlt.")})  # fmt: skip
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge)
    with pytest.raises(Problem, match="ausgewählt"):
        studio.render(job)
    assert job["phase"] == "failed" and (folder / "source.mp4").exists()
    assert job["wanted"] == 1, "the interface finds the report by this"
    report = studio.report_of(job)
    codes = {r["code"] for r in report["rows"]}
    assert {"context", "editorial", "faithful"} <= codes and job["search"][
        "chosen"
    ] == 0
    assert re.search(r"\d benötig(?:t|en) Kontext", job["search"]["sentence"])
    assert "gesamte" not in job["error"] and "Material" not in job["error"]
    assert all(
        r["start"] < r["end"] and r["reason"] for r in report["rows"] if r["span"]
    )
    # Nothing was sent twice, and the run ended by itself.
    sent = [c["text"] for name, p in judge.calls if name == "Ratings" for c in p["candidates"]]  # fmt: skip
    assert len(sent) == len(set(sent)) <= 2 * search.target(1)

    # The same answers are reused when the limits change, only new passages cost anything.
    heard, before = media.recognize.call_count, len(charges(studio))
    studio.action(Action(action="search_again", job=job["id"], data={"low": 20, "high": 35, "count": 2}))  # fmt: skip
    assert job["phase"] == "waiting" and job["count"] == 2
    with pytest.raises(Problem):
        studio.render(job)
    assert media.recognize.call_count == heard, "the transcript is not recognised again"
    sent = [c["text"] for name, p in judge.calls if name == "Ratings" for c in p["candidates"]]  # fmt: skip
    assert len(sent) == len(set(sent)), "no passage is paid for again"
    assert len(charges(studio)) <= before + 1 and studio.ai.usage[job["id"]]["select"]["hits"] >= 3  # fmt: skip

    # A passage taken by hand becomes a draft with the objection of the model.
    row = next(r for r in studio.report_of(job)["rows"] if r["code"] == "faithful")
    studio.action(Action(action="take_passages", job=job["id"], data={"ids": [row["id"]]}))  # fmt: skip
    plan = studio.saved_plan(job, folder)
    assert "delta" in plan["clips"][0]["text"] and "Einschränkung" in plan["clips"][0]["doubt"]  # fmt: skip


def test_missing_answer_is_added_within_the_limits(tmp_path, monkeypatch):
    """A refused passage that only lacks its question gets it, and nothing identical is sent again."""
    text = "Warum hast du omega aufgegeben? " + topic("omega", 5)
    words = talk(text, pause=3)

    def rating(candidate):
        if candidate["text"].startswith("Warum"):
            return BEST
        return dict(NO, missing="before")

    judge = Judge({"omega": rating})
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge)
    job.update(low=12, high=16)
    plan = studio.analyse(job, folder, None)
    assert plan["clips"][0]["text"].startswith("Warum hast du omega")
    sent = [c["text"] for _, p in judge.calls for c in p["candidates"]]
    assert len(sent) == len(set(sent))


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.ReadTimeout("x"), "timeout"),
        (httpx.Response(200, json=answer({"ratings": "falsch"})), "invalid"),
        (httpx.Response(401, json={"error": {"code": "invalid_api_key"}}), "provider"),
    ],
)
def test_failures_keep_their_class_and_never_count_as_checked(tmp_path, monkeypatch, response, code):  # fmt: skip
    words = talk(topic("alpha"), topic("beta"), topic("delta"))
    calls = []

    def provider(request):
        calls.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    studio, job, folder = prepare(tmp_path, monkeypatch, words, provider)
    plan = studio.analyse(job, folder, None)
    rows = studio.report_of(job)["rows"]
    assert {r["code"] for r in rows if r["decision"] == "unrated"} == {code}
    clip = plan["clips"][0]
    assert (
        clip["rating"] is None
        and clip["unrated"]
        and "ohne KI-Bewertung" in clip["why"]
    )
    assert "Bewertet" not in plan["ranker"] and job["selection_warning"]
    assert len(calls) <= 8, "no endless repetition"


def test_budget_and_consent_stop_before_anything_is_sent(tmp_path, monkeypatch):
    words = talk(topic("alpha"), topic("beta"))
    judge = Judge({})
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge, tasks=("select", "topics"))  # fmt: skip
    job["ai_cap"] = 5
    plan = studio.analyse(job, folder, None)
    assert not judge.calls and plan["clips"][0]["unrated"]
    report = studio.report_of(job)
    assert {r["code"] for r in report["rows"] if r["decision"] == "unrated"} == {
        "budget"
    }
    assert (
        any("Ausgabenlimit" in n for n in report["notes"]) and report["coverage"] == 0
    )
    assert report["cost"] == 0 and not report["requests"]
    # Text not released: another reason, again without a request.
    studio.quick("ai", "", {**{k: studio.data["ai"][k] for k in ("enabled", "tasks")}, "allow": {"text": False}})  # fmt: skip
    other = dict(new_job(OWN), low=20, high=35, rights=True, use_ai=True, count=1)
    folder = studio.allocate(other)
    (folder / "source.mp4").write_bytes(b"x")
    studio.data["jobs"].insert(0, other)
    studio.analyse(other, folder, None)
    assert not judge.calls
    assert {r["code"] for r in studio.report_of(other)["rows"] if r["decision"] == "unrated"} == {"consent"}  # fmt: skip


def test_refused_passage_cannot_return_unrated():
    def at(a, b, **kw):
        return dict(start=a, end=b, **kw)

    refused = [at(100, 140)]
    assert search.tainted(at(104, 144), refused) and search.tainted(
        at(90, 125), refused
    )
    assert not search.tainted(at(130, 170), refused)


def test_answers_are_sorted_by_known_ids_only():
    def item(uid, **kw):
        return SimpleNamespace(id=uid, **kw)

    one, two = item("c01", v=1), item("c02", v=1)
    given, missing, notes = search.answers([one, two, item("c99", v=1), item("c02", v=2)], ["c01", "c02", "c03"])  # fmt: skip
    assert list(given) == ["c01"] and missing == ["c02", "c03"] and len(notes) == 2


def test_number_of_clips_reuses_transcript_and_topics(tmp_path, monkeypatch):
    """Another wanted number changes neither the recognition nor the paid topic answers."""
    words = talk(*[topic(f"{m}x") for m in ("alpha", "beta", "delta", "gamma")] * 1)
    judge = Judge({}, section_topics("gamma"))
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge, tasks=("select", "topics"))  # fmt: skip
    studio.analyse(job, folder, None)
    first = [n for n, _ in judge.calls]
    job["count"] = 3
    studio.analyse(job, folder, None)
    assert media.recognize.call_count == 1
    assert [n for n, _ in judge.calls].count("Topics") == first.count("Topics")
    assert studio.ai.usage[job["id"]]["topics"]["hits"] >= 1
    # Other campaign rules make the stored answers of this campaign outdated.
    job["brief_id"] = "neues-profil"
    studio.analyse(job, folder, None)
    assert [n for n, _ in judge.calls].count("Topics") == 2 * first.count("Topics")


def test_interrupted_search_continues_with_missing_requests_only(tmp_path, monkeypatch):
    words = talk(*[topic(f"t{chr(97 + n)}x") for n in range(20)])
    judge = Judge({"t": NO}, section_topics("tbx"))
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge, tasks=("select", "topics"))  # fmt: skip
    original, count = studio.checkpoint, []

    def checkpoint(j=None):
        count.append(1)
        if len(count) == 6:
            studio.quick("halt", "", {"on": True})
        original(j)

    monkeypatch.setattr(studio, "checkpoint", checkpoint)
    studio.ai.checkpoint = checkpoint
    with pytest.raises(Stop):
        studio.analyse(job, folder, None)
    sent = len(judge.calls)
    assert 0 < sent < 8
    studio.quick("halt", "", {"on": False})
    with pytest.raises(Problem):
        studio.analyse(job, folder, None)
    bodies = [json.dumps(c, sort_keys=True) for c in judge.calls]
    assert len(bodies) == len(set(bodies)) > sent, (
        "no request is sent or paid for twice"
    )
    assert all(c["status"] == "settled" for c in charges(studio))


def test_parallel_callers_pay_once(tmp_path, monkeypatch):
    words = talk(topic("alpha"))
    judge = Judge({})
    studio, job, _ = prepare(tmp_path, monkeypatch, words, judge)
    slow = threading.Event()
    real = studio.ai.adapters["openai"].complete

    def complete(*args):
        slow.wait(0.2)
        return real(*args)

    studio.ai.adapters["openai"].complete = complete
    with ThreadPoolExecutor(4) as pool:
        done = [pool.submit(studio.ai.ask, "select", "S", {"candidates": []}, cutlist.Ratings, job=job) for _ in range(4)]  # fmt: skip
        assert all(d.result() for d in done)
    assert len(judge.calls) == 1 and len(charges(studio)) == 1


def test_text_consent_never_sends_sound(tmp_path, monkeypatch):
    """The former second recognition sent the whole recording when nothing was marked."""
    words = talk(topic("alpha"), topic("gamma"))
    heard = []

    def provider(request):
        if "audio" in str(request.url):
            heard.append(request)
            return httpx.Response(200, json={"text": "", "usage": {"seconds": 30}})
        return judge(request)

    judge = Judge({"alpha": NO, "gamma": BEST})
    cuts = Mock(return_value=b"ton")
    monkeypatch.setattr(media, "sound_clip", cuts)
    studio, job, folder = prepare(tmp_path, monkeypatch, words, provider, tasks=("select", "transcribe"))  # fmt: skip
    studio.analyse(job, folder, None)
    assert not heard and "nicht freigegeben" in job["hearing"]["warning"]
    # Sound of selected passages released: only the chosen passage leaves, after the selection.
    config = {k: studio.data["ai"][k] for k in ("enabled", "tasks")}
    studio.quick("ai", "", {**config, "allow": {"text": True, "audio": True}})
    job.pop("heard_as")
    cuts.reset_mock()
    plan = studio.analyse(job, folder, None)
    clip = plan["clips"][0]
    assert len(heard) == 1 and cuts.call_args.args[1:] == (clip["start"], clip["end"])
    assert job["hearing"]["seconds"] <= 35 and not job["hearing"]["whole"]
    # Only the separate consent for a whole recording allows more.
    studio.quick("ai", "", {**config, "allow": {"text": True, "audio": True, "recording": True}})  # fmt: skip
    other = dict(job, id="f" * 32)
    other.pop("heard_as")
    folder = tmp_path / other["id"]
    folder.mkdir()
    cuts.reset_mock()
    studio.analyse(other, folder, None)
    assert cuts.call_args.args[1] == 0.0 and other["hearing"]["whole"]


def test_upgrade_keeps_the_former_consent(tmp_path, monkeypatch):
    """Settings of an earlier version: new tasks stay local, whole recordings stay here."""
    studio, _, _ = prepare(tmp_path, monkeypatch, talk(topic("a")), Judge({}))
    stored = {k: v for k, v in studio.data["ai"].items()}
    stored["tasks"] = {"select": stored["tasks"]["select"]}
    stored["allow"] = {"text": True, "audio": True}
    studio.save(studio.data, ai=stored)
    assert studio.ai.external("select")
    assert not studio.ai.external("topics") and not studio.ai.external("refine")
    assert not studio.ai.whole_recording()
    view = studio.state()["ai_view"]
    assert {"topics", "refine"} <= {t["id"] for t in view["tasks"]} and not view["allow"]["recording"]  # fmt: skip
    # Saved without this consent, an earlier version can still read the settings.
    studio.quick("ai", "", {"enabled": True, "allow": dict(view["allow"]), "tasks": stored["tasks"]})  # fmt: skip
    assert "recording" not in studio.data["ai"]["allow"]


# --- chosen, empty and restricted lists --------------------------------------------------


RANGES = [
    {"start": "00:10", "end": "00:40", "label": "Eins", "note": "", "selected": False},
    {"start": "01:10", "end": "01:42", "label": "Zwei", "note": "", "selected": False},
]


def attached(selection, **rules):
    values = briefing.DEFAULT.model_dump() | {"low": 20, "high": 35, "file_only": False} | rules  # fmt: skip
    active = {"id": "r", "version": "v", "rules": values, "logo": "", "offset": 2, "ranges": RANGES}  # fmt: skip
    job = dict(new_job({"id": "c", "name": "K"}), low=20, high=35, count=1, language="de")  # fmt: skip
    briefing.attach(job, active, "r", selection, True)
    return job


def test_empty_and_disabled_list_take_the_same_path():
    off, empty_ = attached(""), attached(json.dumps(RANGES))
    drop = ("id", "key", "created")
    assert {k: v for k, v in off.items() if k not in drop} == {k: v for k, v in empty_.items() if k not in drop}  # fmt: skip
    assert "cuts" not in off and "allowed" not in off and media.spans(off, 500) == []
    chosen = attached(json.dumps([dict(RANGES[1], selected=True), dict(RANGES[0], selected=True)]))  # fmt: skip
    assert [c["start"] for c in chosen["cuts"]] == [72, 12], "order and offset stay"
    assert chosen["count"] == 2


def test_released_ranges_hold_without_a_selection(tmp_path, monkeypatch):
    job = attached("", ranges_only=True)
    assert job["allowed"] == [[12, 42], [72, 104]]
    with pytest.raises(Problem, match="außerhalb"):
        attached(json.dumps([dict(RANGES[0], end="00:44", selected=True)]), ranges_only=True)  # fmt: skip
    text = "Only the following timestamps may be used.\n| Idee | 00:10-00:40 |"
    assert evidence.requirements(text)["ranges_only"]
    assert "ranges_only" not in evidence.requirements(
        "Ideas with timestamps: 00:10-00:40"
    )

    words = talk(topic("alpha"), topic("beta"), topic("gamma"), topic("delta"))
    judge = Judge({"gamma": GOOD, "alpha": BEST}, section_topics("alpha"))
    studio, run, folder = prepare(tmp_path, monkeypatch, words, judge, tasks=("select", "topics"))  # fmt: skip
    a, b = (next(w["s"] for w in words if w["w"].startswith(m)) for m in ("gamma", "delta"))  # fmt: skip
    run.update(allowed=[[a - 0.5, b - 0.5]])
    inside = [w for w in words if a - 0.5 <= w["s"] < b - 0.5]
    media.recognize.return_value["words"] = inside
    plan = studio.analyse(run, folder, None)
    clip = plan["clips"][0]
    assert a - 0.5 <= clip["start"] and clip["end"] <= b and "gamma" in clip["text"]
    sent = json.dumps([p for _, p in judge.calls], ensure_ascii=False)
    assert "alpha" not in sent, "nothing outside of the released ranges is sent"


def test_marked_ranges_are_rated_but_never_replaced(tmp_path, monkeypatch):
    """The person chose. A doubt is shown, other parts of the recording are neither read nor sent."""
    words = talk(topic("alpha"), topic("beta"), topic("gamma"))
    times = [next(w["s"] for w in words if w["w"].startswith(m)) for m in ("beta", "alpha")]  # fmt: skip
    cuts = [{"start": round(t - 0.2, 2), "end": round(t + 29, 2), "label": m, "note": ""} for t, m in zip(times, ("B", "A"), strict=True)]  # fmt: skip
    advice = []

    def rating(candidate):
        ids = list(candidate["available"])
        advice.append(ids)
        return dict(GOOD, segments=ids[1:])

    judge = Judge({"alpha": NO, "beta": rating})
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge, tasks=("select", "topics"))  # fmt: skip
    job.update(cuts=cuts, count=2)
    plan = studio.analyse(job, folder, None)
    assert [(c["start"], c["end"]) for c in plan["clips"]] == [(c["start"], c["end"]) for c in cuts]  # fmt: skip
    assert "unverständlich" in plan["clips"][1]["doubt"] and not plan["clips"][0].get("doubt")  # fmt: skip
    assert plan["clips"][0]["advice"]["start"] > cuts[0]["start"] + 1
    assert [n for n, _ in judge.calls] == ["Ratings"], "no search over the rest"
    assert "gamma" not in json.dumps(
        [p["candidates"][0]["text"] for _, p in judge.calls]
    )
    assert media.recognize.call_args.args[1]["cuts"] == cuts


# --- ranking ---------------------------------------------------------------------------


def test_grid_adds_up_and_names_its_evidence():
    words = cutlist.label(talk(topic("alpha")))
    sentences = cutlist.segments(words)
    clip = search.passage(sentences, 1, 5)
    grounds = [cutlist.Ground(criterion="opening", segment=sentences[1]["id"], note="Zahl im ersten Satz")]  # fmt: skip
    best = dict(id="c", use=True, standalone=True, faithful=True, missing="", opening=5, ending=5, relevance=5, clarity=5, statement=5,
                duplicate_of="", reason="r", grounds=grounds, segments=[])  # fmt: skip
    score, parts = cutlist.points(cutlist.Rating(**best), clip, sentences, words)
    assert sum(w for _, w in cutlist.WEIGHTS.values()) == 100
    assert sum(p["of"] for p in parts) == pytest.approx(100, abs=0.2)
    assert 90 <= score <= 100 and {p["name"] for p in parts} == set(cutlist.WEIGHTS)
    part = next(p for p in parts if p["name"] == "opening")
    assert part["points"] == 15 and part["quote"] == sentences[1]["text"][:140]
    worst = cutlist.Rating(**best | dict(opening=1, ending=1, relevance=1, clarity=1, statement=1))  # fmt: skip
    assert cutlist.points(worst, clip, sentences, words)[0] <= 10
    # Own recordings have no campaign to relate to. The other criteria fill the 100 points.
    _, parts = cutlist.points(cutlist.Rating(**best), clip, sentences, words, campaign=False)  # fmt: skip
    assert "relevance" not in {p["name"] for p in parts}
    assert sum(p["of"] for p in parts) == pytest.approx(100, abs=0.3)


def test_ties_are_stable_and_overlaps_go():
    def item(uid, a, b, score, text):
        return {"uid": uid, "start": a, "end": b, "points": score, "text": text, "rating": None}  # fmt: skip

    good = [item("c3", 200, 230, 70, "drei"), item("c1", 0, 30, 70, "eins"), item("c2", 20, 50, 80, "zwei"), item("c4", 300, 330, 10, "vier")]  # fmt: skip
    chosen, left = cutlist.choose(good, 2)
    assert [c["uid"] for c in chosen] == ["c2", "c3"]
    assert {c["uid"]: c["code"] for c in left} == {"c1": "overlap", "c4": "surplus"}
    assert cutlist.choose(good[::-1], 2)[0] == chosen


def test_wanted_number_and_search_width():
    assert [search.target(n) for n in (1, 3, 5, 10)] == [10, 15, 25, 50]


# --- orders that go on after an empty result -------------------------------------------


def fake_render(studio, monkeypatch, stop_at=None):
    """Produce without media. `stop_at`: cancel the order before this clip."""
    made = []

    def produce(head, item, clip, *_):
        made.append(item["id"])
        if len(made) == stop_at:
            studio.cancelled.add(head["id"])
            studio.checkpoint()
        studio.folder(item).mkdir(exist_ok=True)
        item.update(
            fingerprint=item["id"],
            range=[clip["start"], clip["end"]],
            text=clip["text"],
        )
        return ""

    monkeypatch.setattr(studio, "produce", produce)
    return made


def drain(studio, most=8):
    """Let the work list run until it is empty. More steps than `most` would be a loop."""
    for n in range(most):
        step = studio.next_step(0)
        if not step:
            return n
        try:
            step[0](*step[1:])
        except Problem:
            pass
    raise AssertionError("the work list never gets empty")


def test_another_choice_replaces_the_unfinished_one(tmp_path, monkeypatch):
    """Cancelled drafts of an earlier choice neither loop nor damage a finished clip."""
    words = talk(topic("alpha"), topic("beta"), topic("delta"), pause=6)
    judge = Judge({"a": NO})
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge)
    with pytest.raises(Problem):
        studio.render(job)
    rows = sorted((r for r in studio.report_of(job)["rows"] if r["span"]), key=lambda r: r["start"])  # fmt: skip
    first = rows[0]
    second = next(r for r in rows if r["start"] >= first["end"])
    fake_render(studio, monkeypatch, stop_at=1)
    studio.action(Action(action="take_passages", job=job["id"], data={"ids": [first["id"], second["id"]]}))  # fmt: skip
    drain(studio)
    assert job["phase"] == "failed" and len(studio.data["jobs"]) == 2
    fake_render(studio, monkeypatch)
    studio.action(Action(action="take_passages", job=job["id"], data={"ids": [second["id"]]}))  # fmt: skip
    asked = len(judge.calls)
    assert (
        drain(studio) == 1 and job["phase"] == "preview" and len(judge.calls) == asked
    )
    assert len(studio.data["jobs"]) == 1

    # Cancelled again and searched with another number: every new clip is produced.
    studio.save(job, phase="failed")
    judge.rules = {"a": GOOD}
    with studio.store.transaction() as db:
        db.execute("delete from answers")  # the refusals would be reused otherwise
    made = fake_render(studio, monkeypatch)
    (folder / "source.mp4").write_bytes(b"x")
    studio.action(Action(action="search_again", job=job["id"], data={"low": 20, "high": 34, "count": 2}))  # fmt: skip
    drain(studio)
    assert (
        len(made)
        == 2
        == len([j for j in studio.data["jobs"] if j["phase"] == "preview"])
    )


def test_unsuitable_limits_are_no_dead_end(tmp_path, monkeypatch):
    words = talk(topic("alpha"), topic("beta"))
    studio, job, _ = prepare(tmp_path, monkeypatch, words, Judge({"a": NO}))
    with pytest.raises(Problem):
        studio.render(job)
    studio.action(Action(action="search_again", job=job["id"], data={"low": 150, "high": 180}))  # fmt: skip
    drain(studio)
    assert job["phase"] == "failed" and job["search"]["chosen"] == 0
    studio.action(Action(action="search_again", job=job["id"], data={"low": 20, "high": 35}))  # fmt: skip
    assert job["phase"] == "waiting"


def test_delivered_captions_outside_released_ranges_stay_here(tmp_path, monkeypatch):
    """An SRT holds the whole talk. Neither search nor rating may send its unreleased part."""
    words = talk(topic("alpha"), topic("beta"), topic("gamma"), topic("delta"))
    judge = Judge({"gamma": GOOD})
    studio, job, folder = prepare(tmp_path, monkeypatch, words, judge, tasks=("select", "topics"))  # fmt: skip
    a, b = (next(w["s"] for w in words if w["w"].startswith(m)) for m in ("gamma", "delta"))  # fmt: skip
    job["allowed"] = [[a - 0.5, b - 0.5]]
    plan = studio.analyse(job, folder, None)
    sent = json.dumps([p for _, p in judge.calls], ensure_ascii=False)
    assert "gamma" in sent and not any(m in sent for m in ("alpha", "beta", "delta"))
    assert plan["clips"][0]["window"] == job["allowed"][0], "a later recut stays inside as well"  # fmt: skip
    job.update(phase="preview", range=[a, b], window=None)
    with pytest.raises(Problem, match="erlaubten"):
        studio.recut(job, {"start": a - 10, "end": a + 15})


def test_long_released_range_does_not_inflate_the_request():
    words = cutlist.label(talk(*[topic(f"t{n}x") for n in range(60)]))
    sentences = cutlist.segments(words)
    clip = search.passage(sentences, 200, 206)
    free = cutlist.payload([cutlist.attach(clip, words)], words, {}, sentences)[0]
    bound = cutlist.payload([cutlist.attach(dict(clip, window=[0, 99999]), words)], words, {}, sentences)[0]  # fmt: skip
    assert len(json.dumps(bound)) == len(json.dumps(free))


def test_paid_second_recognition_is_kept_and_complete(tmp_path, monkeypatch):
    """Corrected words reach the stored transcript, also when one word became two at the end."""
    words = talk("Wir zahlen heute genau twenty k. " + topic("omega", 6))
    assert cutlist.merge_text(cutlist.label([dict(w) for w in words[:6]]), "Wir zahlen heute genau twenty thousand dollars.")[1]  # fmt: skip
    part = cutlist.label([dict(w) for w in words[:6]])
    clip = {"start": 0, "end": 5, "words": part, "text": ""}
    fresh, _ = cutlist.merge_text(
        part, "Wir zahlen heute genau twenty thousand dollars."
    )
    assert cutlist.attach(clip, fresh)["text"].endswith("twenty thousand dollars.")
    assert all(w["ids"] for w in fresh)

    judge = Judge({"omega": BEST})
    spoken = " ".join(w["w"] for w in words).replace("omega0a", "Omegas")

    def provider(request):
        if "audio" in str(request.url):
            return httpx.Response(200, json={"text": spoken, "usage": {"seconds": 30}})
        return judge(request)

    monkeypatch.setattr(media, "sound_clip", Mock(return_value=b"ton"))
    studio, job, folder = prepare(tmp_path, monkeypatch, words, provider, tasks=("select", "transcribe"), allow=("text", "audio"))  # fmt: skip
    plan = studio.analyse(job, folder, None)
    stored = " ".join(w["w"] for w in studio.store.transcript(job["id"]))
    assert "Omegas" in plan["clips"][0]["text"] and "Omegas" in stored


def test_find_at_the_edge_of_a_released_range_counts(tmp_path, monkeypatch):
    """The breath in front of the first word may not push a find out of its range."""
    for gap in (0.0, 0.03, 0.07):
        words = talk(topic("alpha"), topic("gamma"), topic("delta"))
        root = tmp_path / str(gap)
        root.mkdir()
        judge = Judge({"gamma": BEST}, section_topics("gamma", size=8))
        studio, job, folder = prepare(root, monkeypatch, words, judge, tasks=("select", "topics"))  # fmt: skip
        part = [w for w in words if w["w"].startswith("gamma") or words.index(w) in range(56, 112)]  # fmt: skip
        job["allowed"] = [[round(part[0]["s"] - gap, 2), part[-1]["e"] + 0.1]]
        clip = studio.analyse(job, folder, None)["clips"][0]
        a, b = job["allowed"][0]
        assert a <= clip["start"] and clip["end"] <= b and clip["window"] == [a, b]


def test_a_model_never_leaves_fewer_clips_than_the_local_rules(tmp_path, monkeypatch):
    words = talk(topic("alpha"), topic("beta"))
    got = []
    for smart in (False, True):
        root = tmp_path / str(smart)
        root.mkdir()
        studio, job, folder = prepare(root, monkeypatch, words, Judge({"a": GOOD}))
        job.update(use_ai=smart, count=3)
        got.append(len(studio.analyse(job, folder, None)["clips"]))
    assert got[1] >= got[0] == 2


def test_finds_survive_a_failed_rating(tmp_path, monkeypatch):
    """Nothing fits locally, the topic search finds a passage, the rating breaks down."""
    words = talk(topic("gamma"))
    judge = Judge({}, section_topics("gamma", size=8))

    def provider(request):
        if json.loads(request.content)["text"]["format"]["name"] == "Ratings":
            return httpx.Response(401, json={"error": {"code": "x"}})
        return judge(request)

    studio, job, folder = prepare(tmp_path, monkeypatch, words, provider, tasks=("select", "topics"))  # fmt: skip
    monkeypatch.setattr(media, "moments", Mock(side_effect=Problem("nichts")))
    monkeypatch.setattr(media, "passages", lambda *_: ([], []))
    clip = studio.analyse(job, folder, None)["clips"][0]
    assert "gamma" in clip["text"] and clip["unrated"] and clip["rating"] is None


def test_split_words_keep_ids_of_their_own():
    words = cutlist.label(talk("genau twenty k."))
    once, _ = cutlist.merge_text(words, "genau twenty thousand dollars.")
    twice, _ = cutlist.merge_text(once, "genau twenty one thousand dollars.")
    ids = [i for w in twice for i in w["ids"]]
    assert len(ids) == len(set(ids)) and all(w["ids"] for w in twice)
