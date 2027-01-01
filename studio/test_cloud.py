"""Cloud adapter, consent and spending limit. Everything runs against a simulated provider."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from . import accounts, ai, costs, editorial, providers
from .accounts import Problem
from .app import ORIGIN, Studio, build, new_job

KEY = "sk-unittest-" + "GEHEIM" * 4


class Shuffle:
    """Stands in for the Windows account protection. Only for tests."""

    def protect(self, raw):
        return bytes(b ^ 0x5A for b in raw)

    reveal = protect


class Provider:
    """Simulated HTTP endpoint that records every request."""

    def __init__(self):
        self.calls, self.queue, self.lock, self.n = [], [], threading.Lock(), 0

    def __call__(self, request):
        with self.lock:
            self.calls.append(request)
            self.n += 1
            step = self.queue.pop(0) if self.queue else None
            number = self.n
        if isinstance(step, Exception):
            raise step
        if isinstance(step, httpx.Response):
            return step
        return httpx.Response(200, json=answer(step or VERDICT, number))


VERDICT = {
    "violations": [],
    "unsure": [],
    "met": ["Tag"],
    "standalone": True,
    "summary": "Gut.",
}


def answer(value, number=1, usage=(1000, 200, 100), status="completed", **extra):
    body = {
        "id": f"resp_{number:08d}",
        "status": status,
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": json.dumps(value)}],
            }
        ],
        **extra,
    }
    if usage:
        body["usage"] = {
            "input_tokens": usage[0], "output_tokens": usage[2], "input_tokens_details": {"cached_tokens": usage[1]},
        }  # fmt: skip
    return body


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts.Vault, "cipher", Shuffle())
    studio, provider = Studio(tmp_path), Provider()
    studio.ai.adapters["openai"] = providers.OpenAI(httpx.MockTransport(provider))
    studio.ai.sleep = lambda _: None
    studio.ai.secret("openai", "set", KEY)
    studio.quick(
        "limit",
        "",
        {"amount": 5, "currency": "usd", "period": "month", "confirmed": True},
    )
    studio.quick("ai", "", {
        "enabled": True, "allow": {"text": True},
        "tasks": {t: {"provider": "openai", "model": "gpt-5.4-mini"} for t in ("check", "draft", "select")},
    })  # fmt: skip
    return studio, provider


def ask(studio, text="Hallo", job=None, **kw):
    return studio.ai.ask(
        "check", "Prüfe", {"text": text}, editorial.Verdict, job=job, **kw
    )


def charges(studio):
    return studio.store.rows("select * from charges order by created, attempt")


def test_cloud_is_off_after_installation(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts.Vault, "cipher", Shuffle())
    studio = Studio(tmp_path)
    assert not studio.state()["ai_view"]["enabled"]
    assert all(not studio.ai.external(t) for t in ai.TASKS)
    tasks = {"check": {"provider": "openai", "model": "gpt-5.4-mini"}}
    with pytest.raises(Problem, match="Ausgabenlimit"):
        studio.quick(
            "ai", "", {"enabled": True, "allow": {"text": True}, "tasks": tasks}
        )
    with pytest.raises(Problem, match="ausdrücklich"):
        studio.quick(
            "limit",
            "",
            {"amount": 5, "currency": "usd", "period": "month", "confirmed": False},
        )
    # Chosen but not switched on: no request and no silent change to another provider.
    studio.quick("ai", "", {"enabled": False, "allow": {"text": True}, "tasks": tasks})
    with pytest.raises(Problem, match="ausgeschaltet"):
        ask(studio)


def test_request_contract_and_cost(cloud):
    studio, provider = cloud
    job = dict(new_job({"id": "cmp", "name": "K"}), batch="b1")
    value, model = ask(studio, job=job)
    assert value.standalone and model == "gpt-5.4-mini"
    request = provider.calls[0]
    assert str(request.url) == "https://api.openai.com/v1/responses"
    body = json.loads(request.content)
    assert body["store"] is False and "tools" not in body
    shape = body["text"]["format"]
    assert shape["type"] == "json_schema" and shape["strict"] is True
    assert set(shape["schema"]["required"]) == set(editorial.Verdict.model_fields)
    assert shape["schema"]["additionalProperties"] is False
    assert KEY not in request.content.decode()
    row = charges(studio)[0]
    # 800 fresh, 200 cached and 100 output tokens
    assert row["actual"] == 800 * 0.75 + 200 * 0.075 + 100 * 4.5
    assert (
        row["status"] == "settled" and row["batch"] == "b1" and row["campaign"] == "cmp"
    )
    # Same input, model, prompt, profile and schema: no second request.
    ask(studio, job=job)
    assert len(provider.calls) == 1
    ask(studio, job=dict(job, brief_id="neues Profil"))
    assert len(provider.calls) == 2


def test_consent_is_separate_per_kind(cloud):
    studio, provider = cloud
    config = studio.data["ai"]
    frames = {"provider": "openai", "model": "gpt-5.4-mini"}
    sound = {"provider": "openai", "model": "gpt-transcribe"}
    studio.quick(
        "ai",
        "",
        {k: config[k] for k in ("enabled", "allow")}
        | {"tasks": {"frames": frames, "transcribe": sound}},
    )
    with pytest.raises(Problem, match="Einzelbilder"):
        studio.ai.ask("frames", "", {}, editorial.Verdict, images=[(b"x", (540, 960))])
    with pytest.raises(Problem, match="Ton der"):
        studio.ai.listen(b"x", 10)
    for task, model in (("frames", "gpt-transcribe"), ("draft", "gpt-unbekannt")):
        with pytest.raises(Problem):
            studio.quick(
                "ai",
                "",
                {
                    "enabled": True,
                    "allow": {},
                    "tasks": {task: {"provider": "openai", "model": model}},
                },
            )
    with pytest.raises(Problem, match="noch nicht verfügbar"):
        studio.quick(
            "ai",
            "",
            {
                "enabled": True,
                "allow": {},
                "tasks": {"draft": {"provider": "anthropic", "model": "x"}},
            },
        )
    assert not provider.calls


def test_profile_can_forbid_the_cloud(cloud):
    studio, provider = cloud
    with pytest.raises(Problem, match="untersagt"):
        ask(studio, job={"id": "a", "rules": {"local_only": True}})
    assert not provider.calls


def test_parallel_requests_stay_within_the_limit(cloud):
    studio, _ = cloud
    budget = studio.ai.budget
    one = 3_000_000  # two of them exceed the limit of 5 USD
    gate = threading.Barrier(8)

    def book(_):
        gate.wait()
        try:
            return budget.reserve(
                one, task="check", provider="openai", model="m", prices="t"
            )
        except costs.Exhausted:
            return None

    with ThreadPoolExecutor(8) as pool:
        done = [r for r in pool.map(book, range(8)) if r]
    assert len(done) == 1 and budget.used() == one


def test_timeout_keeps_the_reservation(cloud):
    studio, provider = cloud
    provider.queue = [httpx.ReadTimeout("x")]
    with pytest.raises(providers.AIError) as error:
        ask(studio)
    assert error.value.kind == "timeout" and len(provider.calls) == 1, (
        "no blind repetition"
    )
    row = charges(studio)[0]
    assert row["status"] == "unclear" and studio.ai.budget.used() == row["reserved"] > 0
    task = next(t for t in studio.state()["tasks"] if "Cloud-Kosten" in t["title"])
    assert task["tab"] == "Verbindungen"
    with pytest.raises(Problem, match="notieren"):
        studio.quick("clarify_cost", row["id"], {"amount": 0.01, "note": ""})
    studio.quick("clarify_cost", row["id"], {"amount": 0.01, "note": "Abrechnung"})
    assert studio.ai.budget.used() == 10_000


def test_same_answer_is_charged_once(cloud):
    studio, _ = cloud
    budget = studio.ai.budget
    names = dict(task="check", provider="openai", model="m", prices="t")
    first, second = budget.reserve(500, **names), budget.reserve(500, **names)
    assert budget.settle(first, 300, {}, "resp_1")
    assert not budget.settle(first, 300, {}, "resp_1")
    assert not budget.settle(second, 300, {}, "resp_1")
    assert budget.used() == 300


def test_restart_and_change_of_month(cloud, monkeypatch):
    studio, _ = cloud
    names = dict(task="check", provider="openai", model="m", prices="t")
    january, february = 1_800_000_000, 1_800_000_000 + 31 * 86400
    monkeypatch.setattr(costs.time, "time", lambda: january)
    studio.ai.budget.reserve(4_900_000, **names)
    with pytest.raises(costs.Exhausted):
        studio.ai.budget.reserve(200_000, **names)
    # The process dies here. The open request stays blocked in its own month.
    again = Studio(studio.root)
    assert charges(again)[0]["status"] == "unclear"
    with pytest.raises(costs.Exhausted):
        again.ai.budget.reserve(200_000, **names)
    monkeypatch.setattr(costs.time, "time", lambda: february)
    assert again.ai.budget.reserve(200_000, **names)


@pytest.mark.parametrize(
    ("response", "kind", "calls", "status"),
    [
        (httpx.Response(401, json={"error": {"code": "invalid_api_key", "message": KEY}}), "auth", 1, "released"),
        (httpx.Response(429, json={"error": {"type": "insufficient_quota"}}), "quota", 1, "released"),
        (httpx.Response(429, json={"error": {"code": "credit_balance_exhausted"}}), "quota", 1, "released"),
        (httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}}), "rate", 3, "released"),
        (httpx.Response(500, text=KEY), "server", 3, "unclear"),
        (httpx.Response(307, headers={"location": "https://example.com"}), "request", 1, "released"),
        (httpx.Response(200, text="kein JSON " + KEY), "invalid", 1, "unclear"),
        (httpx.ConnectError(KEY), "network", 3, "released"),
        (httpx.RemoteProtocolError(KEY), "network", 1, "unclear"),
        (httpx.Response(200, json=answer({}, status="incomplete", incomplete_details={"reason": "max_output_tokens"})), "incomplete", 1, "settled"),
        (httpx.Response(200, json=answer({}) | {"output": [{"type": "message", "content": [{"type": "refusal", "refusal": KEY}]}]}), "refused", 1, "settled"),
        (httpx.Response(200, json=answer({"violations": "falsch"})), "invalid", 1, "settled"),
    ],
)  # fmt: skip
def test_failures_are_told_apart(cloud, response, kind, calls, status):
    studio, provider = cloud
    provider.queue = [response] * 3
    with pytest.raises(providers.AIError) as error:
        ask(studio)
    assert error.value.kind == kind and len(provider.calls) == calls
    rows = charges(studio)
    # Every repetition has its own reservation.
    assert len(rows) == calls and {r["status"] for r in rows} == {status}
    assert KEY not in str(error.value) and KEY not in json.dumps(rows) + json.dumps(
        studio.state(), default=str
    )
    assert not studio.store.rows("select * from answers")


def test_missing_usage_is_not_free(cloud):
    studio, provider = cloud
    provider.queue = [httpx.Response(200, json=answer(VERDICT, usage=None))]
    ask(studio)
    assert charges(studio)[0]["status"] == "unclear" and studio.ai.budget.used() > 0


def test_limits_stop_before_sending(cloud):
    studio, provider = cloud
    with pytest.raises(costs.Exhausted, match="Stapels"):
        ask(studio, job={"id": "a", "batch": "b", "ai_cap": 10})
    with pytest.raises(Problem, match="größer"):
        ask(studio, text="x" * 130_000)
    (studio.root / costs.OVERRIDE).write_text(
        json.dumps(
            {
                "version": "t",
                "source": "",
                "models": {
                    "gpt-5.4-mini": {"provider": "openai", "abilities": ["text"]}
                },
            }
        )
    )
    with pytest.raises(Problem, match="kein Preis"):
        ask(studio)
    (studio.root / costs.OVERRIDE).write_text("{kaputt")
    with pytest.raises(Problem, match="ungültig"):
        ask(studio)
    studio.quick("halt", "", {"on": True})
    (studio.root / costs.OVERRIDE).unlink()
    from .work import Stop

    with pytest.raises(Stop):
        ask(studio)
    assert not provider.calls


def test_euro_needs_a_documented_rate():
    base = {"amount": 120, "currency": "eur", "period": "month", "confirmed": True}
    with pytest.raises(Problem, match="Kurs"):
        costs.confirm(base)
    limit = costs.confirm(
        base | {"rate": 1.1, "rate_source": "EZB", "rate_date": "2027-01-01"}
    )
    assert limit["micro"] == 132_000_000


def test_key_never_leaves_the_vault(cloud, monkeypatch):
    studio, provider = cloud
    studio.store.close()
    (studio.root / "creator.dpapi").write_bytes(b"oauth")
    app = build(studio.root)
    live = app.state.studio
    live.ai.adapters["openai"] = providers.OpenAI(httpx.MockTransport(provider))
    with TestClient(app, base_url=ORIGIN) as client:
        head = {"Origin": ORIGIN, "X-Studio": live.token}
        # Even an invalid body is not repeated in the answer.
        bad = client.post(
            "/secret",
            headers=head,
            json={"provider": "openai", "action": "set", "key": {"x": KEY}},
        )
        assert bad.status_code == 422 and KEY not in bad.text
        assert (
            client.post(
                "/secret", json={"provider": "openai", "action": "delete"}
            ).status_code
            == 403
        )
        good = client.post(
            "/secret",
            headers=head,
            json={"provider": "openai", "action": "set", "key": KEY},
        )
        assert good.status_code == 200 and KEY not in good.text
        provider.queue = [httpx.Response(401, json={"error": {"message": KEY}})]
        test = client.post(
            "/secret", headers=head, json={"provider": "openai", "action": "test"}
        )
        assert test.status_code == 400 and KEY not in test.text
        provider.queue = [httpx.Response(200, json={"id": "gpt-5.4-mini"})]
        assert (
            client.post(
                "/secret", headers=head, json={"provider": "openai", "action": "test"}
            ).status_code
            == 200
        )
        state = client.get("/state").text
        assert KEY not in state and '"set":true' in state.replace(" ", "")
        # Nothing readable on disk, including database, backups and the protected file itself.
        live.store.backup("test")
        for path in live.root.rglob("*"):
            assert not path.is_file() or KEY.encode() not in path.read_bytes(), path
        assert (
            client.post(
                "/secret", headers=head, json={"provider": "openai", "action": "delete"}
            ).status_code
            == 200
        )
        assert (
            not (live.root / "openai.dpapi").exists()
            and (live.root / "creator.dpapi").exists()
        )


def test_vault_without_windows_refuses(tmp_path, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "win32crypt", None)
    with pytest.raises(Problem, match="nur unter Windows"):
        accounts.Vault(tmp_path).write("openai", {"key": KEY})
    assert not list(tmp_path.iterdir())


def test_transcription_contract(cloud):
    studio, provider = cloud
    studio.quick(
        "ai",
        "",
        {
            "enabled": True,
            "allow": {"audio": True},
            "tasks": {"transcribe": {"provider": "openai", "model": "gpt-transcribe"}},
        },
    )
    provider.queue = [
        httpx.Response(
            200,
            json={"text": "Hallo Welt", "usage": {"type": "duration", "seconds": 60}},
        )
    ]
    text, _ = studio.ai.listen(b"ton", 60, language="en", terms=["Higgsfield"])
    assert text == "Hallo Welt" and charges(studio)[0]["actual"] == 4500
    sent = provider.calls[0].content
    assert (
        b'name="languages[]"' in sent
        and b'name="keywords[]"' in sent
        and b'name="language"' not in sent
    )


def test_image_tokens_follow_the_documented_rule():
    model = costs.CATALOG.models["gpt-5.4-mini"]
    assert costs.image_tokens(540, 960, model) == 612
    assert costs.image_tokens(1024, 1024, model) == 1229
    assert costs.image_tokens(4096, 4096, model) <= 3000


@pytest.mark.parametrize(
    ("text", "output", "checks", "images", "batch", "month"),
    [
        (500_000, 100_000, 15, 40, 1_370_400, 56_112_000),
        (1_000_000, 200_000, 20, 160, 3_388_800, 116_664_000),
    ],
)
def test_load_calculation(text, output, checks, images, batch, month):
    """Example prices of the work order. A calculation, not a production figure."""
    words = costs.Model(
        provider="openai", abilities=["text", "image"], input=750_000, output=4_500_000
    )
    sound = costs.Model(provider="openai", abilities=["audio"], minute=4_500)
    quantity = dict(
        candidates=10,
        text_in=text,
        text_out=output,
        checks=checks,
        images=images,
        tokens_per_image=612,
    )
    assert costs.forecast(words, **quantity, minutes=60, audio=sound)["total"] == batch
    assert 30 * batch + 15_000_000 == month
    # Local recognition takes the audio out of the calculation.
    assert costs.forecast(words, **quantity)["total"] == batch - 270_000


def test_simulated_month_is_booked_exactly(cloud):
    """30 batches of 10 candidates with 8 usable clips through the real booking path."""
    studio, _ = cloud
    studio.quick(
        "limit",
        "",
        {"amount": 60, "currency": "usd", "period": "month", "confirmed": True},
    )
    budget, model = studio.ai.budget, costs.CATALOG.models["gpt-5.4-mini"]
    jobs = []
    for batch in range(30):
        for n in range(10):
            job = {
                "id": f"{batch}-{n}",
                "batch": f"b{batch}",
                "campaign": {"id": "c"},
                "phase": "preview" if n < 8 else "failed",
            }
            jobs.append(job)
            usage = {"input": 50_000 + 1.5 * 40 * 612, "cached": 0, "output": 10_000}
            amount = costs.price(
                model, tokens=int(usage["input"]), output=usage["output"]
            )
            uid = budget.reserve(
                amount * 2 if batch < 29 else amount,
                task="check",
                provider="openai",
                model="m",
                prices="t",
                job=job,
            )
            budget.settle(uid, amount, usage, f"resp_{batch}_{n}")
    view = budget.view(jobs)
    assert view["used"] == 30 * 1_100_400 and view["warning"] == 50
    assert view["batches"][0]["total"] == 1_100_400 and view["batches"][0][
        "per_clip"
    ] == round(1_100_400 / 8)
