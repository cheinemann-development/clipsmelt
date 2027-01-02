"""Spending limit for cloud requests. All amounts are integer micro-USD.

A request is booked before it is sent: first an upper bound is reserved, then the
reported usage replaces it exactly once. Whatever stays unclear keeps blocking its
reservation until a person settles it. Missing usage never counts as zero.
"""

import json
import math
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .accounts import Problem

MICRO = 1_000_000
WARNINGS = (50, 80, 95)
OVERRIDE = "ki-modelle.json"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Model(Strict):
    """Prices in micro-USD per million tokens or per minute of audio. None means unknown."""

    provider: Literal["openai", "anthropic"]
    abilities: list[Literal["text", "image", "audio"]]
    input: int | None = Field(default=None, ge=0)
    cached: int | None = Field(default=None, ge=0)
    output: int | None = Field(default=None, ge=0)
    minute: int | None = Field(default=None, ge=0)
    # Image sizing of patch based models, see the provider's vision guide.
    image_factor: float = Field(default=1.2, ge=1, le=4)
    image_side: int = Field(default=2048, ge=64)
    image_patches: int = Field(default=2500, ge=1)
    effort: Literal["", "none", "low", "medium", "high"] = ""
    max_input: int = Field(default=120_000, ge=1000)
    max_output: int = Field(default=6000, ge=100)
    max_images: int = Field(default=40, ge=0, le=200)
    max_seconds: int = Field(default=900, ge=0)


class Catalog(Strict):
    version: str = Field(min_length=1, max_length=40)
    source: str = Field(max_length=300)
    models: dict[str, Model]


CATALOG = Catalog(
    version="2027-01-01",
    source="https://developers.openai.com/api/docs/pricing",
    models={
        "gpt-5.4-mini": Model(
            provider="openai", abilities=["text", "image"], input=750_000, cached=75_000, output=4_500_000, effort="low",
        ),
        # Delivers text only. Word times always come from the local recognition.
        "gpt-transcribe": Model(provider="openai", abilities=["audio"], minute=4_500),
    },
)  # fmt: skip


def catalog(root):
    """The user may replace prices, limits and model names without a new release."""
    path = Path(root) / OVERRIDE
    if not path.is_file():
        return CATALOG
    try:
        return Catalog.model_validate_json(path.read_text("utf-8-sig"))
    except (OSError, ValueError, ValidationError):
        raise Problem(
            f"{OVERRIDE} ist ungültig. Preise, Fähigkeiten und Version prüfen. Keine Cloud-Anfrage gestartet."
        ) from None


# --- arithmetic ---------------------------------------------------------------


def image_tokens(width, height, model):
    """Upper estimate for one picture. Providers count it as part of the input tokens."""
    scale = min(1.0, model.image_side / max(width, height))
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    patches = math.ceil(w / 32) * math.ceil(h / 32)
    return math.ceil(min(patches, model.image_patches) * model.image_factor - 1e-9)


def price(model, *, tokens=0, cached=0, output=0, seconds=0):
    """`tokens` already contains cached and image tokens. They are never added again."""
    if (tokens and model.input is None) or (output and model.output is None):
        raise Problem(
            "Für dieses Modell ist kein Preis hinterlegt. Anfrage angehalten."
        )
    if seconds and model.minute is None:
        raise Problem(
            "Für dieses Tonmodell ist kein Preis hinterlegt. Anfrage angehalten."
        )
    cached = min(cached, tokens)
    rate = model.input if model.cached is None else model.cached
    total = (
        (tokens - cached) * (model.input or 0)
        + cached * (rate or 0)
        + output * (model.output or 0)
    )
    audio = seconds * (model.minute or 0) / 60
    return math.ceil(total / MICRO + audio - 1e-9)


def text_bound(*parts):
    """A token covers at least one byte, so the byte count can never be too low."""
    return sum(len(p.encode("utf-8")) for p in parts) + 300


def usd(value):
    return f"{value / MICRO:.2f} USD".replace(".", ",")


# --- budget -------------------------------------------------------------------


class Limit(Strict):
    amount: float = Field(gt=0, le=10_000)
    currency: Literal["usd", "eur"]
    period: Literal["day", "month"]
    confirmed: bool
    # Needed for EUR only. Never assume that both currencies are equal.
    rate: float | None = Field(default=None, gt=0.2, lt=5)
    rate_source: str = Field(default="", max_length=200)
    rate_date: str = Field(default="", pattern=r"^(?:|20\d\d-\d\d-\d\d)$")


def confirm(raw):
    try:
        value = Limit.model_validate(raw)
    except ValidationError as exc:
        field = ".".join(str(p) for p in exc.errors()[0]["loc"])
        raise Problem(f"Ausgabenlimit prüfen: {field}.") from None
    if not value.confirmed:
        raise Problem("Das Ausgabenlimit ausdrücklich bestätigen.")
    factor = 1.0
    if value.currency == "eur":
        if not (value.rate and value.rate_source.strip() and value.rate_date):
            raise Problem(
                "Für ein EUR-Limit Kurs, Quelle und Datum angeben oder in USD rechnen."
            )
        factor = value.rate
    return dict(
        value.model_dump(),
        micro=math.floor(value.amount * factor * MICRO),
        at=time.time(),
    )


def period_of(kind, now=None):
    moment = datetime.fromtimestamp(now if now is not None else time.time(), UTC)
    return moment.strftime("%Y-%m-%d" if kind == "day" else "%Y-%m")


BLOCKED = "case when status in ('reserved','unclear') then reserved when status='settled' then actual else 0 end"


class Budget:
    def __init__(self, store, limit):
        """`limit` returns the confirmed limit or None at the time of the request."""
        self.store, self.limit = store, limit

    def used(self, period=None, **where):
        clauses = ["period=?"] if period else ["1=1"]
        args = [period] if period else []
        for column, value in where.items():
            if column not in ("batch", "job", "campaign", "task", "model"):
                raise ValueError(column)
            clauses.append(f"{column}=?")
            args.append(value)
        row = self.store.one(
            f"select coalesce(sum({BLOCKED}),0) as total from charges where {' and '.join(clauses)}",
            *args,
        )
        return row["total"]

    def free(self, job=None):
        """What may still be reserved for this order, by the limit and by its own cap."""
        limit = self.limit()
        if not limit:
            return 0
        left = limit["micro"] - self.used(period_of(limit["period"]))
        cap = (job or {}).get("ai_cap")
        if cap is not None:
            left = min(left, cap - self.used(batch=job.get("batch") or job.get("id")))
        return max(0, left)

    def reserve(self, amount, *, task, provider, model, prices, job=None, attempt=1):
        """Atomic across threads: the check and the booking share one write transaction."""
        limit = self.limit()
        if not limit:
            raise Problem("Zuerst ein Ausgabenlimit für die Cloud bestätigen.")
        period = period_of(limit["period"])
        batch = (job or {}).get("batch") or (job or {}).get("id")
        with self.store.transaction() as db:
            left = limit["micro"] - self.used(period)
            if amount > left:
                raise Exhausted(
                    f"Ausgabenlimit erreicht. Frei sind {usd(max(0, left))}, reserviert würden bis zu {usd(amount)}. "
                    "Lokale Verarbeitung bleibt möglich."
                )
            cap = (job or {}).get("ai_cap")
            if cap is not None and amount > cap - self.used(batch=batch):
                raise Exhausted(
                    f"Freigegebene Höchstkosten dieses Stapels erreicht ({usd(cap)})."
                )
            uid = uuid.uuid4().hex
            db.execute(
                "insert into charges(id,job,batch,campaign,task,provider,model,prices,period,status,reserved,attempt,created)"
                " values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (uid, (job or {}).get("id"), batch, ((job or {}).get("campaign") or {}).get("id"), task, provider, model,
                 prices, period, "reserved", amount, attempt, time.time()),
            )  # fmt: skip
        return uid

    def settle(self, uid, actual, usage, response=None):
        """Replace the reservation. Processing the same answer again changes nothing."""
        with self.store.transaction() as db:
            row = self.store.one("select * from charges where id=?", uid)
            if not row or row["status"] not in ("reserved", "unclear"):
                return False
            if response and self.store.one(
                "select 1 from charges where provider=? and response=? and id<>?", row["provider"], response, uid
            ):  # fmt: skip
                db.execute(
                    "update charges set status='released', note='Antwort bereits verrechnet.', settled=? where id=?",
                    (time.time(), uid),
                )
                return False
            db.execute(
                "update charges set status='settled', actual=?, usage=?, response=?, settled=? where id=?",
                (actual, json.dumps(usage), response, time.time(), uid),
            )
            return True

    def release(self, uid, note):
        """Only when the provider certainly did not process the request."""
        with self.store.transaction() as db:
            db.execute(
                "update charges set status='released', note=?, settled=? where id=? and status='reserved'",
                (note[:200], time.time(), uid),
            )

    def unclear(self, uid, note, response=None):
        with self.store.transaction() as db:
            db.execute(
                "update charges set status='unclear', note=? where id=? and status='reserved'",
                (note[:200], uid),
            )
            db.execute(
                "update or ignore charges set response=? where id=? and response is null",
                (response, uid),
            )

    def clarify(self, uid, amount, note):
        """A person looked up the amount at the provider."""
        row = self.store.one(
            "select * from charges where id=? and status='unclear'", uid
        )
        if not row:
            raise Problem("Diese Buchung ist nicht mehr offen.")
        if not note.strip():
            raise Problem("Kurz notieren, woher der Betrag stammt.")
        with self.store.transaction() as db:
            db.execute(
                "update charges set status='settled', actual=?, note=?, settled=? where id=?",
                (
                    round(amount * MICRO),
                    "Von Hand geklärt: " + note.strip()[:160],
                    time.time(),
                    uid,
                ),
            )

    def view(self, jobs=()):
        """Figures for the interface. Estimated, reserved, billed and unclear stay apart."""
        limit = self.limit()
        period = period_of(limit["period"]) if limit else period_of("month")
        groups = {r["status"]: r for r in self.store.rows(
            "select status, count(*) as n, sum(reserved) as reserved, coalesce(sum(actual),0) as actual"
            " from charges where period=? group by status", period
        )}  # fmt: skip
        used = self.used(period)
        percent = (
            round(100 * used / limit["micro"], 1) if limit and limit["micro"] else None
        )
        usable = {}
        for job in jobs:
            batch = job.get("batch") or job["id"]
            usable[batch] = usable.get(batch, 0) + (
                job["phase"] in ("preview", "uploading", "uploaded", "submitted")
            )
        batches = []
        for row in self.store.rows(
            f"select batch, sum({BLOCKED}) as total, count(*) as requests from charges where batch is not null"
            " group by batch order by max(created) desc limit 40"
        ):
            good = usable.get(row["batch"], 0)
            batches.append(
                dict(
                    row,
                    clips=good,
                    per_clip=round(row["total"] / good) if good else None,
                )
            )
        return {
            "period": period,
            "limit": limit,
            "used": used,
            "left": max(0, limit["micro"] - used) if limit else None,
            "billed": groups.get("settled", {}).get("actual", 0),
            "reserved": groups.get("reserved", {}).get("reserved", 0),
            "unclear": groups.get("unclear", {}).get("reserved", 0),
            "requests": sum(r["n"] for r in groups.values()),
            "percent": percent,
            "warning": max(
                (w for w in WARNINGS if percent is not None and percent >= w),
                default=None,
            ),
            "batches": batches,
            "open": self.store.rows(
                "select id, task, model, reserved, note, created, job from charges where status='unclear' order by created"
            ),
            "tasks": self.store.rows(
                f"select task, model, count(*) as requests, sum({BLOCKED}) as total from charges where period=? group by task, model order by total desc",
                period,
            ),
            "campaigns": self.store.rows(
                f"select campaign, sum({BLOCKED}) as total from charges where campaign is not null group by campaign"
            ),
            "jobs": {
                r["job"]: r["total"]
                for r in self.store.rows(
                    f"select job, sum({BLOCKED}) as total from charges where job is not null group by job"
                )
            },
        }

    def steps(self, job):
        return self.store.rows(
            "select id, task, provider, model, status, reserved, actual, usage, attempt, note, created from charges where job=? order by created", job
        )  # fmt: skip


class Exhausted(Problem):
    """Nothing was sent. Local work can go on."""


# --- forecast before a batch ----------------------------------------------------


def forecast(
    model,
    *,
    candidates,
    text_in,
    text_out,
    checks=0,
    images=0,
    tokens_per_image=0,
    minutes=0,
    audio=None,
):
    """Expected cost of one batch from stated quantities. A calculation, not a promise."""
    total = price(
        model, tokens=text_in + checks * images * tokens_per_image, output=text_out
    )
    if minutes:
        total += price(audio, seconds=minutes * 60)
    return {
        "total": total,
        "per_candidate": round(total / candidates) if candidates else None,
    }
