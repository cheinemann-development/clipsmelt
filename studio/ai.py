"""Which model does which task, with consent, profile limits, budget and reuse.

The router never switches providers on its own. If the chosen provider is not
allowed or not available, the task stays open and the person decides.
"""

import hashlib
import json
import threading
import time
from contextlib import contextmanager
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import costs, providers
from .accounts import Problem
from .providers import AIError

PROMPTS = "2"
RETRIES = 2
# Cloud models may think before they answer. That counts as output as well.
THINKING = 2000
TASKS = {
    "briefing": ("Briefing auslesen", "text", "Text des Kampagnenbriefings"),
    "topics": (
        "Themen in der Aufnahme suchen",
        "text",
        "Gesamtes Transkript der Aufnahme in Abschnitten und die Inhaltsregeln der Kampagne",
    ),
    "select": (
        "Passagen bewerten",
        "text",
        "Transkript der möglichen Ausschnitte mit Umfeld, je nach Anzahl 10 bis 100 Stellen",
    ),
    "refine": (
        "Feinschnitt prüfen",
        "text",
        "Wörter des Ausschnitts mit Nummer und Zeit, Pausen, unsichere Stellen, Sprecherwechsel und Satzumfeld",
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
        "Tonspur der gewählten Zeitbereiche oder der fertig ausgewählten Passagen",
    ),
}
DATA = {
    "text": "Transkripte, Briefings, Titel und Beschreibungen. Bei der Themensuche das Transkript der ganzen Aufnahme",
    "image": "Einzelbilder aus fertigen Clips (540 × 960 Pixel)",
    "audio": "Ton der ausgewählten Bereiche und Passagen",
    "recording": "Ton der gesamten Aufnahme, wenn keine Zeitbereiche gewählt sind",
}


class Denied(Problem):
    """Consent, key or model for a task is missing. Nothing was sent."""


class Silence(Problem):
    """The person chose to do this task without a model."""


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["local", "none", "openai", "anthropic"]
    model: str = Field(default="", max_length=80, pattern=r"^[\w.:-]*$")


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    # „recording“ came later. Without an own decision it stays off, whatever „audio“ says.
    allow: dict[Literal["text", "image", "audio", "recording"], bool] = Field(
        default_factory=dict
    )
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
        # Requests and reused answers per order and task, for the report of one run.
        self.usage = {}
        self.pending, self.gate = {}, threading.Lock()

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
        done = value.model_dump()
        # Versions before this consent existed refuse the unknown name, so „no“ stays unsaid.
        if not done["allow"].get("recording"):
            done["allow"].pop("recording", None)
        return done

    def allowed(self, task, job=None, images=False, recording=False):
        """Every condition for sending. Raises with the first missing one."""
        choice, config = self.choice(task), settings(self.data())
        kinds = {TASKS[task][1]} | ({"image"} if images else set())
        consent = kinds | ({"recording"} if recording else set())
        if not config.enabled:
            raise Denied(
                "Die Cloud ist ausgeschaltet. Unter Verbindungen → KI & Kosten einschalten oder lokal arbeiten."
            )
        for kind in sorted(consent):
            if not config.allow.get(kind):
                raise Denied(f"Der Versand ist nicht freigegeben: {DATA[kind]}.")
        if job and (
            job.get("local_only") or (job.get("rules") or {}).get("local_only")
        ):
            raise Denied(
                "Das Kampagnenprofil untersagt die Verarbeitung außerhalb dieses Rechners."
            )
        spec = costs.catalog(self.root)
        model = spec.models.get(choice.model)
        if not model or not kinds <= set(model.abilities):
            raise Denied(
                "Das gewählte Modell ist nicht mehr in der Preisliste oder kann diese Aufgabe nicht."
            )
        key = self.vault.read(choice.provider)
        if not key:
            raise Denied(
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

    def whole_recording(self):
        """Separate consent for the sound of a whole recording nobody marked passages in."""
        return bool(settings(self.data()).allow.get("recording"))

    # --- requests ---------------------------------------------------------------

    def count(self, job, task, hit):
        row = self.usage.setdefault((job or {}).get("id"), {}).setdefault(
            task, {"requests": 0, "hits": 0}
        )
        row["hits" if hit else "requests"] += 1

    @contextmanager
    def once(self, key):
        """The same request of two parallel callers is sent and paid for only once."""
        with self.gate:
            lock, users = self.pending.get(key, (threading.Lock(), 0))
            self.pending[key] = (lock, users + 1)
        try:
            with lock:
                yield
        finally:
            with self.gate:
                lock, users = self.pending[key]
                if users > 1:
                    self.pending[key] = (lock, users - 1)
                else:
                    del self.pending[key]

    def stored(self, key):
        hit = self.store.one("select body from answers where key=?", key)
        return hit["body"] if hit else None

    def remember(self, key, body, charge=None):
        with self.store.transaction() as db:
            db.execute(
                "insert or replace into answers values(?,?,?,?)",
                (key, body, charge, time.time()),
            )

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
        with self.once(cached):
            hit = self.stored(cached)
            if hit is not None:
                self.count(job, task, True)
                return providers.parse(hit, schema), choice.model
            adapter = self.adapters[choice.provider]

            def send():
                # Counted here, because a request without cover is never sent.
                self.count(job, task, False)
                return adapter.complete(key, choice.model, model, system, text, [raw for raw, _ in images], schema, limit)  # fmt: skip

            reply, uid = self.book(
                send,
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
            self.remember(cached, reply.text, uid)
        return value, choice.model

    def listen(self, audio, seconds, *, job=None, language=None, terms=(), recording=False):  # fmt: skip
        """Text without word times. The caller aligns it with the local recognition.

        `recording`: the sound belongs to a whole recording without chosen passages.
        """
        choice, model, spec, key = self.allowed("transcribe", job, recording=recording)
        if seconds > model.max_seconds or len(audio) > 24 * 1024**2:
            raise Problem("Tonabschnitt ist zu lang für eine Anfrage.")
        cached = self.key(
            "transcribe",
            choice.model,
            hashlib.sha256(audio).hexdigest(),
            language,
            sorted(terms),
        )
        with self.once(cached):
            hit = self.stored(cached)
            if hit is not None:
                self.count(job, "transcribe", True)
                return json.loads(hit), choice.model

            def send():
                self.count(job, "transcribe", False)
                return self.adapters[choice.provider].transcribe(
                    key, choice.model, audio, seconds, [language] if language else [], list(terms)
                )  # fmt: skip

            reply, uid = self.book(
                send,
                # Encoders add a little silence and billing may round up to the next second.
                costs.price(model, seconds=seconds + 2),
                lambda u: costs.price(model, seconds=u["seconds"]),
                task="transcribe", choice=choice, spec=spec, job=job,
            )  # fmt: skip
            self.remember(cached, json.dumps(reply.text), uid)
        return reply.text, choice.model

    def quote(self, task, size, output):
        """(expected, upper bound) in micro-USD for one text request of `size` bytes. 0 locally."""
        if not self.external(task):
            return 0, 0
        model = costs.catalog(self.root).models.get(self.choice(task).model)
        if not model:
            return 0, 0
        output = min(output + THINKING, model.max_output)
        return (
            costs.price(model, tokens=round(size / 3.6), output=round(output * 0.4)),
            costs.price(model, tokens=size + 300, output=output),
        )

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
        # (tokens in, tokens out, unit). A minute of talk has about 200 tokens with its ids.
        sizes = {
            "topics": (450, 180, "talk"),
            "select": (900, 330, "candidate"),
            "refine": (3200, 700, "clip"),
            "spelling": (1500, 400, "clip"),
            "draft": (4500, 1500, "clip"),
            "check": (4500, 1200, "clip"),
            "frames": (27000, 4000, "clip"),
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
            tokens, output, unit = sizes[task]
            # Requests of the search differ in size, so their mean says nothing about a unit.
            measured = own["n"] >= 3 and unit == "clip"
            found[task] = {
                "micro": round(own["mean"])
                if measured
                else costs.price(model, tokens=tokens, output=output),
                "per": unit,
                "measured": measured,
            }
        return found

    def estimate(self, clips, minutes, *, talk=0.0, candidates=0, fine=True):
        """`minutes` of sound that is sent, `talk` minutes of transcript that are searched."""
        amount = {
            "minute": minutes,
            "talk": talk,
            "candidate": candidates,
            "clip": clips,
        }
        return sum(
            u["micro"] * amount[u["per"]]
            for task, u in self.units().items()
            if fine or task != "refine"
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
        value, name = self.router.ask(
            self.task, system, payload, schema, job=self.job, limit=limit + THINKING
        )
        return value.model_dump_json(), name


class Silent:
    """The person chose to do this task without a model."""

    def complete(self, *_args):
        raise Silence(
            "Für diese Aufgabe ist keine KI ausgewählt. Von Hand weiterarbeiten."
        )
