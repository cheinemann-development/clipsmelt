"""Which model does which task, with consent, profile limits, budget and reuse.

The router never switches providers on its own. If the chosen provider is not
allowed or not available, the task stays open and the person decides.
"""

import hashlib
import json
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import costs, providers
from .accounts import Problem
from .providers import AIError

PROMPTS = "2"
RETRIES = 2
TASKS = {
    "briefing": ("Briefing auslesen", "text", "Text des Kampagnenbriefings"),
    "select": (
        "Passagen bewerten",
        "text",
        "Transkript der möglichen Ausschnitte mit Umfeld",
    ),
    "spelling": ("Schreibweisen prüfen", "text", "Wörter des Ausschnitts und Briefing"),
    "draft": (
        "Titel, Beschreibung, Einstieg",
        "text",
        "Transkript des Clips, Regeln und Briefing",
    ),
    "check": (
        "Text und Zusammenhang prüfen",
        "text",
        "Transkript, Umfeld, Titel, Beschreibung, Briefing",
    ),
    "frames": (
        "Text im fertigen Bild lesen",
        "image",
        "Einzelbilder des fertigen Clips",
    ),
    "transcribe": (
        "Zweite Erkennung des Tons",
        "audio",
        "Tonspur der ausgewählten Bereiche",
    ),
}
DATA = {
    "text": "Transkripte, Briefings, Titel und Beschreibungen",
    "image": "Einzelbilder aus fertigen Clips (540 × 960 Pixel)",
    "audio": "Ton der ausgewählten Bereiche",
}


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["local", "none", "openai", "anthropic"]
    model: str = Field(default="", max_length=80, pattern=r"^[\w.:-]*$")


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    allow: dict[Literal["text", "image", "audio"], bool] = Field(default_factory=dict)
    tasks: dict[str, Choice] = Field(default_factory=dict)


def settings(data):
    raw = data.get("ai") or {}
    return Settings.model_validate(
        {k: raw[k] for k in ("enabled", "allow", "tasks") if k in raw}
    )


def standard(task):
    # Pictures are read by the local text recognition, not by a local language model.
    return Choice(provider="none" if task == "frames" else "local")


class Router:
    def __init__(
        self, root, vault, store, data, checkpoint=lambda: None, transport=None
    ):
        """`data` returns the current settings document, `checkpoint` stops before external calls."""
        self.root, self.vault, self.store, self.data = root, vault, store, data
        self.checkpoint = checkpoint
        self.adapters = {
            name: cls(transport) if name == "openai" else cls()
            for name, cls in providers.PROVIDERS.items()
        }
        self.budget = costs.Budget(
            store, lambda: (self.data().get("ai") or {}).get("limit")
        )
        self.sleep = time.sleep

    # --- configuration ----------------------------------------------------------

    def choice(self, task):
        return settings(self.data()).tasks.get(task) or standard(task)

    def external(self, task):
        return self.choice(task).provider in providers.PROVIDERS

    def configure(self, raw):
        """Validate before storing. Switching the cloud on needs a confirmed limit."""
        try:
            value = Settings.model_validate(raw)
        except ValidationError:
            raise Problem(
                "KI-Einstellungen prüfen. Anbieter, Modell oder Freigabe ungültig."
            ) from None
        models = costs.catalog(self.root).models
        for task, choice in value.tasks.items():
            if task not in TASKS:
                raise Problem("Unbekannte KI-Aufgabe.")
            if choice.provider in providers.PROVIDERS:
                label = self.adapters[choice.provider].label
                if not self.adapters[choice.provider].available:
                    raise Problem(
                        f"{label} ist noch nicht verfügbar. Bitte einen anderen Anbieter wählen."
                    )
                spec = models.get(choice.model)
                if not spec or spec.provider != choice.provider:
                    raise Problem(f"Für {label} ein Modell aus der Preisliste wählen.")
                if TASKS[task][1] not in spec.abilities:
                    raise Problem(
                        f"{choice.model} kann „{TASKS[task][0]}“ nicht ausführen."
                    )
            elif choice.provider == "local" and task == "frames":
                raise Problem(
                    "Für Einzelbilder gibt es lokal die Texterkennung, kein Sprachmodell."
                )
        if value.enabled and not (self.data().get("ai") or {}).get("limit"):
            raise Problem("Vor dem Einschalten der Cloud ein Ausgabenlimit bestätigen.")
        return value.model_dump()

    def allowed(self, task, job=None, images=False):
        """Every condition for sending. Raises with the first missing one."""
        choice, config = self.choice(task), settings(self.data())
        kinds = {TASKS[task][1]} | ({"image"} if images else set())
        if not config.enabled:
            raise Problem(
                "Die Cloud ist ausgeschaltet. Unter Verbindungen → KI & Kosten einschalten oder lokal arbeiten."
            )
        for kind in sorted(kinds):
            if not config.allow.get(kind):
                raise Problem(f"Der Versand ist nicht freigegeben: {DATA[kind]}.")
        if job and (
            job.get("local_only") or (job.get("rules") or {}).get("local_only")
        ):
            raise Problem(
                "Das Kampagnenprofil untersagt die Verarbeitung außerhalb dieses Rechners."
            )
        spec = costs.catalog(self.root)
        model = spec.models.get(choice.model)
        if not model or not kinds <= set(model.abilities):
            raise Problem(
                "Das gewählte Modell ist nicht mehr in der Preisliste oder kann diese Aufgabe nicht."
            )
        key = self.vault.read(choice.provider)
        if not key:
            raise Problem(
                f"Für {self.adapters[choice.provider].label} ist kein Schlüssel hinterlegt."
            )
        return choice, model, spec, key["key"]

    def engine(self, task, job=None):
        """A local model name for the existing path or an object for the cloud."""
        choice = self.choice(task)
        if choice.provider == "none":
            return Silent()
        if choice.provider == "local":
            return choice.model or self.data().get("model", "")
        return Engine(self, task, job)

    # --- requests ---------------------------------------------------------------

    def key(self, *parts):
        return hashlib.sha256(
            json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()

    def book(self, run, amount, settle, *, task, choice, spec, job):
        """Reserve, send, settle. Every repetition has its own reservation."""
        for attempt in range(1, RETRIES + 2):
            self.checkpoint()
            uid = self.budget.reserve(
                amount,
                task=task,
                provider=choice.provider,
                model=choice.model,
                prices=spec.version,
                job=job,
                attempt=attempt,
            )
            try:
                reply = run()
            except AIError as exc:
                if exc.billed == "yes" and exc.usage:
                    self.budget.settle(uid, settle(exc.usage), exc.usage, exc.response)
                elif exc.billed == "no":
                    self.budget.release(uid, str(exc))
                else:
                    self.budget.unclear(uid, str(exc), exc.response)
                if not exc.retry or attempt > RETRIES or exc.wait > 30:
                    raise
                self.sleep(max(exc.wait, 2.0 ** (attempt - 1)))
                continue
            except BaseException:
                self.budget.unclear(uid, "Anfrage unerwartet beendet.")
                raise
            if reply.usage:
                self.budget.settle(
                    uid, settle(reply.usage), reply.usage, reply.response
                )
            else:
                self.budget.unclear(
                    uid,
                    "Der Anbieter hat keine Nutzungsdaten geliefert.",
                    reply.response,
                )
            return reply, uid
        raise AssertionError

    def ask(self, task, system, payload, schema, *, job=None, images=(), limit=1200):
        choice, model, spec, key = self.allowed(task, job, bool(images))
        text = json.dumps(payload, ensure_ascii=False)
        if len(images) > model.max_images:
            raise Problem(f"Höchstens {model.max_images} Bilder je Anfrage erlaubt.")
        limit = min(limit, model.max_output)
        pictures = sum(costs.image_tokens(*size, model) for _, size in images)
        shape = json.dumps(providers.strict_schema(schema))
        bound = costs.text_bound(system, text, shape) + pictures
        if bound > model.max_input:
            raise Problem(
                "Die Anfrage ist größer als erlaubt. Weniger Material auswählen."
            )
        cached = self.key(
            task, choice.provider, choice.model, PROMPTS, system, text, shape, limit,
            [hashlib.sha256(raw).hexdigest() for raw, _ in images], (job or {}).get("brief_id"),
        )  # fmt: skip
        hit = self.store.one("select body from answers where key=?", cached)
        if hit:
            return providers.parse(hit["body"], schema), choice.model
        adapter = self.adapters[choice.provider]
        reply, uid = self.book(
            lambda: adapter.complete(key, choice.model, model, system, text, [raw for raw, _ in images], schema, limit),
            costs.price(model, tokens=bound, output=limit),
            lambda u: costs.price(model, tokens=u["input"], cached=u["cached"], output=u["output"]),
            task=task, choice=choice, spec=spec, job=job,
        )  # fmt: skip
        try:
            value = providers.parse(reply.text, schema)
        except (ValueError, TypeError, RecursionError):
            # The answer was paid for, but nothing of it is used or stored.
            raise AIError(
                "invalid",
                "Die KI-Antwort passt nicht zum vereinbarten Format. Nichts übernommen.",
            ) from None
        with self.store.transaction() as db:
            db.execute(
                "insert or replace into answers values(?,?,?,?)",
                (cached, reply.text, uid, time.time()),
            )
        return value, choice.model

    def listen(self, audio, seconds, *, job=None, language=None, terms=()):
        """Text without word times. The caller aligns it with the local recognition."""
        choice, model, spec, key = self.allowed("transcribe", job)
        if seconds > model.max_seconds or len(audio) > 24 * 1024**2:
            raise Problem("Tonabschnitt ist zu lang für eine Anfrage.")
        cached = self.key(
            "transcribe",
            choice.model,
            hashlib.sha256(audio).hexdigest(),
            language,
            sorted(terms),
        )
        hit = self.store.one("select body from answers where key=?", cached)
        if hit:
            return json.loads(hit["body"]), choice.model
        reply, uid = self.book(
            lambda: self.adapters[choice.provider].transcribe(
                key, choice.model, audio, seconds, [language] if language else [], list(terms)
            ),
            # Encoders add a little silence and billing may round up to the next second.
            costs.price(model, seconds=seconds + 2),
            lambda u: costs.price(model, seconds=u["seconds"]),
            task="transcribe", choice=choice, spec=spec, job=job,
        )  # fmt: skip
        with self.store.transaction() as db:
            db.execute(
                "insert or replace into answers values(?,?,?,?)",
                (cached, json.dumps(reply.text), uid, time.time()),
            )
        return reply.text, choice.model

    # --- keys -------------------------------------------------------------------

    def secret(self, provider, action, value=""):
        if provider not in providers.PROVIDERS:
            raise Problem("Unbekannter Anbieter.")
        if action == "delete":
            self.vault.delete(provider)
            return {"set": False}
        if action == "set":
            value = value.strip()
            if not (
                20 <= len(value) <= 300
                and value.isascii()
                and value.isprintable()
                and " " not in value
            ):
                raise Problem(
                    "Das sieht nicht nach einem API-Schlüssel aus. Nichts gespeichert."
                )
            self.vault.write(provider, {"key": value})
            return {"set": True, "checked": None}
        key = self.vault.read(provider)
        if not key:
            raise Problem("Kein Schlüssel hinterlegt.")
        models = [
            n
            for n, m in costs.catalog(self.root).models.items()
            if m.provider == provider
        ]
        chosen = [
            c.model
            for c in settings(self.data()).tasks.values()
            if c.provider == provider
        ]
        self.adapters[provider].test(key["key"], (chosen or models or [""])[0])
        return {"set": True, "checked": time.time()}

    def units(self):
        """Expected micro-USD per clip or per minute of audio for the tasks that use the cloud.

        Starts with typical sizes and uses own settled requests once there are three of them.
        """
        config = settings(self.data())
        if not config.enabled:
            return {}
        try:
            models = costs.catalog(self.root).models
        except Problem:
            return {}
        sizes = {
            "select": (2500, 500),
            "spelling": (1500, 400),
            "draft": (4500, 1500),
            "check": (4500, 1200),
            "frames": (27000, 4000),
        }
        found = {}
        for task in (*sizes, "transcribe"):
            choice = self.choice(task)
            model = models.get(choice.model)
            if (
                choice.provider not in providers.PROVIDERS
                or not model
                or not config.allow.get(TASKS[task][1])
            ):
                continue
            if task == "transcribe":
                found[task] = {
                    "micro": model.minute or 0,
                    "per": "minute",
                    "measured": False,
                }
                continue
            own = self.store.one(
                "select avg(actual) as mean, count(*) as n from charges where task=? and model=? and status='settled'", task, choice.model
            )  # fmt: skip
            measured = own["n"] >= 3 and task != "select"
            tokens, output = sizes[task]
            found[task] = {
                "micro": round(own["mean"])
                if measured
                else costs.price(model, tokens=tokens, output=output),
                "per": "clip",
                "measured": measured,
            }
        return found

    def estimate(self, clips, minutes):
        return sum(
            u["micro"] * (minutes if u["per"] == "minute" else clips)
            for u in self.units().values()
        )

    def view(self, jobs):
        """Everything the interface may know. Never a key, never an answer."""
        config = settings(self.data())
        try:
            spec, error = costs.catalog(self.root), ""
        except Problem as exc:
            spec, error = costs.CATALOG, str(exc)
        return {
            "enabled": config.enabled,
            "allow": {k: bool(config.allow.get(k)) for k in DATA},
            "data": DATA,
            "tasks": [
                {
                    "id": k,
                    "label": v[0],
                    "kind": v[1],
                    "sends": v[2],
                    **self.choice(k).model_dump(),
                }
                for k, v in TASKS.items()
            ],
            "providers": [
                {
                    "id": name,
                    "label": adapter.label,
                    "available": adapter.available,
                    "key": (self.data().get("keys") or {}).get(name) or {"set": False},
                    "models": [
                        {
                            "id": n,
                            "abilities": m.abilities,
                            "input": m.input,
                            "output": m.output,
                            "minute": m.minute,
                        }
                        for n, m in spec.models.items()
                        if m.provider == name
                    ],
                }
                for name, adapter in self.adapters.items()
            ],
            "units": self.units() if not error else {},
            "prices": spec.version,
            "price_source": spec.source,
            "error": error,
            "budget": self.budget.view(jobs),
        }


class Engine:
    """Stands in for a local model name in the existing functions."""

    def __init__(self, router, task, job):
        self.router, self.task, self.job = router, task, job

    def complete(self, system, payload, schema, limit):
        # Cloud models may think before they answer. That counts as output as well.
        value, name = self.router.ask(
            self.task, system, payload, schema, job=self.job, limit=limit + 2000
        )
        return value.model_dump_json(), name


class Silent:
    """The person chose to do this task without a model."""

    def complete(self, *_args):
        raise Problem(
            "Für diese Aufgabe ist keine KI ausgewählt. Von Hand weiterarbeiten."
        )
