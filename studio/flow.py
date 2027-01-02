"""Corrections, releases, the persistent work list and bounded automation.

Everything here runs in the single studio worker. The runner only starts work
that a person approved for exactly this file, text, channel and time, or that
lies inside a policy the person confirmed beforehand.
"""

import asyncio
import hashlib
import json
import re
import shutil
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import accounts as remote
from . import (
    briefing,
    evidence,
    findings,
    ledger,
    media,
    polish,
    refine,
    rework,
    sources,
)
from .accounts import Problem
from .work import Stop, Work  # noqa: F401 - part of the public surface

DAY = 86400
GRACE = 3600
VIDEO = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Plan(Strict):
    """One approval for an explicit list of clips."""

    ids: list[str] = Field(min_length=1, max_length=20)
    channel: str = Field(min_length=1)
    visibility: Literal["private", "public"]
    submit: bool = False
    synthetic: bool = False
    verified: bool = False
    spoken: bool = False
    start: float | None = None
    gap: int = Field(default=60, ge=5, le=10080)


class Policy(Strict):
    mode: Literal["guided", "batch", "rule"]
    channel: str = ""
    daily: int = Field(default=2, ge=1, le=20)
    gap: int = Field(default=120, ge=10, le=1440)
    start_hour: int = Field(default=9, ge=0, le=23)
    end_hour: int = Field(default=21, ge=1, le=24)
    visibility: Literal["private", "public"] = "public"
    submit: bool = False
    folder: str = Field(default="", max_length=1024)
    count: int = Field(default=1, ge=1, le=10)
    exceptions: str = Field(default="", max_length=500)
    confirmed: bool = False


class Manual(Strict):
    """A campaign without a readable interface."""

    name: str = Field(min_length=2, max_length=120)
    url: str = Field(default="", max_length=400)
    brief: str = Field(default="", max_length=8000)
    rate: int | None = Field(default=None, ge=0, le=10_000_000)
    currency: str = Field(default="usd", pattern=r"^[a-z]{3}$")
    membership: Literal["joined", "invited", "available"] = "joined"


class Audience(Strict):
    languages: list[Literal["de", "en"]] = []
    countries: dict[str, float] = {}


class Proof(Strict):
    key: str
    note: str = Field(default="", max_length=600)
    value: float | None = Field(default=None, ge=0, le=1e9)
    remove: bool = False


class Decision(Strict):
    state: Literal["accepted", "rejected", "requested", ""]
    reason: str = Field(default="", max_length=600)


class Payment(Strict):
    state: Literal["open", "credited", "paid", ""]
    amount: float = Field(default=0, ge=0, le=1e7)
    currency: str = Field(default="usd", pattern=r"^[a-z]{3}$")
    note: str = Field(default="", max_length=300)


class Cost(Strict):
    amount: float = Field(gt=0, le=1e7)
    currency: str = Field(default="usd", pattern=r"^[a-z]{3}$")
    campaign: str = ""
    note: str = Field(default="", max_length=200)


def info_size(path):
    return path.stat().st_size


def parse(model, data):
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        field = ".".join(str(p) for p in exc.errors()[0]["loc"])
        raise Problem(f"Eingabe prüfen: {field or 'Werte'}.") from None


class Flow(Work):
    # Publishing without a person stays off until the operator releases it in code.
    # Until then the rule mode only rehearses. See WINDOWS.md.
    unattended = False

    # --- evidence and state ---------------------------------------------------

    def log(self, job, kind, text, **extra):
        with self.lock:
            ledger.note(job, kind, text, **extra)
            self.save(self.data)

    def problems(self, job, visibility="private"):
        """Everything that stands between this clip and a release."""
        found = []
        if job["campaign"]["id"] != "local":
            active = self.active(job)
            found += briefing.issues(
                job, active, job.get("title", ""), job.get("description", "")
            )
            found += [f["title"] for f in findings.outstanding(job)]
            if visibility == "public":
                found += self.public_problems(job, active)
        else:
            found += [
                f["title"] for f in findings.outstanding(job) if f["level"] == "block"
            ]
            found += (job.get("audit") or {}).get("errors", [])
        return list(dict.fromkeys(found))

    def public_problems(self, job, active):
        found = []
        if not active:
            return found
        rules = briefing.current(active["rules"])
        if (self.data.get("stopped") or {}).get(job["campaign"]["id"]):
            found.append("Diese Kampagne ist angehalten.")
        if active.get("evidence") is not None and (
            open_rules := evidence.unclear(active)
        ):
            labels = ", ".join(evidence.FIELDS[f][0] for f in open_rules)
            found.append(f"Ohne Fundstelle und ungeprüft: {labels}. Im Profil abhaken.")
        if campaign_stale := self.unchecked(job):
            found.append(campaign_stale)
        campaign = next(
            (c for c in self.data["campaigns"] if c["id"] == job["campaign"]["id"]),
            None,
        )
        if campaign and briefing.outdated(campaign, active):
            found.append("Kampagnentext beim Anbieter geändert. Briefing neu einlesen.")
        clarified = active.get("clarified") or {}
        if any(c not in clarified for c in active.get("conflicts") or []):
            found.append("Widersprüche im Briefing zuerst klären.")
        if rules["external_approval"] and "external_approval" not in (
            job.get("proofs") or {}
        ):
            found.append("Vorabfreigabe des Veranstalters belegen.")
        if rules["deadline"] and rules["deadline"] < time.strftime("%Y-%m-%d"):
            found.append("Frist der Kampagne ist abgelaufen.")
        return found

    def unchecked(self, job):
        """Campaigns entered by hand have no interface that could confirm them."""
        target = next(
            (c for c in self.data["campaigns"] if c["id"] == job["campaign"]["id"]),
            None,
        )
        if (
            target
            and target.get("manual")
            and time.time() - target.get("checked", 0) > DAY
        ):
            return "Von Hand erfasste Kampagne: Status beim Anbieter heute prüfen und bestätigen."
        return ""

    def refresh_findings(self, job, edit=None):
        if edit is None:
            with suppress(Problem):
                edit = rework.load(self.folder(job))
        similar = self.similar_uploads(job) if job.get("fingerprint") else []
        self.save(job, findings=findings.collect(job, edit, similar))

    def release_key(self, job, channel, visibility, submit, synthetic, at=None):
        """Approval is bound to file, text, duties, profile, channel, visibility, labels and time."""
        values = [
            job.get("fingerprint"),
            job.get("title"),
            job.get("description"),
            job.get("prefix"),
            job.get("brief_id"),
            job["campaign"]["id"] != "local",
            bool(briefing.manual(job, self.active(job))),
            at,
            channel,
            visibility,
            bool(submit),
            bool(synthetic),
        ]
        return hashlib.sha256(json.dumps(values).encode()).hexdigest()

    def release_changes(self, job):
        """Name what changed since the approval."""
        release = job.get("release")
        if not release:
            return []
        names = {
            "fingerprint": "Videodatei",
            "title": "Titel",
            "description": "Beschreibung",
            "prefix": "Pflichtangaben",
            "brief_id": "Kampagnenprofil",
        }
        found = [
            n
            for f, n in names.items()
            if f in release["of"] and release["of"].get(f) != job.get(f)
        ]
        active = self.active(job)
        if job.get("brief_id") and (not active or active["version"] != job["brief_id"]):
            found.append("Kampagnenprofil")
        if (self.data.get("channel") or {}).get("id") != release["channel"]:
            found.append("Kanal")
        return list(dict.fromkeys(found))

    def validate_release(self, job):
        release = job.get("release")
        changed = self.release_changes(job)
        if release and changed and release["status"] == "planned":
            self.hold(job, "Geändert seit der Freigabe: " + ", ".join(changed) + ".")

    def hold(self, job, reason):
        release = dict(job.get("release") or {}, status="held", reason=reason)
        with self.store.transaction():
            self.store.revoke(job["id"], "stale")
            self.save(job, release=release)
        self.log(job, "held", reason)

    # --- corrections ----------------------------------------------------------

    def logo(self, job):
        if not job.get("logo"):
            return None
        path = briefing.logo_path(self.root, job["logo"])
        if (
            not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != job["logo"]
        ):
            raise Problem("Logo fehlt oder wurde verändert. Profil erneut speichern.")
        return path

    def derive(self, edit, lead):
        """Map observations from the scene to the finished clip, all by the same cut list."""
        plan = rework.plan(edit, lead)
        parts = rework.parts_of(plan)
        words = rework.move_words(edit["words"], parts, lead)
        heard = [
            (rework.place(a, plan), rework.place(b, plan))
            for a, b in edit.get("heard", [])
        ]
        length = sum(b - a for a, b in parts) + lead
        return {
            "uncaptioned": rework.uncaptioned(words, length, heard),
            "words_low": [
                {"t": w["s"], "w": w["w"]}
                for w in words
                if re.search(r"\d", w["w"]) and w.get("p", 1) < 0.5
            ],
            "suggestions": edit["cuts"],
            "refine": refine.summary(edit),
            "scene_file": edit.get("scene_file", "scene.mp4"),
            "shots": edit.get("shots", []),
            "scene": edit["duration"],
            "framed": [list(s) for s in (edit.get("auto") or {}).get("segments", [])],
            "listening": edit.get("listening") or {},
            "recovered": [
                {"t": w["s"], "w": w["w"]} for w in words if w.get("recovered")
            ],
        }

    def rerender(self, job, edit, *, reason="Korrektur", **updates):
        """New version from the scene copy. The old one stays active until this one is complete."""
        with self.step(job, "edit", reason):
            self.rebuild(job, edit, reason, updates)

    def rebuild(self, job, edit, reason, updates):
        folder = self.folder(job)
        started = time.monotonic()
        self.progress("Korrektur rendern")
        meta = media.compose(folder, job, edit, self.logo(job))
        name = media.commit(folder, f"clip-{uuid.uuid4().hex}.mp4")
        rework.store(folder, edit)
        base = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        if meta["text"] != job.get("text"):
            updates.setdefault("copy_review", None)
        # Persist the new base first, so an interruption never points to a missing file.
        self.save(
            job,
            **meta,
            **self.derive(edit, meta["lead"]),
            **updates,
            base=name,
            export=name,
            base_hash=base,
            fingerprint=base,
            variant=None,
            audit=None,
            revisions=job.get("revisions", 0) + 1,
        )
        if job.get("hook"):
            self.change_hook(
                job, job["hook"], inner=True, hook_source=job.get("hook_source", "")
            )
        else:
            self.progress("Gerenderte MP4 prüfen")
            self.save(job, audit=self.audit(job, reason))
        self.revise(job, reason)
        self.refresh_findings(job, edit)
        self.validate_release(job)
        self.log(
            job,
            "edit",
            f"Neu gerendert in {time.monotonic() - started:.0f} s, ohne Whisper.",
        )
        for file in folder.glob("variant-*.mp4"):
            with suppress(OSError):
                file.unlink(missing_ok=True)

    def edit_captions(self, job, data):
        folder = self.folder(job)
        edit = rework.load(folder)
        edit["words"] = self.keep_confidence(
            rework.words_from(data.get("words"), edit["duration"]), edit["words"]
        )
        if job.get("profile") != "rap":
            # Words a person added can show a second start. It is offered, never cut alone.
            for item in rework.repetitions(edit["words"]):
                if not any(
                    item["start"] < c["end"] and c["start"] < item["end"]
                    for c in edit["cuts"]
                ):
                    edit["cuts"].append(dict(item, clear=False))
        # Proposals for words that are no longer there are outdated.
        gone = refine.refresh(edit)
        if gone:
            self.log(job, "edit", f"{gone} veraltete Schnittvorschläge entfernt.")
        self.rerender(job, edit, reason="Untertitel geändert")

    def keep_confidence(self, words, previous):
        """An untouched word keeps its recognition score, an edited one counts as checked."""
        known = {round(w["s"], 2): w for w in previous}
        for word in words:
            old = known.get(round(word["s"], 2))
            if not old:
                continue
            # The place in the recording stays traceable, whatever the new spelling is.
            word["ids"] = old.get("ids", [])
            if old["w"] == word["w"]:
                word.update(
                    {
                        k: old[k]
                        for k in ("p", "was", "by", "intended", "estimated")
                        if k in old
                    }
                )
            else:
                # Typed by a person, so its place is checked. A wrong brand still counts as an error.
                word["checked"] = True
        return words

    def chosen_cuts(self, job, edit, ids):
        if not isinstance(ids, list) or not {c["id"] for c in edit["cuts"]} >= set(ids):
            raise Problem("Schnittvorschlag nicht mehr aktuell.")
        picked = [c for c in edit["cuts"] if c["id"] in ids]
        if any(refine.partner(picked, c, edit["words"]) for c in picked):
            raise Problem("Beide Anläufe derselben Wiederholung sind gewählt. Einen davon behalten.")  # fmt: skip
        for cut in edit["cuts"]:
            chosen = cut["id"] in ids
            if chosen != cut["applied"]:
                # A decision by hand outlives every later check by a model.
                cut.update(manual=True, declined=not chosen)
                cut.pop("stale", None)
            cut["applied"] = chosen
        if rework.length(edit) < job["low"]:
            raise Problem(f"Der Clip wäre kürzer als {job['low']} s.")
        return edit

    def make_variant(self, job, data):
        folder = self.folder(job)
        edit = self.chosen_cuts(job, rework.load(folder), data.get("cuts"))
        self.progress("Vergleichsfassung rendern")
        meta = media.compose(folder, job, edit, self.logo(job))
        name = f"variant-{uuid.uuid4().hex}.mp4"
        (folder / "work" / "clip.mp4").replace(folder / name)
        shutil.rmtree(folder / "work", ignore_errors=True)
        for file in folder.glob("variant-*.mp4"):
            if file.name != name:
                with suppress(OSError):
                    file.unlink()
        self.save(
            job,
            variant={
                "file": name,
                "cuts": data["cuts"],
                "duration": meta["duration"],
                "text": meta["text"],
            },
        )

    def apply_cuts(self, job, data):
        edit = self.chosen_cuts(job, rework.load(self.folder(job)), data.get("cuts"))
        self.rerender(job, edit, reason="Schnitt geändert")

    def set_framing(self, job, data):
        edit = rework.load(self.folder(job))
        edit["shots"] = rework.shots_from(data.get("shots"), edit["duration"])
        self.rerender(job, edit, reason="Bildausschnitt geändert")

    def fix_brand(self, job, data):
        """Take over one spelling for all matching words of the clip or the batch."""
        item = next(
            (
                f
                for f in job.get("findings", [])
                if f["id"] == data.get("finding") and f["kind"] == "brand"
            ),
            None,
        )
        if not item:
            raise Problem("Befund nicht mehr aktuell.")
        targets = [job]
        if data.get("batch") and job.get("batch"):
            targets = [
                j
                for j in self.data["jobs"]
                if j.get("batch") == job["batch"]
                and j["phase"] == "preview"
                and not j.get("removed")
            ]
        wrong = rework.plain(item["wrong"])
        for target in targets:
            fields = {}
            for field in ("title", "hook"):
                old = target.get(field) or ""
                new = " ".join(
                    rework.respell(t, item["term"]) if rework.plain(t) == wrong else t
                    for t in old.split()
                )
                if new != old and wrong in {rework.plain(t) for t in old.split()}:
                    fields[field] = new
            edit = rework.load(self.folder(target))
            hits = [w for w in edit["words"] if rework.plain(w["w"]) == wrong]
            for word in hits:
                word.setdefault("was", word["w"])
                word.update(w=rework.respell(word["w"], item["term"]), by="Bestätigt")
                word.pop("intended", None)
            if hits or "hook" in fields:
                self.rerender(target, edit, reason="Schreibweise übernommen", **fields)
            elif fields:
                self.save(target, **fields, copy_review=None)
                self.refresh_findings(target, edit)
                self.validate_release(target)

    def recheck(self, job):
        """Carry a clip over to the changed profile. Only affected steps run again."""
        active = self.active(job)
        if not active or not job.get("rules"):
            raise Problem("Kein bestätigtes Kampagnenprofil vorhanden.")
        old, new = briefing.current(job["rules"]), briefing.current(active["rules"])
        if new["language"] not in ("auto", job["language"]):
            raise Problem(
                "Die Sprache im Profil hat sich geändert. Bitte neu schneiden."
            )
        if new["file_only"] and (
            job.get("source_id") or not job.get("source_confirmed")
        ):
            raise Problem(
                "Das Profil verlangt jetzt die Originaldatei. Bitte neu schneiden."
            )
        if not new["low"] <= job["duration"] <= new["high"]:
            raise Problem(
                f"Neue Länge {new['low']}–{new['high']} s passt nicht zu {job['duration']} s. Schnitt ändern oder neu schneiden."
            )
        tags = list(dict.fromkeys([*job.get("tags", "").split(), *new["tags"]]))
        label = job["prefix"].splitlines()[0]
        prefix = (label + "\n" + " ".join(tags)).strip()
        rest = job.get("description", "").removeprefix(job["prefix"])
        fields = dict(
            rules=active["rules"],
            brief_id=active["version"],
            logo=active["logo"] if new["watermark"] else "",
            low=new["low"],
            high=new["high"],
            tags=" ".join(tags),
            prefix=prefix,
            description=prefix + rest,
            copy_review=None,
            local_only=new["local_only"] or bool(job.get("auto")),
        )
        picture = any(old[f] != new[f] for f in evidence.RENDER_FIELDS) or fields[
            "logo"
        ] != job.get("logo", "")
        edit = rework.load(self.folder(job))
        self.save(job, **fields)
        corrected = rework.glossary(edit["words"], polish.terms(job), new["aliases"])
        if picture or corrected:
            self.rerender(job, edit, reason="Neues Kampagnenprofil")
        else:
            self.progress("Gegen das neue Profil prüfen")
            self.save(job, audit=self.audit(job, "Neues Profil, Bild unverändert"))
            self.refresh_findings(job, edit)
        self.validate_release(job)
        self.log(
            job,
            "recheck",
            "An die neue Profilfassung angepasst"
            + (
                " und neu gerendert."
                if picture or corrected
                else ", ohne neuen Export."
            ),
        )

    # --- releases -------------------------------------------------------------

    def policy(self, campaign):
        return (self.data.get("policies") or {}).get(campaign) or Policy(
            mode="guided"
        ).model_dump()

    def approve(self, plan):
        jobs = []
        for uid in dict.fromkeys(plan.ids):
            job = next((j for j in self.data["jobs"] if j["id"] == uid), None)
            if (
                not job
                or job["phase"] != "preview"
                or job["demo"]
                or job.get("removed")
            ):
                raise Problem("Nur fertige Vorschauen lassen sich freigeben.")
            jobs.append(job)
        if plan.channel != (self.data.get("channel") or {}).get("id"):
            raise Problem("Kanal hat gewechselt. Auswahl prüfen.")
        if plan.submit and plan.visibility != "public":
            raise Problem("Private Uploads können nicht eingereicht werden.")
        now = time.time()
        if plan.start is not None and not now - 300 <= plan.start <= now + 90 * DAY:
            raise Problem("Startzeit muss in den nächsten 90 Tagen liegen.")
        for job in jobs:
            name = job.get("title") or job["campaign"]["name"]
            local = job["campaign"]["id"] == "local"
            if (
                len(jobs) > 1
                and not local
                and self.policy(job["campaign"]["id"])["mode"] == "guided"
            ):
                raise Problem(
                    "Für eine gemeinsame Freigabe den Stapelbetrieb dieser Kampagne einschalten."
                )
            if local and plan.visibility == "public":
                raise Problem(
                    "Eigene Aufnahmen sind derzeit nur als privater Testupload vorgesehen."
                )
            if plan.submit and briefing.manual(job, self.active(job)):
                raise Problem(f"„{name}“ muss manuell eingereicht werden.")
            found = self.problems(job, plan.visibility)
            if found:
                raise Problem(f"„{name}“ ist noch nicht bereit: {found[0]}")
            if self.active(job) and not self.reviewed(job):
                raise Problem(f"„{name}“ braucht eine aktuelle Textprüfung.")
            if self.active(job) and not (plan.verified and plan.spoken):
                raise Problem(
                    "Quelle, Aussage, Untertitel, Logo und hörbare Werbung bestätigen."
                )
        at = plan.start or now
        for i, job in enumerate(jobs):
            self.release(
                job, plan.channel, plan.visibility, plan.submit, plan.synthetic,
                at + i * plan.gap * 60, "batch" if len(jobs) > 1 else "single",
                plan.verified, plan.spoken,
            )  # fmt: skip

    def release(
        self,
        job,
        channel,
        visibility,
        submit,
        synthetic,
        at,
        mode,
        verified,
        spoken,
        **extra,
    ):
        key = self.release_key(job, channel, visibility, submit, synthetic, at)
        with self.store.transaction():
            approval = self.store.approve(
                job["id"],
                key,
                dict(channel=channel, visibility=visibility, submit=submit, synthetic=synthetic, at=at, mode=mode,
                     revision=job.get("revision_id"), title=job.get("title"), fingerprint=job.get("fingerprint")),
            )  # fmt: skip
        self.save(
            job,
            hold=None,
            approved_at=time.time(),
            release=dict(
                id=approval,
                key=key,
                of={
                    f: job.get(f)
                    for f in (
                        "fingerprint",
                        "title",
                        "description",
                        "prefix",
                        "brief_id",
                    )
                },
                channel=channel,
                visibility=visibility,
                submit=submit,
                synthetic=synthetic,
                verified=verified,
                spoken=spoken,
                approved=time.time(),
                at=at,
                mode=mode,
                status="planned",
                **extra,
            ),
        )
        self.log(
            job,
            "release",
            f"Freigegeben für {time.strftime('%d.%m.%Y %H:%M', time.localtime(at))} · {'öffentlich' if visibility == 'public' else 'privat'}",
        )

    def reviewed(self, job):
        review = job.get("copy_review") or {}
        return bool(
            review.get("text")
            and review.get("title") == job.get("title")
            and review.get("description") == job.get("description")
            and review.get("hook") == job.get("hook", "")
        )

    def run_release(self, job):
        release = job["release"]
        changed = self.release_changes(job)
        key = self.release_key(
            job,
            release["channel"],
            release["visibility"],
            release["submit"],
            release["synthetic"],
            release["at"],
        )
        if changed or key != release["key"]:
            return self.hold(
                job,
                "Geändert seit der Freigabe: "
                + (", ".join(changed) or "Angaben")
                + ".",
            )
        if release["mode"] == "rule":
            reasons = self.auto_holds(job)
            if not self.unattended:
                reasons.insert(
                    0, "Unbeaufsichtigte Veröffentlichung ist nicht freigeschaltet."
                )
            if release.get("policy") != self.policy(job["campaign"]["id"]).get("id"):
                reasons.insert(0, "Automatikregeln wurden geändert.")
            if reasons:
                self.save(job, hold=reasons)
                return self.hold(job, reasons[0])
        from .app import Action

        try:
            self.publish(
                job,
                Action(
                    action="upload",
                    job=job["id"],
                    approved=True,
                    visibility=release["visibility"],
                    submit=release["submit"],
                    synthetic=release["synthetic"],
                    verified=release["verified"],
                    spoken=release["spoken"],
                    title=job["title"],
                    description=job["description"],
                    channel=release["channel"],
                    fingerprint=job["fingerprint"],
                ),
                release.get("id"),
            )
        except Exception as exc:
            # Other clips of the same batch keep their own schedule.
            if job.get("video"):
                self.save(job, release=dict(job["release"], status="done"))
                self.log(job, "open", self.message(exc))
            else:
                self.hold(job, self.message(exc))
            raise
        self.save(job, release=dict(job["release"], status="done"))

    def reconcile(self, job, service=None):
        """Ask YouTube before anyone thinks about a second upload."""
        if job["phase"] != "uncertain":
            raise Problem("Für diesen Clip ist kein Abgleich nötig.")
        self.progress("Upload mit YouTube abgleichen")
        service = service or remote.youtube(self.vault)
        if remote.channel(service)["id"] != job["owner"]:
            raise Problem(
                "Anderer Kanal verbunden. Für den Abgleich den ursprünglichen Kanal verbinden."
            )
        taken = {j.get("video") for j in self.data["jobs"]}
        hits = [
            h
            for h in remote.find_uploads(
                service, job["title"], job["sent"], job.get("duration", 0)
            )
            if h["id"] not in taken
        ]
        check = {
            "at": time.time(),
            "tries": (job.get("reconciled") or {}).get("tries", 0) + 1,
            "hits": [h["id"] for h in hits],
            "ok": True,
        }
        if len(hits) == 1:
            self.store.close_actions(
                job["id"], "upload", "confirmed", {"video": hits[0]["id"]}
            )
            self.save(
                job,
                video=hits[0]["id"],
                sent=hits[0]["at"],
                phase="uploaded",
                error="",
                reconciled=check,
                url="https://www.youtube.com/shorts/" + hits[0]["id"],
            )
            if job.get("release"):
                self.save(job, release=dict(job["release"], status="done", reason=""))
            self.log(
                job,
                "upload",
                "Upload im Abgleich gefunden und übernommen.",
                video=hits[0]["id"],
            )
            self.inspect(service, job)
            return True
        self.save(job, reconciled=check)
        if len(hits) > 1:
            self.log(
                job,
                "incident",
                "Mehrere passende Uploads gefunden. In YouTube Studio prüfen.",
            )
        else:
            self.log(
                job,
                "reconcile",
                "Kein passender Upload gefunden. Der Clip bleibt gesperrt.",
            )
        return False

    def confirm_absent(self, job):
        """Only a person who looked into YouTube Studio may unlock the clip."""
        if job["phase"] != "uncertain":
            raise Problem("Für diesen Clip ist keine Entsperrung nötig.")
        # A failed connection is no comparison. Only an answer from YouTube counts.
        check = job.get("reconciled") or {}
        if not check.get("ok") or check["hits"]:
            raise Problem("Zuerst den Upload mit YouTube abgleichen.")
        if time.time() - job["sent"] < 15 * 60:
            raise Problem(
                "YouTube kann Uploads verzögert anzeigen. Frühestens 15 Minuten nach dem Versuch entsperren."
            )
        with self.store.transaction():
            self.store.close_actions(job["id"], "upload", "absent")
            self.save(job, phase="preview", error="", release=None, requested=None)
        self.log(
            job,
            "unlock",
            "Nach Kontrolle in YouTube Studio entsperrt. Kein Upload vorhanden.",
        )

    # --- automation -----------------------------------------------------------

    def proven(self, campaign):
        """One accepted public clip of this campaign on the connected channel."""
        owner = (self.data.get("channel") or {}).get("id")
        return any(
            j["campaign"]["id"] == campaign
            and j.get("owner") == owner
            and j.get("requested") == "public"
            and ledger.decision(j) == "accepted"
            for j in self.data["jobs"]
        )

    def set_policy(self, campaign, raw):
        policy = parse(Policy, raw)
        target = next((c for c in self.data["campaigns"] if c["id"] == campaign), None)
        if not target:
            raise Problem("Aktive Kampagne wählen.")
        active = (self.data.get("profiles") or {}).get(campaign)
        if policy.mode == "rule":
            if not self.proven(campaign):
                raise Problem(
                    "Der Regelbetrieb braucht zuerst einen angenommenen Clip dieser Kampagne auf diesem Kanal."
                )
            if not active:
                raise Problem("Zuerst das Kampagnenprofil bestätigen.")
            if evidence.unclear(active):
                labels = [evidence.FIELDS[f][0] for f in evidence.unclear(active)]
                raise Problem(
                    "Im Profil sind Pflichtregeln offen: " + ", ".join(labels) + "."
                )
            if not policy.confirmed:
                raise Problem(
                    "Rechte am Material und Grenzen der Automatik bestätigen."
                )
            if policy.start_hour >= policy.end_hour:
                raise Problem("Das Zeitfenster muss am selben Tag enden.")
            if policy.channel != (self.data.get("channel") or {}).get("id"):
                raise Problem("Den verbundenen Kanal auswählen.")
            if policy.submit and briefing.manual({"campaign": target}, active):
                raise Problem("Diese Kampagne verlangt eine manuelle Einreichung.")
            if policy.folder:
                path = Path(policy.folder)
                if not path.is_absolute() or not path.is_dir():
                    raise Problem("Der Materialordner ist nicht erreichbar.")
        previous = self.policy(campaign)
        value = dict(
            policy.model_dump(),
            id=uuid.uuid4().hex,
            at=time.time(),
            version=active["version"] if active else "",
            seen=previous.get("seen", []),
        )
        self.save(
            self.data, policies={**(self.data.get("policies") or {}), campaign: value}
        )

    def auto_holds(self, job):
        policy = self.policy(job["campaign"]["id"])
        active = self.active(job)
        if policy["mode"] != "rule" or not active:
            return ["Regelbetrieb ist für diese Kampagne nicht eingeschaltet."]
        reasons = []
        if policy["version"] != active["version"]:
            reasons.append(
                "Pflichtregeln haben sich geändert. Automatik neu bestätigen."
            )
        if evidence.unclear(active):
            reasons.append("Im Profil sind Pflichtregeln offen.")
        if policy["channel"] != (self.data.get("channel") or {}).get("id"):
            reasons.append("Ein anderer Kanal ist verbunden.")
        reasons += self.problems(job, policy["visibility"])
        reasons += self.public_problems(job, active)
        words = [
            w.strip().casefold() for w in policy["exceptions"].split(",") if w.strip()
        ]
        hit = next((w for w in words if w in job.get("text", "").casefold()), None)
        if hit:
            reasons.append(f"Ausnahmebegriff „{hit}“ kommt vor.")
        if not job.get("voice_mixed"):
            reasons.append("Gesprochener Werbehinweis ist nicht nachgewiesen.")
        notice = (job.get("audit") or {}).get("notice")
        if job.get("voice_covers") or notice in ("covered", "late"):
            # Confirming the finding does not make the notice audible for a machine.
            at = (job.get("audit") or {}).get("notice_at") or job.get("voice_conflict")
            reasons.append(
                "Werbehinweis liegt nicht frei"
                + (f" ({at[0]:.2f}–{at[1]:.2f} s)" if at else "")
                + ". Freigabe nur von Hand."
            )
        speech = (job.get("audit") or {}).get("speech") or {}
        # A differing small word is a question for a person, confirmed like any other finding.
        if speech.get("open") or any(
            i["kind"] != "wording" for i in speech.get("issues") or []
        ):
            reasons.append("Ton und Untertitel sind nicht als übereinstimmend belegt.")
        review = job.get("copy_review") or {}
        verdict = review.get("verdict")
        if not self.reviewed(job) or not verdict:
            reasons.append("Keine auswertbare Textprüfung vorhanden.")
        elif verdict["violations"] or verdict["unsure"] or not verdict["standalone"]:
            first = [
                *verdict["violations"],
                *verdict["unsure"],
                "Aussage ohne Vorwissen unklar",
            ][0]
            reasons.append("Textprüfung: " + first)
        return list(dict.fromkeys(reasons))

    def slot(self, policy, now, extra=()):
        """Next free time inside window, daily limit and distance of this channel."""
        times = sorted(
            [
                j["release"]["at"]
                for j in self.data["jobs"]
                if (j.get("release") or {}).get("status") == "planned"
                and j["release"]["channel"] == policy["channel"]
            ]
            + [
                j["sent"]
                for j in self.data["jobs"]
                if j.get("owner") == policy["channel"]
                and j.get("sent")
                and j.get("requested") == policy["visibility"]
            ]
            + list(extra)
        )
        gap = policy["gap"] * 60
        at = now + 60
        for _ in range(3000):
            local = time.localtime(at)
            if local.tm_hour >= policy["end_hour"]:
                at = time.mktime(
                    (
                        local.tm_year,
                        local.tm_mon,
                        local.tm_mday + 1,
                        policy["start_hour"],
                        0,
                        0,
                        0,
                        0,
                        -1,
                    )
                )
                continue
            if local.tm_hour < policy["start_hour"]:
                at = time.mktime(
                    (
                        local.tm_year,
                        local.tm_mon,
                        local.tm_mday,
                        policy["start_hour"],
                        0,
                        0,
                        0,
                        0,
                        -1,
                    )
                )
                continue
            today = time.strftime("%Y%m%d", local)
            if (
                sum(time.strftime("%Y%m%d", time.localtime(t)) == today for t in times)
                >= policy["daily"]
            ):
                at = time.mktime(
                    (
                        local.tm_year,
                        local.tm_mon,
                        local.tm_mday + 1,
                        policy["start_hour"],
                        0,
                        0,
                        0,
                        0,
                        -1,
                    )
                )
                continue
            near = next((t for t in times if abs(t - at) < gap), None)
            if near is None:
                return at
            at = near + gap
        raise Problem("Kein freier Termin innerhalb der Grenzen gefunden.")

    def consider(self, job):
        """Decide once whether an automatically produced clip may be scheduled."""
        from .app import Action

        policy = self.policy(job["campaign"]["id"])
        # The drafting step already reviews the text, but only a check yields a verdict.
        if not self.reviewed(job) or not job["copy_review"].get("verdict"):
            try:
                self.review(
                    job,
                    Action(
                        action="check",
                        title=job["title"],
                        description=job["description"],
                    ),
                )
            except Problem as exc:
                self.save(job, hold=[str(exc)])
                return
        reasons = self.auto_holds(job)
        if reasons:
            self.save(job, hold=reasons)
            self.log(job, "held", reasons[0])
            return
        at = self.slot(policy, time.time())
        if not self.unattended:
            # A complete rehearsal: everything is decided, nothing is released or sent.
            self.save(
                job,
                rehearsal={"at": at, "channel": policy["channel"], "visibility": policy["visibility"], "submit": policy["submit"]},
                hold=["Probelauf bestanden. Die Veröffentlichung braucht deine Freigabe."],
            )  # fmt: skip
            self.log(
                job,
                "rehearsal",
                f"Probelauf: wäre für {time.strftime('%d.%m.%Y %H:%M', time.localtime(at))} geplant worden.",
            )
            return
        self.release(
            job, policy["channel"], policy["visibility"], policy["submit"], False,
            at, "rule", True, True, policy=policy["id"],
        )  # fmt: skip

    def rehearse(self, campaign):
        """Show for all finished clips what the rule mode would do, without doing it."""
        policy = self.policy(campaign)
        if policy["mode"] != "rule":
            raise Problem("Zuerst Grenzen für den Regelbetrieb speichern.")
        rows, planned = [], []
        for job in self.data["jobs"]:
            if (
                job["campaign"]["id"] != campaign
                or job["phase"] != "preview"
                or job.get("removed")
                or job["demo"]
            ):
                continue
            reasons = self.auto_holds(job)
            at = None
            if not reasons:
                at = self.slot(policy, time.time(), planned)
                planned.append(at)
            rows.append(
                {
                    "job": job["id"],
                    "title": job.get("title", ""),
                    "at": at,
                    "reasons": reasons,
                }
            )
        self.save(
            self.data,
            rehearsals={
                **(self.data.get("rehearsals") or {}),
                campaign: {"at": time.time(), "rows": rows},
            },
        )

    def material(self):
        """First unused file in a confirmed source folder, best suited campaign first."""
        from . import fit

        policies = self.data.get("policies") or {}
        for row in fit.rank(self.data, self.data.get("can_submit")):
            policy = policies.get(row["id"])
            if (self.data.get("stopped") or {}).get(row["id"]):
                continue
            if (
                not policy
                or policy["mode"] != "rule"
                or not policy["folder"]
                or row["state"] == "fail"
            ):
                continue
            # Produce at most three days ahead of the daily limit.
            ahead = sum(
                j["campaign"]["id"] == row["id"]
                and (j.get("release") or {}).get("status") == "planned"
                for j in self.data["jobs"]
            )
            if ahead >= 3 * policy["daily"]:
                continue
            # Do not pile up clips while earlier ones still wait for a person.
            if any(
                j["campaign"]["id"] == row["id"]
                and j.get("hold")
                and j["phase"] == "preview"
                and not j.get("removed")
                for j in self.data["jobs"]
            ):
                continue
            try:
                files = sorted(Path(policy["folder"]).iterdir())
            except OSError:
                continue
            for path in files:
                try:
                    info = path.stat()
                except OSError:
                    continue
                key = f"{path.name}|{info.st_size}|{int(info.st_mtime)}"
                if (
                    path.suffix.lower() in VIDEO
                    and path.is_file()
                    and 0 < info.st_size <= 4 * 1024**3
                    and time.time() - info.st_mtime > 60
                    and key not in policy["seen"]
                ):
                    return row["id"], path, key
        return None

    def intake(self, campaign, path, key):
        from .app import new_job

        policy = self.policy(campaign)
        policy["seen"] = [*policy["seen"], key][-500:]
        self.save(self.data)
        target = next(c for c in self.data["campaigns"] if c["id"] == campaign)
        active = self.data["profiles"][campaign]
        rules = briefing.current(active["rules"])
        job = new_job(target)
        job.update(
            low=rules["low"],
            high=rules["high"],
            language="" if rules["language"] == "auto" else rules["language"],
            profile="speech",
            whisper=None,
            rights=True,
            use_ai=True,
            auto_voice=True,
            auto_hook=True,
            speaker_zoom=True,
            cache=True,
            count=policy["count"],
            source_id="",
            tags=" ".join(rules["tags"]),
            exclude=policy["exceptions"],
            auto=policy["id"],
            source_name=path.name,
            # No paid cloud requests while nobody is watching.
            local_only=not self.unattended,
        )
        briefing.attach(job, active, active["id"], "", True)
        self.progress("Material übernehmen")
        folder = self.allocate(job)
        sha = hashlib.sha256()
        try:
            with (
                path.open("rb") as source,
                (folder / "source.mp4").open("wb") as stream,
            ):
                while chunk := source.read(1024**2):
                    sha.update(chunk)
                    stream.write(chunk)
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            raise Problem(
                "Material konnte nicht übernommen werden. Speicherplatz prüfen."
            ) from None
        self.register_source(
            job, sha.hexdigest(), path.name, info_size(folder / "source.mp4")
        )
        self.render(job, sha.hexdigest())

    # --- persistent work list -------------------------------------------------

    def recover(self):
        """Continue after a restart. An interrupted upload is never repeated."""
        for job in self.data["jobs"]:
            if job["phase"] == "rendering":
                head = self.head(job)
                if head and self.restartable(head):
                    job.update(phase="waiting", error="")
                else:
                    job.update(
                        phase="failed",
                        error=self.ask_source(head)
                        if head
                        else "Schnitt unterbrochen. Bitte neu erstellen.",
                        resumable=bool(head and head.get("source_ref")),
                    )
            if job["phase"] == "uploading":
                job.update(
                    phase="uncertain",
                    error="Upload unterbrochen. Abgleich mit YouTube nötig.",
                )
                if job.get("release"):
                    job["release"].update(status="held", reason="Upload unterbrochen.")
            if not job.get("removed"):
                shutil.rmtree(self.folder(job) / "work", ignore_errors=True)

    def head(self, job):
        uid = job.get("batch") or job["id"]
        return next((j for j in self.data["jobs"] if j["id"] == uid), None)

    def restartable(self, head):
        folder = self.folder(head)
        return (
            (folder / "source.mp4").is_file()
            or (bool(head.get("source_id")) and folder.is_dir())
            or (head["demo"] and folder.is_dir())
        )

    def resume(self, job):
        head = self.head(job)
        if not head or head.get("removed"):
            raise Problem(
                "Die Originaldatei liegt nicht mehr vor. Bitte neu schneiden."
            )
        if not self.restartable(head):
            raise sources.Missing(self.ask_source(head))
        for item in self.data["jobs"]:
            if (item is head or item.get("batch") == head["id"]) and item[
                "phase"
            ] == "failed":
                item.update(phase="waiting", error="")
        self.save(self.data)

    def next_step(self, now):
        """One unit of work, in order of urgency. Returns the function and its arguments."""
        jobs = [j for j in self.data["jobs"] if not j.get("removed")]
        if not self.data.get("paused"):
            due = sorted(
                (
                    j
                    for j in jobs
                    if j["phase"] == "preview"
                    and (j.get("release") or {}).get("status") == "planned"
                    and j["release"]["at"] <= now
                ),
                key=lambda j: j["release"]["at"],
            )
            for job in due:
                if (self.data.get("stopped") or {}).get(job["campaign"]["id"]):
                    continue
                if now - job["release"]["at"] > GRACE:
                    self.hold(
                        job, "Termin verpasst, weil das Studio nicht lief. Neu planen."
                    )
                    continue
                return self.run_release, job
        for job in self.data["jobs"]:
            check = job.get("reconciled") or {"at": job.get("sent", 0), "tries": 0}
            if (
                job["phase"] == "uncertain"
                and job.get("owner")
                and check["tries"] < 6
                and now - check["at"] > 600
            ):
                # Count the attempt even when the connection itself fails.
                self.save(job, reconciled=dict(check, at=now, tries=check["tries"] + 1))
                return self.reconcile, job
        old = self.expired(now)
        if old:
            return self.drop_source, old
        for job in reversed(jobs):
            if job["phase"] == "waiting" and not self.data.get("halted"):
                head = self.head(job)
                if head and self.restartable(head):
                    return self.render, head, head.get("source_hash")
                self.save(
                    job,
                    phase="failed",
                    error=self.ask_source(head)
                    if head
                    else "Auftrag unvollständig. Bitte neu schneiden.",
                    resumable=bool(head and head.get("source_ref")),
                )
        if self.data.get("paused"):
            return None
        for job in reversed(jobs):
            if (
                job.get("auto")
                and job["phase"] == "preview"
                and not job.get("release")
                and not job.get("hold")
            ):
                return self.consider, job
        found = self.material()
        if found:
            return self.intake, *found
        if (
            self.data.get("track")
            and now - self.data.get("tracked", 0) > 6 * 3600
            and self.trackable()
        ):
            return (self.track,)
        return None

    def tick(self, now=None):
        if self.busy:
            return False
        now = now or time.time()
        try:
            step = self.next_step(now)
        except Problem as exc:
            self.error = str(exc)
            return False
        if not step:
            return False
        try:
            self.start(*step)
        except HTTPException:
            return False
        return True

    def run_forever(self, interval=5):
        def loop():
            while True:
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - the work list must survive a single bad entry
                    self.error = "Auftragsliste konnte einen Eintrag nicht starten."
                time.sleep(interval)

        threading.Thread(target=loop, daemon=True).start()

    def trackable(self):
        owner = (self.data.get("channel") or {}).get("id")
        return owner and any(
            j.get("video")
            and j.get("owner") == owner
            and j.get("requested") == "public"
            for j in self.data["jobs"]
        )

    def track(self):
        self.save(self.data, tracked=time.time())
        try:
            self.refresh_metrics()
        finally:
            # Decisions of the provider do not depend on YouTube answering completely.
            for job in self.data["jobs"]:
                if job.get("receipt") and ledger.decision(job) == "pending":
                    asyncio.run(self.receipt(job))

    # --- immediate entries ----------------------------------------------------

    def quick(self, action, uid, data):
        """Small local changes that also work while a render is running."""
        with self.lock:
            if action == "pause":
                return self.save(self.data, paused=bool(data.get("on")))
            if action == "halt":
                return self.save(self.data, halted=bool(data.get("on")))
            if action == "learn":
                return self.save(self.data, learn=bool(data.get("on")))
            if action == "cancel":
                head = next((j for j in self.data["jobs"] if j["id"] == uid), None)
                if not head:
                    raise Problem("Auftrag nicht gefunden.")
                if head["phase"] == "uploading":
                    raise Problem("Ein laufender Upload lässt sich nicht abbrechen.")
                order = head.get("batch") or head["id"]
                if self.running == order:
                    self.cancelled.add(order)
                    return None
                for item in self.data["jobs"]:
                    if (
                        item["phase"] == "waiting"
                        and (item.get("batch") or item["id"]) == order
                    ):
                        item.update(
                            phase="failed", error="Auftrag abgebrochen.", resumable=True
                        )
                return self.save(self.data)
            if action == "stop":
                stopped = dict(self.data.get("stopped") or {})
                if data.get("on"):
                    stopped[uid] = time.time()
                else:
                    stopped.pop(uid, None)
                return self.save(self.data, stopped=stopped)
            if action in ("campaign", "campaign_checked", "campaign_remove"):
                return self.edit_campaign(action, uid, data)
            if action == "ai":
                value = self.ai.configure(data)
                return self.save(self.data, ai=dict(self.data.get("ai") or {}, **value))
            if action == "limit":
                from . import costs

                limit = costs.confirm(data)
                return self.save(
                    self.data, ai=dict(self.data.get("ai") or {}, limit=limit)
                )
            if action == "clarify_cost":
                amount = data.get("amount")
                if not isinstance(amount, (int, float)) or not 0 <= amount <= 1000:
                    raise Problem("Betrag in USD eintragen.")
                return self.ai.budget.clarify(uid, amount, str(data.get("note", "")))
            if action == "keep":
                job = next((j for j in self.data["jobs"] if j["id"] == uid), None)
                if not job or not job.get("keep_until"):
                    raise Problem("Für diesen Auftrag liegt keine Projektkopie vor.")
                if any(
                    (j is job or j.get("batch") == uid)
                    and j["phase"] in ("waiting", "rendering")
                    for j in self.data["jobs"]
                ):
                    raise Problem(
                        "Der Auftrag braucht das Original noch. Zuerst fertigstellen oder abbrechen."
                    )
                return self.drop_source(job)
            if action == "track":
                return self.save(self.data, track=bool(data.get("on")))
            if action == "policy":
                return self.set_policy(uid, data)
            if action == "audience":
                value = parse(Audience, data)
                if (
                    any(
                        not re.fullmatch("[A-Z]{2}", c) or not 0 <= v <= 100
                        for c, v in value.countries.items()
                    )
                    or sum(value.countries.values()) > 100.5
                ):
                    raise Problem(
                        "Länder als zweistellige Codes mit zusammen höchstens 100 % eintragen."
                    )
                return self.save(
                    self.data,
                    audience=dict(
                        value.model_dump(), source="Von Hand", at=time.time()
                    ),
                )
            if action == "cost":
                if data.get("remove"):
                    costs = [
                        c
                        for c in self.data.get("costs", [])
                        if c["id"] != data["remove"]
                    ]
                else:
                    value = parse(Cost, data).model_dump()
                    costs = [
                        *self.data.get("costs", []),
                        dict(value, id=uuid.uuid4().hex, at=time.time()),
                    ]
                return self.save(self.data, costs=costs)
            if action == "clarify":
                profile = (self.data.get("profiles") or {}).get(uid)
                text, note = data.get("text"), str(data.get("note", "")).strip()[:600]
                if not profile or text not in (profile.get("conflicts") or []):
                    raise Problem("Widerspruch nicht mehr aktuell.")
                if not note:
                    raise Problem("Kurz notieren, was mit wem geklärt wurde.")
                profile["clarified"] = {
                    **(profile.get("clarified") or {}),
                    text: {"note": note, "at": time.time()},
                }
                return self.save(self.data)
            job = next((j for j in self.data["jobs"] if j["id"] == uid), None)
            if not job:
                raise Problem("Clip nicht gefunden.")
            if action == "effort":
                seconds = data.get("seconds")
                if not isinstance(seconds, (int, float)) or not 0 < seconds <= 120:
                    raise Problem("Ungültige Zeitangabe.")
                return self.save(job, effort=job.get("effort", 0) + seconds)
            if action == "seen":
                item = next(
                    (
                        f
                        for f in job.get("findings", [])
                        if f["id"] == data.get("finding")
                    ),
                    None,
                )
                if not item or item["level"] != "check":
                    raise Problem(
                        "Dieser Befund lässt sich nur durch eine Korrektur beheben."
                    )
                seen = dict(job.get("seen") or {})
                reason = str(data.get("reason", "")).strip()[:300]
                if data.get("undo"):
                    seen.pop(item["id"], None)
                elif item.get("needs_reason") and len(reason) < 5:
                    raise Problem("Diese Entscheidung bitte kurz begründen.")
                else:
                    seen[item["id"]] = time.time()
                    if reason:
                        ledger.note(job, "decision", f"{item['title']}: {reason}")
                return self.save(job, seen=seen, hold=None)
            if action == "text":
                title, description = (
                    str(data.get("title", "")).strip(),
                    str(data.get("description", "")),
                )
                if (
                    job["phase"] != "preview"
                    or not title
                    or len(title) > 100
                    or len(description) > 4500
                ):
                    raise Problem("Titel und Beschreibung prüfen.")
                self.save(job, title=title, description=description, hold=None)
                self.refresh_findings(job)
                return self.validate_release(job)
            if action == "withdraw":
                if job["phase"] != "preview":
                    raise Problem("Der Upload läuft bereits oder ist abgeschlossen.")
                self.store.revoke(job["id"])
                self.save(
                    job,
                    release=None,
                    approved_at=None,
                    hold=["Freigabe von Hand zurückgenommen."]
                    if job.get("auto")
                    else None,
                )
                return self.log(job, "withdraw", "Freigabe zurückgenommen.")
            if action == "release_hold":
                return self.save(job, hold=None)
            if action == "proof":
                value = parse(Proof, data)
                if value.key not in ledger.PROOFS:
                    raise Problem("Unbekannter Nachweis.")
                proofs = dict(job.get("proofs") or {})
                if value.remove:
                    proofs.pop(value.key, None)
                else:
                    if not value.note.strip() and value.value is None:
                        raise Problem("Link, Notiz oder Messwert eintragen.")
                    proofs[value.key] = {
                        "note": value.note.strip(),
                        "value": value.value,
                        "at": time.time(),
                    }
                self.save(job, proofs=proofs)
                return self.log(
                    job,
                    "proof",
                    f"{ledger.PROOFS[value.key]}: {'entfernt' if value.remove else value.note.strip() or value.value}",
                )
            if action == "decision":
                value = parse(Decision, data)
                if not job.get("video"):
                    raise Problem("Noch kein bestätigter Upload.")
                if (
                    value.state in ("rejected", "requested")
                    and not value.reason.strip()
                ):
                    raise Problem("Begründung des Anbieters eintragen.")
                self.save(
                    job,
                    decision=dict(value.model_dump(), at=time.time())
                    if value.state
                    else None,
                )
                names = {
                    "accepted": "Angenommen",
                    "rejected": "Abgelehnt",
                    "requested": "Nachforderung",
                    "": "Entscheidung entfernt",
                }
                return self.log(
                    job,
                    "decision",
                    " · ".join(filter(None, [names[value.state], value.reason])),
                )
            if action == "payment":
                value = parse(Payment, data)
                if not job.get("video"):
                    raise Problem("Noch kein bestätigter Upload.")
                if value.state and not (value.amount > 0 and value.note.strip()):
                    raise Problem("Betrag und Beleg des Anbieters eintragen.")
                self.save(
                    job,
                    payment=dict(value.model_dump(), source="Von Hand", at=time.time())
                    if value.state
                    else None,
                )
                return self.log(
                    job,
                    "payment",
                    f"{value.amount / 100:.2f} {value.currency.upper()} · {value.state or 'entfernt'} · {value.note}",
                )
            if action == "incident":
                return self.log(
                    job,
                    "incident",
                    str(data.get("text", "")).strip()[:300]
                    or "Unbeabsichtigte Veröffentlichung",
                )
        raise Problem("Aktion nicht verfügbar.")

    def edit_campaign(self, action, uid, data):
        """Campaigns the interface does not list. They are always submitted by hand."""
        campaigns = self.data["campaigns"]
        target = next(
            (c for c in campaigns if c["id"] == uid and c.get("manual")), None
        )
        if action == "campaign":
            value = parse(Manual, data)
            if value.url and not re.fullmatch(
                r"https://[\w.-]+(?:/[^\s<>\"']*)?", value.url
            ):
                raise Problem("Den Link zur Kampagne mit https:// eintragen.")
            entry = {
                "id": target["id"] if target else "man_" + uuid.uuid4().hex[:16],
                "name": value.name.strip(), "brief": value.brief, "url": value.url, "kind": "cpm", "manual": True,
                "rate": {"value": value.rate, "currency": value.currency} if value.rate else None,
                "minimum": None, "checked": time.time(), "membership": value.membership,
            }  # fmt: skip
            others = [c for c in campaigns if c is not target]
            return self.save(self.data, campaigns=[*others, entry])
        if not target:
            raise Problem("Von Hand erfasste Kampagne nicht gefunden.")
        if action == "campaign_checked":
            return self.save(target, checked=time.time())
        if any(
            j["campaign"]["id"] == uid and not j.get("removed")
            for j in self.data["jobs"]
        ):
            raise Problem("Zu dieser Kampagne gibt es noch Clips.")
        return self.save(self.data, campaigns=[c for c in campaigns if c is not target])

    def register_source(self, job, sha, name, size):
        job.update(
            source_ref=self.store.source(sha, name or "Aufnahme", size), source_sha=sha
        )

    def channel_countries(self):
        self.progress("Zielgruppendaten abrufen")
        shares = remote.countries(self.vault)
        if not shares:
            raise Problem(
                "YouTube Analytics hat noch keine Länderdaten für diesen Kanal."
            )
        old = self.data.get("audience") or {}
        self.save(
            self.data,
            audience=dict(
                languages=old.get("languages", []),
                countries=shares,
                source="YouTube Analytics",
                at=time.time(),
            ),
        )

    def clip_countries(self, job):
        """Optional. A missing consent or empty report leaves the proof open."""
        rules = briefing.current(job.get("rules"))
        if not rules["share"] or job.get("requested") != "public":
            return
        try:
            shares = remote.countries(self.vault, job["video"])
        except Exception:  # noqa: BLE001 - extra information must not break the status check
            return
        if shares:
            self.save(job, countries=shares)
