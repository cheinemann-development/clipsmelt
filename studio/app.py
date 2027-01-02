"""One local operator, one worker. All remote writes require an explicit action."""

import asyncio
import hashlib
import json
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Literal

import trame_client
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, SecretStr

from . import accounts as remote
from . import (
    ai,
    briefing,
    cutlist,
    disclosure,
    editorial,
    evidence,
    findings,
    fit,
    hearing,
    insight,
    ledger,
    media,
    polish,
    quality,
    rework,
    search,
    seen,
    sources,
    transcripts,
)
from .accounts import Problem
from .flow import Flow, Plan, Stop, parse
from .store import Store, full, upload_key

ORIGIN = "http://127.0.0.1:8765"
STATIC = Path(__file__).parent / "static"
VUE = Path(trame_client.__file__).parent / "module/vue3-www/vue.global.js"
LOCAL = {
    "id": "local",
    "name": "Lokaler Schnitt",
    "brief": "Für eigene Aufnahmen und Tests. Keine Einreichung.",
}
WINDOW = 30 * 60
# Settings that the browser may see. Everything else stays on the server.
PUBLIC = (
    "jobs campaigns totals channel synced can_submit profiles policies paused halted stopped track audience costs"
    " model video_folder analytics cache_cleared learn rehearsals tools discarded"
).split()


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Action(BaseModel):
    action: Literal[
        "sync",
        "youtube",
        "demo",
        "upload",
        "submit",
        "refresh",
        "discard",
        "discard_batch",
        "scan",
        "cleanup",
        "clear_cache",
        "reconnect",
        "models",
        "model",
        "draft",
        "hook",
        "check",
        "metrics",
        "storage",
        "export_batch",
        "captions",
        "variant",
        "cuts",
        "framing",
        "fix_brand",
        "recheck",
        "recheck_all",
        "approve",
        "reconcile",
        "confirm_absent",
        "resume",
        "audience",
        "undo",
        "recut",
        "repair",
        "fix",
        "relisten",
        "inspect",
        "rehearse",
        "refine",
        "cut_state",
        "search_again",
        "take_passages",
    ]
    data: dict = Field(default_factory=dict)
    job: str = ""
    ids: list[str] = Field(default_factory=list)
    hook: str = Field(default="", max_length=48)
    directory: str = Field(default="", max_length=1024)
    model: str = Field(default="", max_length=300)
    visibility: Literal["private", "public"] = "private"
    approved: bool = False
    verified: bool = False
    spoken: bool = False
    submit: bool = False
    synthetic: bool = False
    title: str = Field(default="", max_length=100)
    description: str = Field(default="", max_length=4500)
    channel: str = ""
    fingerprint: str = ""


class Quick(BaseModel):
    action: str = Field(max_length=30)
    id: str = Field(default="", max_length=200)
    data: dict = Field(default_factory=dict)


class Studio(Flow):
    def __init__(self, root):
        self.root = root
        root.mkdir(exist_ok=True, parents=True)
        self.vault = remote.Vault(root)
        self.token = secrets.token_urlsafe(32)
        self.busy = self.error = ""
        self.models = []
        self.proposal = None
        self.meter = None
        self.brief_started = None
        self.scan_result = None
        self.stage_prefix = ""
        self.cancelled = set()
        self.running = None
        self.step_now = None
        self.store = Store(root)
        # One lock for memory and database. Two would allow a deadlock between worker and browser.
        self.lock = self.store.lock
        self.data = self.store.read()
        self.ai = ai.Router(
            root, self.vault, self.store, lambda: self.data, self.checkpoint
        )
        self.store.interrupted()
        self.recover()
        self.save(self.data)

    def save(self, target, **fields):
        with self.lock:
            target.update(fields)
            self.store.write(self.data)

    def state(self):
        with self.lock:
            now = time.time()
            live = [j for j in self.data["jobs"]]
            view = self.ai.view(live)
            statuses = {j["id"]: ledger.status(j, self.active(j), now) for j in live}
            return dict(
                **json.loads(
                    json.dumps({k: self.data[k] for k in PUBLIC if k in self.data})
                ),
                ai_view=view,
                work=self.work(now),
                notice=self.store.notice,
                storage=self.storage(now),
                insight=insight.compare(
                    self.data["jobs"], (self.data.get("channel") or {}).get("id"), now
                ),
                statuses=statuses,
                proofs={
                    j["id"]: rows
                    for j in live
                    if (rows := ledger.proofs(j, self.active(j), now))
                },
                stale={
                    j["id"]: changed
                    for j in live
                    if j.get("release")
                    and j["release"]["status"] != "done"
                    and (changed := self.release_changes(j))
                },
                blockers={
                    j["id"]: self.problems(j, "public")
                    for j in live
                    if j["phase"] == "preview" and not j.get("removed")
                },
                tasks=ledger.tasks(self.data, statuses, now, view["budget"]),
                fits=fit.rank(self.data, self.data.get("can_submit")),
                figures={
                    "all": ledger.metrics(self.data, api=self.api_costs(0)),
                    "90": ledger.metrics(
                        self.data, now - 90 * 86400, self.api_costs(now - 90 * 86400)
                    ),
                    "30": ledger.metrics(
                        self.data, now - 30 * 86400, self.api_costs(now - 30 * 86400)
                    ),
                },
                rule_tables={
                    key: {
                        "rows": evidence.table(p),
                        "unclear": [evidence.FIELDS[f][0] for f in evidence.unclear(p)],
                    }
                    for key, p in {
                        **(self.data.get("profiles") or {}),
                        **({"proposal": self.proposal} if self.proposal else {}),
                    }.items()
                },
                proven=[
                    c["id"] for c in self.data["campaigns"] if self.proven(c["id"])
                ],
                phases=evidence.PHASES,
                proposal=self.proposal,
                meter=self.meter.snapshot() if self.meter else None,
                brief_elapsed=int(time.monotonic() - self.brief_started)
                if self.brief_started is not None
                else None,
                checks={
                    job["id"]: briefing.issues(
                        job,
                        self.active(job),
                        job.get("title", ""),
                        job.get("description", ""),
                    )
                    for job in self.data["jobs"]
                    if job["phase"] == "preview"
                    and not job.get("removed")
                    and job["campaign"]["id"] != "local"
                },
                token=self.token,
                busy=self.busy,
                error=self.error,
                ai=bool(editorial.endpoint()),
                models=self.models,
                scan=self.scan_result,
                default_folder=str(self.root),
                history=self.history(),
                magnitude=editorial.endpoint() == editorial.MAGNITUDE,
                local=LOCAL,
                google=(self.root / "youtube-client.json").exists(),
                now=now,
            )

    def active(self, job):
        return self.data.get("profiles", {}).get(job["campaign"]["id"])

    def import_brief(self, campaign, raw, use_ai=True):
        started = time.monotonic()
        with self.lock:
            self.brief_started = started
        try:
            self.progress("Zeitbereiche auslesen")
            proposal = briefing.proposal(
                campaign,
                raw,
                self.ai.engine("briefing", {"campaign": campaign}) if use_ai else "",
                use_ai=use_ai,
                progress=self.progress,
                active=self.data.get("profiles", {}).get(campaign["id"]),
            )
            with self.lock:
                self.proposal = dict(
                    proposal, elapsed=round(time.monotonic() - started, 1)
                )
        finally:
            with self.lock:
                self.brief_started = None

    def review(self, job, a):
        self.progress("Entwurf mit Kampagnenbriefing vergleichen")
        with self.step(job, "check"):
            review = editorial.local(
                editorial.check,
                job,
                a.title,
                a.description,
                self.ai.engine("check", job),
            )
        self.save(job, copy_review=dict(review, by=self.ai.choice("check").provider))
        self.refresh_findings(job)

    def start(self, func, *args):
        with self.lock:
            if self.busy:
                raise HTTPException(409, "Es läuft bereits ein Auftrag.")
            self.busy = "Vorbereitung"
            self.error = ""
            threading.Thread(target=self.worker, args=(func, args), daemon=True).start()

    def worker(self, func, args):
        try:
            func(*args)
        except Exception as exc:  # noqa: BLE001 - worker boundary, never expose provider responses
            self.error = self.message(exc)
        finally:
            self.busy = ""

    def message(self, exc):
        while isinstance(exc, BaseExceptionGroup):
            exc = exc.exceptions[0]
        if isinstance(exc, media.transcribe.TranscriptionUnavailable):
            return "Whisper nicht verfügbar. Modellabruf und Internetverbindung prüfen oder SRT verwenden."
        if isinstance(exc, media.subprocess.CalledProcessError):
            return "Videoabruf fehlgeschlagen. Berechtigung und ID prüfen oder lokale Datei verwenden."
        if isinstance(exc, (Problem, Stop)):
            return str(exc)
        if isinstance(exc, sqlite3.Error):
            return (
                "Der Datenträger ist voll. Speicher freigeben, dann fortsetzen."
                if full(exc)
                else "Die Studio-Datenbank ist gesperrt oder nicht beschreibbar."
            )
        if isinstance(exc, OSError) and exc.errno is not None:
            return sources.explain(exc)
        # Do not log OAuth codes, HTTP responses, private transcripts or credentials.
        return f"{self.busy} fehlgeschlagen ({type(exc).__name__}). Einstellungen und Verbindung prüfen."

    def progress(self, stage):
        self.busy = self.stage_prefix + stage

    def history(self):
        return editorial.feedback(
            self.data["jobs"], (self.data.get("channel") or {}).get("id")
        )

    def set_storage(self, raw):
        value = raw.strip().strip('"')
        if not value:
            return self.save(self.data, video_folder="")
        path = Path(value)
        if (
            not path.is_absolute()
            or value.startswith(("\\\\", "//"))
            or ".." in path.parts
            or "\x00" in value
        ):
            raise Problem(
                "Bitte einen absoluten lokalen Ordner wie D:\\ClipSmelt wählen."
            )
        try:
            path = path.resolve()
            if any(path.is_relative_to(self.folder(j)) for j in self.data["jobs"]):
                raise Problem(
                    "Bitte einen Ordner außerhalb vorhandener Clip-Arbeitsordner wählen."
                )
            path.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=path) as test:
                test.write(b"ClipSmelt")
        except (OSError, ValueError, RuntimeError):
            raise Problem(
                "Videoordner nicht beschreibbar. Laufwerk und Berechtigungen prüfen."
            ) from None
        self.save(self.data, video_folder=str(path))

    def folder(self, job):
        return Path(job.get("directory") or self.root) / job["id"]

    def allocate(self, job):
        job["directory"] = self.data.get("video_folder") or str(self.root)
        folder = self.folder(job)
        try:
            folder.mkdir()
        except OSError:
            raise Problem(
                "Videoordner nicht erreichbar. Laufwerk unter Verbindungen prüfen."
            ) from None
        return folder

    def video_path(self, job):
        return self.folder(job) / (job.get("export") or job.get("base", "clip.mp4"))

    def absent(self, job):
        # Only trust a missing job directory when its parent is still accessible.
        folder = self.folder(job)
        try:
            folder.lstat()
        except FileNotFoundError:
            folder.parent.stat()
            return True
        return False

    def scan(self):
        missing = []
        offline = 0
        for job in self.data["jobs"]:
            if job.get("removed") or job["phase"] in ("rendering", "uploading"):
                continue
            try:
                if self.absent(job):
                    missing.append(job["id"])
            except OSError:
                offline += 1
        self.scan_result = {"ids": missing, "offline": offline}

    def discard(self, items, missing_only=False):
        for item in items:
            if item.get("removed") or item["phase"] in ("rendering", "uploading"):
                continue
            folder = self.folder(item)
            if not re.fullmatch("[a-f0-9]{32}", item["id"]):
                raise Problem("Unerwartete Clip-ID. Keine Dateien gelöscht.")
            try:
                if not self.absent(item):
                    if missing_only:
                        continue
                    if (
                        folder.is_symlink()
                        or getattr(folder, "is_junction", lambda: False)()
                    ):
                        raise Problem(
                            "Verknüpfter Ordner. Bitte den Speicherort prüfen."
                        )
                    # Only remove studio-generated files, never an extra user export.
                    shutil.rmtree(folder / "work", ignore_errors=True)
                    for file in folder.iterdir():
                        if re.fullmatch(
                            r"(?:clip(?:-[a-f0-9]{32})?\.mp4|variant-[a-f0-9]{32}\.mp4|scene(?:-[a-f0-9]{32})?\.mp4|(?:edit|plan|search)\.(?:json|tmp)|frame-\d{1,7}\.jpg|campaign\.png|captions\.(?:srt|ass|tmp)|(?:voice|vocals)\.wav|mix\.mp4|opening\.ass|opening-[a-f0-9]{32}\.mp4|source\.[a-zA-Z0-9.]+)",
                            file.name,
                        ):
                            file.unlink(missing_ok=True)
                    if not any(folder.iterdir()):
                        folder.rmdir()
            except OSError:
                if missing_only:
                    continue
                raise Problem(
                    "Ordner nicht erreichbar oder Datei gesperrt. Laufwerk prüfen und Player schließen."
                ) from None
            with self.lock:
                self.store.forget(item["id"])
                self.store.revoke(item["id"])
                if item.get("video") or item["phase"] == "uncertain":
                    # Preserve upload evidence and duplicate protection for future uploads.
                    item["removed"] = True
                    for field in (
                        "text",
                        "copy_review",
                        "corrections",
                        "hook",
                        "ai_error",
                        "hook_error",
                        "timeline",
                        "findings",
                        "suggestions",
                        "uncaptioned",
                        "words_low",
                        "skipped",
                        "variant",
                        "surroundings",
                        "repair",
                        "fixes",
                    ):
                        item.pop(field, None)
                    ledger.note(item, "cleanup", "Lokale Dateien entfernt.")
                else:
                    self.data["jobs"].remove(item)
                    if item.get("fingerprint") and not item["demo"]:
                        gone = self.data.setdefault("discarded", [])
                        gone.append(
                            {"at": time.time(), "campaign": item["campaign"]["id"]}
                        )
                        del gone[:-2000]
                    # Time spent on a discarded clip still counts for its campaign.
                    if item.get("effort"):
                        lost = self.data.setdefault("lost_effort", {})
                        cid = item["campaign"]["id"]
                        lost[cid] = lost.get(cid, 0) + item["effort"]
                self.save(self.data)
        if self.scan_result is not None:
            self.scan()

    def export_batch(self, job):
        batch = job.get("batch")
        clips = [
            j
            for j in self.data["jobs"]
            if batch
            and j.get("batch") == batch
            and j.get("fingerprint")
            and not j.get("removed")
        ]
        if not clips:
            raise Problem("Keine fertigen Clips vorhanden.")
        parent = self.data.get("video_folder") or self.root
        target = None
        try:
            target = Path(
                tempfile.mkdtemp(prefix=time.strftime("Clips-%Y%m%d-%H%M-"), dir=parent)
            )
            for n, item in enumerate(clips, 1):
                self.progress(f"Stapel speichern · {n}/{len(clips)}")
                dest = target / f"Clip-{item['position']:02d}.mp4"
                shutil.copyfile(self.video_path(item), dest)
                if digest(dest) != item["fingerprint"]:
                    raise Problem(
                        "Die Videodatei wurde verändert. Bitte neu schneiden."
                    )
        except (OSError, Problem) as exc:
            if target:
                shutil.rmtree(target, ignore_errors=True)
            if isinstance(exc, Problem):
                raise
            raise Problem(
                "Stapel konnte nicht gespeichert werden. Laufwerk und Speicherplatz prüfen."
            ) from None
        with self.lock:
            for clip in clips:
                clip["last_export"] = str(target)
            self.save(self.data)

    def change_hook(self, job, text, *, inner=False, **updates):
        self.progress("Einstieg rendern")
        folder = self.folder(job)
        base = folder / job.get("base", "clip.mp4")
        if digest(base) != job["base_hash"]:
            raise Problem("Grundvideo geändert. Bitte neu schneiden.")
        name = media.opening(
            folder, text, base.name, (job.get("layout") or {}).get("hook", 350)
        )
        updates.setdefault("hook_source", "Manuell" if text else "")
        if not inner:
            # A hook set by a person replaces any earlier automatic decision.
            updates.setdefault("hook_rejected", None)
        if job.get("audit_required"):
            self.progress("Gerenderte MP4 prüfen")
            with self.step(job, "audit", "Einstieg gerendert"):
                updates["audit"] = quality.audit(
                    folder / name, dict(job, hook=text), self.root
                )
        fingerprint = digest(folder / name)
        if updates.get("audit"):
            updates["audit"].update(
                id=uuid.uuid4().hex,
                at=time.time(),
                fingerprint=fingerprint,
                profile=job.get("brief_id"),
                reason="Einstieg gerendert",
            )
        self.save(job, hook=text, export=name, fingerprint=fingerprint, **updates)
        self.refresh_findings(job)
        self.validate_release(job)
        if not inner:
            self.revise(job, "Einstieg geändert" if text else "Einstieg entfernt")

    def generate(self, job, inner=False):
        """Titles, description and hook from the words that are really in the clip."""
        label = "Cloud" if self.ai.external("draft") else "Lokale KI"
        self.progress(label + " · Titel, Beschreibung und Einstieg")
        with self.step(job, "draft"):
            data = editorial.local(
                editorial.generate,
                job,
                self.history() if self.data.get("learn", True) else [],
                self.ai.engine("draft", job),
            )
        data.update(
            revision=uuid.uuid4().hex,
            ai_error="",
            hook_error="",
            hook_source=label,
        )
        hook, spoken = data["draft"]["hook"], job.get("text", "")
        people = (job.get("rules") or {}).get("persons") or []
        data["hook_rejected"] = None
        doubts = polish.hook_check(hook, spoken, people) if hook else []
        if doubts:
            # A claim the clip does not prove is never shown, however strong it sounds.
            spare = polish.fallback(job)
            if polish.hook_check(spare, spoken, people):
                spare = ""
            if spare != hook:
                data["hook_rejected"] = {
                    "text": hook,
                    "source": label,
                    "reasons": [polish.REASONS[d["reason"]] for d in doubts],
                }
                data["hook_source"] = "Lokaler Ersatz · Vorschlag verworfen"
                hook = spare
        titles = data["draft"]["titles"]
        fine = [n for n, t in enumerate(titles) if not polish.hook_check(t, spoken, people)]  # fmt: skip
        if spoken and fine and data["draft"]["best"] - 1 not in fine:
            # The recommendation moves to the first title the clip proves.
            first = fine[0]
            old = data["title"]
            data["draft"].update(best=first + 1, moved=True)
            data["title"] = titles[first]
            if data.get("copy_review"):
                data["copy_review"]["title"] = titles[first]
            ledger.note(job, "edit", f"Titel „{old[:60]}“ ohne Beleg im Clip, belegten Vorschlag übernommen.")  # fmt: skip
        try:
            self.change_hook(job, hook, inner=inner, **data)
        except Problem as exc:
            data["hook_error"] = str(exc)
            self.save(job, **data)

    def report(self, meter):
        with self.lock:
            self.meter = meter

    def heard_as(self, job):
        """What a stored transcript depends on. The number of clips and their length do not count."""
        return [
            job.get("whisper"), job.get("language"), job.get("profile"), job.get("cuts") and [[c["start"], c["end"]] for c in job["cuts"]],
            job.get("allowed"), bool(job.get("use_ai")), self.ai.external("transcribe"), self.ai.whole_recording(),
        ]  # fmt: skip

    def analyse(self, job, folder, source_hash):
        """Recognition and selection. The result survives a restart in plan.json."""
        started = time.monotonic()
        before = job.get("heard_as") or {}
        words = self.store.transcript(job["id"]) if before.get("of") == self.heard_as(job) else None  # fmt: skip
        known = dict({k: before[k] for k in ("model", "mode", "fallback") if k in before}, words=words) if words else None  # fmt: skip
        with self.step(job, "recognition"):
            info, transcript, clips, ranker = media.prepare(
                folder, job, self.progress, report=self.report, source_hash=source_hash, **({"known": known} if known else {})
            )  # fmt: skip
        transcript = transcript or {}
        timed = bool(job.get("cuts"))
        length = info.duration if info else 0
        minutes = sum(c["end"] - c["start"] for c in job.get("cuts") or []) or (
            length if self.ai.whole_recording() else sum(c["end"] - c["start"] for c in clips if isinstance(c, dict) and "end" in c)
        )  # fmt: skip
        words = cutlist.label(transcript.get("words") or [])
        wanted = transcript.get("wanted") or len(clips)
        talk = 0 if timed or not words else sum(w["e"] - w["s"] for w in words) / 60
        self.save(
            job,
            ai_estimate=round(
                self.ai.estimate(
                    wanted, minutes / 60, talk=talk, candidates=wanted if timed else search.target(wanted),
                    fine=job.get("fine_cut") in ("suggest", "auto"),
                )
            ),
        )  # fmt: skip
        if words:
            # Without marked passages only text is searched. The sound of a whole recording
            # leaves this computer only with its own consent.
            whole = timed or self.ai.whole_recording()
            if whole and not known:
                spans = media.spans(job, length) or [(0.0, length)]
                words = self.second_hearing(job, folder, words, spans, not timed)
            clips = [cutlist.attach(c, words) for c in clips]
            self.store.transcript(job["id"], words, job.get("source_ref"), renew=not known)  # fmt: skip
            self.save(job, heard_as=dict({k: transcript[k] for k in ("model", "mode", "fallback") if k in transcript}, of=self.heard_as(job)))  # fmt: skip
            smart = job.get("use_ai") and not job["demo"]
            if smart and timed:
                clips, ranker = self.review_passages(job, words, clips, ranker)
            elif smart:
                clips, ranker = self.choose_passages(job, words, clips, ranker, transcript, info)  # fmt: skip
            elif not job["demo"]:
                report = self.local_report(job, clips, transcript, "timed" if timed else "auto")  # fmt: skip
                if not clips:
                    raise search.NothingFound(
                        f"{report['sentence']} Länge, Ausschlüsse und Untertitel prüfen oder mit anderen Grenzen suchen."
                    )
            if smart and not whole:
                fresh = self.second_hearing(job, folder, words, [(c["start"], c["end"]) for c in clips])  # fmt: skip
                if fresh is not words:
                    clips = [cutlist.attach(c, fresh) for c in clips]
                    # Paid once. A later recut and a further search use the same words.
                    self.store.transcript(job["id"], fresh, job.get("source_ref"), renew=True)  # fmt: skip
        if not clips:
            raise Problem("Keine Sprache in dieser Aufnahme erkannt. Tonspur oder Untertitel prüfen.")  # fmt: skip
        ids = [job["id"], *(uuid.uuid4().hex for _ in clips[1:])]
        plan = {
            "transcript": {
                k: transcript[k]
                for k in ("model", "mode", "fallback")
                if k in transcript
            },
            "clips": clips,
            "ranker": ranker,
            "ids": ids,
        }
        self.store_plan(folder, plan)
        self.save(
            job,
            skipped=transcript.get("skipped", []),
            words_total=len(words),
            wanted=wanted if words else job.get("count", 1),
            analysis_seconds=round(time.monotonic() - started, 1),
        )
        ledger.note(
            job,
            "analysis",
            f"Auswertung abgeschlossen · {len(clips)} Ausschnitte · {transcript.get('mode', 'Untertiteldatei')}",
        )
        return plan

    def store_plan(self, folder, plan):
        temp = folder / "plan.tmp"
        temp.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        temp.replace(folder / "plan.json")

    def prepare_notice(self, job, folder):
        """Record the spoken notice before the selection, because its length counts as well."""
        if "voice_source" in job:
            return
        if job.get("auto_voice"):
            self.progress("Lokalen Werbehinweis vorbereiten")
        job.pop("voice_error", None)
        job.update(disclosure.prepare(folder, job))
        voice = folder / "voice.wav"
        if job["campaign"]["id"] == "local" or not voice.exists():
            return
        with suppress(OSError, ValueError, media.subprocess.SubprocessError):
            sound = hearing.audible(voice)
            if sound:
                # The still opening: the notice, a short distance and one picture.
                job["notice_room"] = round(sound[1] + 0.16, 2)

    def saved_plan(self, job, folder):
        try:
            plan = json.loads((folder / "plan.json").read_text("utf-8"))
            return plan if plan["ids"][0] == job["id"] else None
        except (OSError, ValueError, KeyError, IndexError):
            return None

    def render(self, job, source_hash=None):
        """Produce all clips of one order. Finished clips are skipped when it continues."""
        source_folder = self.folder(job)
        self.running = job["id"]
        self.cancelled.discard(job["id"])
        with self.lock:
            if not any(j is job for j in self.data["jobs"]):
                self.data["jobs"].insert(0, job)
            self.save(job, source_hash=source_hash)
            if job["phase"] not in ("preview", "uploaded", "submitted"):
                self.save(job, phase="rendering", error="")
        keep_source = False
        batch = [job]
        self.save(job, wants=None)
        try:
            if job.get("logo"):
                shutil.copyfile(self.logo(job), source_folder / "campaign.png")
            self.prepare_notice(job, source_folder)
            plan = self.saved_plan(job, source_folder)
            if plan:
                self.progress("Auftrag fortsetzen")
                ledger.note(job, "resume", "Nach Unterbrechung fortgesetzt.")
                if not (source_folder / "source.mp4").is_file():
                    if job["demo"]:
                        media.fixture(source_folder)
                    elif job.get("source_id"):
                        media.fetch(job["source_id"], source_folder)
                    else:
                        raise sources.Missing(self.ask_source(job))
            else:
                plan = self.analyse(job, source_folder, source_hash)
            transcript, clips, ranker = (
                plan["transcript"],
                plan["clips"],
                plan["ranker"],
            )
            job.pop("cuts", None)
            shared = (
                "campaign demo low high language tags exclude rules brief_id logo source_confirmed"
                " is_20vc profile whisper rights use_ai auto_voice auto_hook speaker_zoom cache count"
                " source_id voice_source voice_error auto source_name created source_ref source_sha ai_cap local_only"
                " auto_fix auto_cut fine_cut notice_room allowed"
            ).split()
            batch = []
            with self.lock:
                for item in self.data["jobs"]:
                    # Left over from an earlier choice of passages of the same order.
                    if item.get("batch") == job["id"] and item["id"] not in plan["ids"] and item["phase"] in ("waiting", "rendering"):  # fmt: skip
                        item.update(phase="failed", resumable=False, error="Diese Stelle wurde durch eine neue Auswahl ersetzt.")  # fmt: skip
                for index, uid in enumerate(plan["ids"], 1):
                    item = next((j for j in self.data["jobs"] if j["id"] == uid), None)
                    if item is None:
                        if job.get("total"):
                            # Deleted by the user after the first run.
                            batch.append(None)
                            continue
                        item = {k: job[k] for k in shared if k in job}
                        item.update(id=uid, key=str(uuid.uuid4()), phase="rendering")
                        at = next(
                            i for i, j in enumerate(self.data["jobs"]) if j is job
                        )
                        self.data["jobs"].insert(at + index - 1, item)
                    if item["phase"] in ("waiting", "failed"):
                        item.update(phase="rendering", error="")
                    batch.append(item)
                for index, item in enumerate(batch, 1):
                    if item is not None:
                        item.update(batch=job["id"], position=index, total=len(batch))
                self.save(job)
            batch_meter = transcripts.Meter("Stapel", len(batch))
            self.report(batch_meter if len(batch) > 1 else None)
            failures = []
            offline = ""
            for index, (item, clip) in enumerate(zip(batch, clips, strict=True), 1):
                if item is None or item["phase"] != "rendering":
                    batch_meter.advance(index)
                    continue
                self.checkpoint(job)
                batch_meter.advance(index - 1)
                self.stage_prefix = (
                    f"Clip {index}/{len(batch)} · " if len(batch) > 1 else ""
                )
                started = time.monotonic()
                try:
                    with self.step(item, "produce", f"Clip {index}/{len(batch)}"):
                        offline = self.produce(
                            job, item, clip, transcript, ranker, source_folder, offline
                        )
                except Stop:
                    raise
                except Exception as exc:  # noqa: BLE001 - preserve other previews when one render fails
                    self.save(
                        item, phase="failed", error=self.message(exc), resumable=True
                    )
                    failures.append(item)
                    continue
                self.save(
                    item,
                    phase="preview",
                    resumable=False,
                    seconds=round(time.monotonic() - started, 1),
                    bytes=sum(
                        f.stat().st_size
                        for f in self.folder(item).iterdir()
                        if f.is_file() and not f.name.startswith("source.")
                    ),
                )
                batch_meter.advance(index)
            if failures:
                keep_source = True
                raise Problem(
                    failures[0]["error"]
                    if len(batch) == 1
                    else f"{len(failures)} von {len(batch)} Clips fehlgeschlagen. Details in der Vorschau."
                )
        except Stop as exc:
            # Finished clips stay finished. The rest continues where it stopped.
            keep_source = True
            for entry in batch:
                if entry is not None and entry["phase"] == "rendering":
                    self.save(
                        entry,
                        phase="waiting" if exc.pause else "failed",
                        error="" if exc.pause else str(exc),
                        resumable=True,
                    )
            if exc.pause:
                return
            raise Problem(str(exc)) from None
        except search.NothingFound as exc:
            # The report is stored. The recording stays for a choice by hand or other limits.
            own = job.get("only_for_search", not job.get("keep_until"))
            until = max(job.get("keep_until") or 0, time.time() + 86400)
            self.save(
                job, phase="failed", error=str(exc), resumable=False, keep_until=until,
                only_for_search=own,
            )  # fmt: skip
            raise
        except Exception as exc:
            # Missing models or a broken connection can be solved, wrong settings cannot.
            keep_source = (
                keep_source
                or not isinstance(exc, Problem)
                or isinstance(exc, sources.Missing)
            )
            for entry in self.data["jobs"]:
                if (entry is job or entry.get("batch") == job["id"]) and entry[
                    "phase"
                ] == "rendering":
                    self.save(
                        entry,
                        phase="failed",
                        error=self.message(exc),
                        resumable=keep_source,
                    )
            raise
        finally:
            self.report(None)
            self.stage_prefix = ""
            self.running = None
            self.cancelled.discard(job["id"])
            (source_folder / "campaign.png").unlink(missing_ok=True)
            if job.get("only_for_search") and job["phase"] == "preview":
                # The copy was only kept because the first search found nothing.
                self.save(job, keep_until=None, only_for_search=None)
            if not keep_source:
                for name in ("vocals.wav", "plan.json"):
                    (source_folder / name).unlink(missing_ok=True)
                self.retain(job, source_folder)

    def produce(self, job, item, clip, transcript, ranker, source_folder, offline):
        """One clip from selection to checked MP4. Returns a lasting AI outage, if any."""
        self.progress("Hochformat und Untertitel rendern")
        if item is job:
            folder = source_folder
        elif self.folder(item).is_dir():
            folder = self.folder(item)
        else:
            folder = self.allocate(item)
        facts = clip if isinstance(clip, dict) else {}
        if facts.get("context"):
            self.save(item, surroundings=facts["context"])
        if item.get("rendered") and self.intact(item):
            # Only the texts were missing when the run stopped.
            return self.complete(item, None, offline)
        if facts.get("words"):
            manual = (source_folder / "captions.srt").exists()
            correct = (
                item.get("use_ai") and not item["demo"] and not manual and not offline
            )
            if correct:
                self.progress("Lokale KI · Schreibweisen mit dem Briefing abgleichen")
            clip, edits, warning = polish.prepare(
                clip, item, self.ai.engine("spelling", item), correct, manual=manual
            )
            if warning and ("nicht erreichbar" in warning or "ohne Antwort" in warning):
                offline = warning
            item.update(corrections=edits, correction_warning=warning or offline)
            self.progress(
                "Sprecherzoom und Untertitel rendern"
                if item.get("speaker_zoom")
                else "Hochformat und Untertitel rendern"
            )
        fine = []
        if item.get("fine_cut") in ("suggest", "auto"):
            fine = [lambda edit: self.fine_cut(item, edit, folder, facts.get("context"))]  # fmt: skip
        meta = media.render_clip(
            source_folder, folder, item, None, transcript, clip, ranker, *fine
        )
        edit = None
        with suppress(Problem):
            edit = rework.load(folder)
        original = digest(folder / "clip.mp4")
        self.save(
            item,
            **meta,
            **(self.derive(edit, meta["lead"]) if edit else {}),
            base_hash=original,
            fingerprint=original,
            hook="",
            revisions=0,
            rendered=True,
            range=[facts["start"], facts["end"]] if facts.get("end") else None,
            window=facts.get("window"),
            doubt=facts.get("doubt", ""),
            unrated=facts.get("unrated", ""),
            topic=facts.get("topic", ""),
            points=facts.get("points"),
            parts=facts.get("parts") or [],
            advice=facts.get("advice"),
        )
        return self.complete(item, edit, offline)

    def complete(self, item, edit, offline):
        """Texts, opening, checks and the first revision of a rendered clip."""
        if item.get("use_ai") and not item["demo"]:
            if not offline:
                try:
                    self.generate(item, inner=True)
                except Problem as exc:
                    self.save(item, ai_error=str(exc))
                    if "nicht erreichbar" in str(exc) or "ohne Antwort" in str(exc):
                        offline = str(exc)
            else:
                self.save(item, ai_error=offline)
        if (
            item.get("auto_hook")
            and item.get("rules", {}).get("hook")
            and not item.get("hook")
        ):
            try:
                self.change_hook(
                    item,
                    polish.fallback(item),
                    inner=True,
                    hook_source="Lokaler Ersatz · vor Freigabe prüfen",
                    copy_review=None,
                )
            except Problem as exc:
                self.save(item, hook_error=str(exc))
        if item.get("audit_required") and not item.get("audit"):
            self.progress("Gerenderte MP4 prüfen")
            self.save(item, audit=self.audit(item, "Erste Fassung"))
        if self.ai.external("frames") and item.get("use_ai") and not item["demo"]:
            # A failed check is stored as an open point and never stops the other clips.
            with suppress(Problem):
                self.inspect_frames(item)
        self.refresh_findings(item, edit)
        self.revise(item, "Erste Fassung")
        if item.get("auto_fix") and not item["demo"]:
            self.repair(item)
        self.save(item, rendered=False)
        return offline

    async def sync(self):
        self.progress("Content Rewards · Anmeldung und Kampagnen")
        async with remote.creator(self.vault) as session:
            items = await remote.campaigns(session)
            names = await remote.available(session)
            own = [c for c in self.data["campaigns"] if c.get("manual")]
            self.save(
                self.data,
                campaigns=items + own,
                tools=sorted(names),
                synced=time.time(),
                can_submit="create_my_submission" in names,
                totals=None,
            )
            if "list_my_payouts" in names:
                self.progress("Auszahlungen abrufen")
                booked = {}
                self.save(self.data, totals=await remote.payouts(session, booked))
                for job in self.data["jobs"]:
                    hit = booked.get(job.get("receipt"))
                    known = job.get("payment") or {}
                    if not hit or known.get("source") == "Von Hand":
                        continue
                    credited = hit["paid"] > 0
                    value = {
                        "state": "credited" if credited else "open",
                        "amount": hit["paid"] if credited else hit["pending"],
                        "pending": hit["pending"],
                        "currency": hit["currency"],
                    }
                    if not value["amount"]:
                        continue
                    if {k: known.get(k) for k in value} != value:
                        ledger.note(
                            job,
                            "payment",
                            f"{hit['paid'] / 100:.2f} gutgeschrieben, {hit['pending'] / 100:.2f} offen ({hit['currency'].upper()}) laut Content Rewards",
                        )
                    self.save(
                        job,
                        payment=dict(value, source="Content Rewards", at=time.time()),
                    )

    async def current(self, job):
        if job["campaign"].get("manual"):
            if stale := self.unchecked(job):
                raise Problem(stale)
            return
        async with remote.creator(self.vault) as session:
            # Compare what the campaign pays and asks for. Details of newer versions are extra.
            known = {
                k: v
                for k, v in job["campaign"].items()
                if k
                in (
                    "id",
                    "name",
                    "brief",
                    "rate",
                    "kind",
                    "minimum",
                    "cap",
                    "least",
                    "country_rates",
                )
            }
            if not any(
                all(c.get(k) == v for k, v in known.items())
                for c in await remote.campaigns(session)
            ):
                raise Problem(
                    "Kampagne geändert oder inaktiv. Neu synchronisieren und prüfen."
                )
            if "create_my_submission" not in await remote.available(session):
                raise Problem("Content Rewards benötigt Lese- und Schreibzugriff.")

    async def receipt(self, job):
        async with remote.creator(self.vault) as session:
            if not job.get("receipt") and time.time() - job["sent"] >= WINDOW:
                raise Problem("30-Minuten-Fenster abgelaufen. Creator-Konto prüfen.")
            before = job.get("review")
            action = None if job.get("receipt") else self.submitting(job)
            try:
                result = await remote.submission(session, job)
            except remote.Refused as exc:
                if action:
                    self.store.settle_action(action, "refused")
                # A refusal is final for its key. After an unclear error the key must stay.
                if not job.get("receipt") and exc.code in (
                    "permission_denied",
                    "invalid_request",
                ):
                    self.save(job, key=str(uuid.uuid4()))
                raise
            except Exception:
                if action:
                    self.store.settle_action(action, "unclear")
                raise
            with self.store.transaction():
                if action:
                    self.store.settle_action(action, "confirmed", result)
                self.save(job, **result, phase="submitted")
            if job["review"] != before:
                text = f"Content Rewards: {job['review']}"
                if job.get("review_reason"):
                    text += " · " + job["review_reason"]
                self.log(job, "submission", text, receipt=job["receipt"])

    def inspect(self, service, job):
        self.progress("YouTube-Status prüfen")
        stats = remote.details(service, job["video"])
        if stats.pop("channel") != job["owner"]:
            raise Problem("Das Video gehört zu einem anderen Kanal.")
        before = (job.get("visibility"), job.get("processing"))
        self.save(job, **editorial.metrics(job, stats, time.time()))
        if (job["visibility"], job["processing"]) != before:
            self.log(
                job,
                "status",
                f"YouTube meldet {job['visibility']} · {job['processing']}",
            )
        self.clip_countries(job)

    def refresh_metrics(self):
        owner = (self.data.get("channel") or {}).get("id")
        videos = {
            j["video"]: j
            for j in self.data["jobs"]
            if owner
            and j.get("owner") == owner
            and j.get("video")
            and j.get("requested") == "public"
        }
        if not videos:
            raise Problem(
                "Für diesen Kanal gibt es noch keine öffentlichen Studio-Uploads."
            )
        self.progress("YouTube-Aufrufe aktualisieren")
        service = remote.youtube(self.vault)
        if remote.channel(service)["id"] != owner:
            raise Problem("Kanal hat gewechselt. YouTube erneut verbinden.")
        seen = 0
        for vid, stats in remote.video_stats(service, list(videos)):
            if vid in videos and stats.pop("channel") == owner:
                job = videos[vid]
                self.save(job, **editorial.metrics(job, stats, time.time()))
                seen += 1
        if seen < len(videos):
            raise Problem(
                "YouTube hat nicht für alle Videos Daten geliefert. Verfügbare Werte wurden aktualisiert."
            )

    def submit(self, service, job, wait=False):
        if (
            job.get("receipt")
            or briefing.manual(job, self.active(job))
            or job["campaign"]["id"] == "local"
            or job.get("requested") != "public"
        ):
            raise Problem("Für diese Vorschau ist keine Einreichung möglich.")
        for attempt in range(13 if wait else 1):
            self.inspect(service, job)
            if (
                job["processing"] == "processed"
                and job["visibility"] == "public"
                and job["paid"]
            ):
                self.unpaused(job)
                self.progress("Einreichung bestätigen")
                return asyncio.run(self.receipt(job))
            if (
                job["visibility"] != "public"
                or job["processing"] != "uploaded"
                or not wait
                or attempt == 12
            ):
                break
            self.progress("YouTube verarbeitet das Video")
            time.sleep(5)
        raise Problem(
            "YouTube bestätigt den öffentlichen, verarbeiteten Werbeclip noch nicht. Status erneut prüfen."
        )

    def unpaused(self, job=None):
        if self.data.get("paused"):
            raise Problem("Veröffentlichungen und Einreichungen sind pausiert.")
        if job and (self.data.get("stopped") or {}).get(job["campaign"]["id"]):
            raise Problem("Diese Kampagne ist angehalten. Unter Kampagnen fortsetzen.")

    def publish(self, job, a, approval=None):
        self.unpaused(job)
        sponsored = job["campaign"]["id"] != "local"
        if not sponsored and "base_hash" not in job:
            raise Problem("Alte Vorschau mit Werbeeinblendung. Bitte neu schneiden.")
        prefix = job.get("prefix", job.get("description", "")).strip()
        if (
            job["phase"] != "preview"
            or job["demo"]
            or not job.get("rights")
            or not a.approved
            or not a.title.strip()
            or re.search("[<>]", a.title + a.description)
            or (
                sponsored
                and (
                    not prefix
                    or not (
                        a.description == prefix
                        or a.description.startswith(prefix + "\n")
                    )
                )
            )
            or not a.channel
            or a.channel != (self.data.get("channel") or {}).get("id")
        ):
            raise Problem("Freigabe, Titel, Pflichttext und YouTube-Kanal prüfen.")
        path = self.video_path(job)
        if digest(path) != job["fingerprint"] or a.fingerprint != job["fingerprint"]:
            raise Problem("Videodatei geändert. Bitte neu rendern.")
        if any(
            other.get("fingerprint") == a.fingerprint
            and other["phase"] in ("uploaded", "submitted", "uploading", "uncertain")
            and other.get("requested") == a.visibility
            for other in self.data["jobs"]
        ):
            raise Problem("Identischer Clip bereits hochgeladen oder Status unklar.")
        active = self.active(job)
        if a.submit and briefing.manual(job, active):
            raise Problem("Dieses Briefing erfordert eine manuelle Einreichung.")
        if self.proposal and self.proposal["campaign"] == job["campaign"]["id"]:
            raise Problem("Offenen Briefing-Import zuerst bestätigen oder verwerfen.")
        if job.get("audit_required"):
            self.progress("Upload-Datei prüfen")
            audit = self.audit(job, "Vor dem Versand")
            self.save(job, audit=audit)
            if audit["errors"]:
                raise Problem(" ".join(audit["errors"]))
        elif active:
            raise Problem("Vorschau ohne MP4-Prüfung. Bitte neu schneiden.")
        errors = briefing.issues(
            job,
            active,
            a.title,
            a.description,
            media.ff.probe(path) if active else None,
        )
        if errors:
            raise Problem(" ".join(errors))
        if active:
            review = job.get("copy_review") or {}
            if not (
                review.get("text")
                and review.get("title") == a.title
                and review.get("description") == a.description
                and review.get("hook") == job.get("hook", "")
            ):
                self.review(job, a)
                raise Problem(
                    "Textprüfung aktualisiert. Hinweise lesen und erneut freigeben."
                )
            if not a.verified or not a.spoken:
                raise Problem(
                    "Quelle, Aussage, Untertitel, Logo und hörbare Werbung prüfen und bestätigen."
                )
        if sponsored and "findings" in job:
            # The title may have changed since the last check.
            text = dict(job, title=a.title, description=a.description)
            edit = None
            with suppress(Problem):
                edit = rework.load(self.folder(job))
            text["findings"] = findings.collect(text, edit, self.similar_uploads(job))
            pending = self.problems(text, a.visibility)
            if pending:
                raise Problem(" ".join(pending))
        if a.visibility == "public" and active:
            pending = self.public_problems(job, active)
            if pending:
                raise Problem(" ".join(pending))
        if a.visibility == "public":
            if job["campaign"]["id"] == "local":
                raise Problem("Öffentliche Uploads benötigen eine aktive Kampagne.")
            self.progress("Kampagne erneut prüfen")
            asyncio.run(self.current(job))
        elif a.submit:
            raise Problem("Private Uploads können nicht eingereicht werden.")
        self.progress("Kanal prüfen")
        service = remote.youtube(self.vault)
        if remote.channel(service)["id"] != a.channel:
            raise Problem("Kanal hat gewechselt. YouTube erneut verbinden.")
        # The pause also applies to an order that is already running.
        self.unpaused(job)
        # The intention is durable before the first byte leaves. A unique key refuses a second attempt.
        with self.lock, self.store.transaction():
            request = {
                "title": a.title,
                "description": a.description,
                "visibility": a.visibility,
                "paid": sponsored,
                "synthetic": a.synthetic,
                "submit": a.submit,
                "profile": job.get("brief_id"),
            }
            if approval is None:
                approval = self.store.approve(
                    job["id"], job["fingerprint"], dict(request, channel=a.channel)
                )
            action = self.store.intend(
                "upload",
                job,
                upload_key(a.channel, a.visibility, job["fingerprint"]),
                a.channel,
                request,
                approval,
            )
            self.save(
                job,
                phase="uploading",
                approved_at=job.get("approved_at") or time.time(),
                approval=approval,
                reconciled=None,
                owner=a.channel,
                sent=time.time(),
                requested=a.visibility,
                title=a.title,
                description=a.description,
                synthetic=a.synthetic,
            )
        self.progress("YouTube-Upload")
        try:
            video = remote.upload(
                service,
                path,
                a.title,
                a.description,
                a.visibility,
                a.synthetic,
                sponsored=sponsored,
            )
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
                raise Problem("YouTube hat keine Video-ID bestätigt.")
        except Exception:
            self.store.settle_action(action, "unclear")
            self.save(
                job,
                phase="uncertain",
                error="Uploadstatus unklar. Vor einem weiteren Upload YouTube Studio prüfen.",
            )
            self.log(job, "uncertain", "Upload ohne Bestätigung beendet.")
            # Look for the video first. Without a clear answer the clip stays locked.
            try:
                found = self.reconcile(job)
            except Exception:  # noqa: BLE001 - the original failure is the relevant one
                found = False
            if not found:
                raise
            if a.submit:
                self.submit(service, job, wait=True)
            return
        with self.store.transaction():
            self.store.settle_action(action, "confirmed", {"video": video})
            self.store.revoke(job["id"], "used")
            self.save(
                job,
                video=video,
                sent=time.time(),
                phase="uploaded",
                url="https://www.youtube.com/shorts/" + video,
            )
        self.log(job, "upload", f"Upload bestätigt · {a.visibility}", video=video)
        if job.get("release"):
            # An immediate upload also settles an appointment for the same clip.
            self.save(job, release=dict(job["release"], status="done"))
        if a.submit:
            self.submit(service, job, wait=True)
        else:
            self.inspect(service, job)

    def recheck_all(self, campaign):
        """Every open clip of a changed campaign. One failure does not stop the others."""
        active = self.data.get("profiles", {}).get(campaign)
        if not active:
            raise Problem("Kein bestätigtes Kampagnenprofil vorhanden.")
        items = [
            j
            for j in self.data["jobs"]
            if j["campaign"]["id"] == campaign
            and j["phase"] == "preview"
            and not j.get("removed")
            and j.get("rules")
            and j.get("brief_id") != active["version"]
        ]
        failed = []
        for n, job in enumerate(items, 1):
            self.stage_prefix = f"Clip {n}/{len(items)} · "
            try:
                self.recheck(job)
            except Problem as exc:
                failed.append(str(exc))
                self.log(job, "recheck", str(exc))
        self.stage_prefix = ""
        if failed:
            raise Problem(
                f"{len(failed)} von {len(items)} Clips brauchen Handarbeit. {failed[0]}"
            )

    def action(self, a):
        if a.action == "scan":
            return self.scan()
        if a.action in {"cleanup", "discard", "discard_batch"} and not a.approved:
            raise Problem("Löschen zuerst bestätigen.")
        if a.action == "clear_cache":
            if not a.approved:
                raise Problem("Leeren des Transkript-Caches bestätigen.")
            transcripts.clear(self.data.get("video_folder") or self.root)
            with self.store.transaction() as db:
                db.execute("delete from answers")
            return self.save(self.data, cache_cleared=time.time())
        if a.action == "cleanup":
            ids = set(a.ids).intersection((self.scan_result or {}).get("ids", []))
            return self.discard(
                [j for j in self.data["jobs"] if j["id"] in ids], missing_only=True
            )
        if a.action == "storage":
            return self.set_storage(a.directory)
        if a.action == "models":
            self.progress("Lokale Modelle suchen")
            self.models = editorial.local(editorial.discover)
            return
        if a.action == "model":
            if a.model and a.model not in self.models:
                raise Problem("Bitte zuerst die lokalen Modelle laden.")
            return self.save(self.data, model=a.model)
        if a.action == "metrics":
            return self.refresh_metrics()
        if a.action == "reconnect":
            for name in ("registration", "creator"):
                (self.root / (name + ".dpapi")).unlink(missing_ok=True)
            self.save(
                self.data, campaigns=[], synced=None, can_submit=False, totals=None
            )
            return asyncio.run(self.sync())
        if a.action == "sync":
            return asyncio.run(self.sync())
        if a.action == "youtube":
            selected = remote.connect_youtube(
                self.vault, self.progress, bool(a.data.get("analytics"))
            )
            return self.save(
                self.data, channel=selected, analytics=bool(a.data.get("analytics"))
            )
        if a.action == "audience":
            return self.channel_countries()
        if a.action == "approve":
            if not a.approved:
                raise Problem("Die Liste der Clips ausdrücklich freigeben.")
            return self.approve(parse(Plan, a.data))
        if a.action == "recheck_all":
            return self.recheck_all(str(a.data.get("campaign", "")))
        if a.action == "rehearse":
            return self.rehearse(str(a.data.get("campaign", "")))
        if a.action == "demo":
            job = new_job(LOCAL, True)
            self.allocate(job)
            return self.render(job)
        job = next((x for x in self.data["jobs"] if x["id"] == a.job), None)
        if not job:
            raise Problem("Clip nicht gefunden.")
        if a.action == "export_batch":
            return self.export_batch(job)
        if a.action == "resume":
            return self.resume(job)
        if a.action == "search_again":
            return self.search_again(job, a.data)
        if a.action == "take_passages":
            return self.take_passages(job, a.data)
        if a.action == "reconcile":
            return self.reconcile(job)
        if a.action == "confirm_absent":
            if not a.approved:
                raise Problem("Kontrolle in YouTube Studio bestätigen.")
            return self.confirm_absent(job)
        edits = {
            "captions": self.edit_captions,
            "variant": self.make_variant,
            "cuts": self.apply_cuts,
            "framing": self.set_framing,
            "fix_brand": self.fix_brand,
            "fix": self.undo_fix,
            "undo": self.undo,
            "recut": self.recut,
            "repair": self.start_repair,
            "relisten": self.relisten,
            "refine": self.refine_clip,
            "cut_state": self.decide_cut,
            "inspect": self.inspect_frames,
        }
        if a.action in edits or a.action == "recheck":
            if job["phase"] != "preview" or job["demo"] or job.get("removed"):
                raise Problem("Dieser Clip lässt sich nicht mehr bearbeiten.")
            if a.action == "recheck":
                return self.recheck(job)
            if a.fingerprint != job["fingerprint"]:
                raise Problem("Vorschau geändert. Erneut prüfen.")
            return edits[a.action](job, a.data)
        if a.action == "discard":
            return self.discard([job])
        if a.action == "discard_batch" and job.get("batch"):
            return self.discard(
                [j for j in self.data["jobs"] if j.get("batch") == job["batch"]]
            )
        if a.action in {"draft", "hook", "check"}:
            if job["phase"] != "preview" or job["demo"] or "base_hash" not in job:
                raise Problem("Bitte eine neue Vorschau erstellen.")
            if a.fingerprint != job["fingerprint"]:
                raise Problem("Vorschau geändert. Erneut prüfen.")
            if a.action == "draft":
                if job.get("draft"):
                    # An explicit wish for new proposals must not return the stored answer.
                    self.save(job, draft_round=job.get("draft_round", 0) + 1)
                return self.generate(job)
            if a.action == "hook":
                return self.change_hook(job, a.hook.strip(), hook_error="")
            if job["campaign"]["id"] == "local" or not (
                job["campaign"].get("brief") or job.get("rules")
            ):
                raise Problem(
                    "Kein Briefing verfügbar. Vorgaben im Creator-Konto prüfen."
                )
            return self.review(job, a)
        if a.action == "upload":
            return self.publish(job, a)
        if not job.get("video"):
            raise Problem("Kein bestätigter Upload.")
        if a.action == "submit" and a.approved:
            if briefing.manual(job, self.active(job)):
                raise Problem("Manuelle Einreichung laut Briefing.")
            if time.time() - job["sent"] >= WINDOW:
                raise Problem("30-Minuten-Fenster abgelaufen. Creator-Konto prüfen.")
            return self.submit(remote.youtube(self.vault), job)
        if a.action == "refresh":
            self.inspect(remote.youtube(self.vault), job)
            if job.get("receipt"):
                asyncio.run(self.receipt(job))
            return
        raise Problem("Aktion nicht verfügbar.")


class Secret(BaseModel):
    provider: Literal["openai", "anthropic"]
    action: Literal["set", "test", "delete"]
    key: SecretStr = SecretStr("")


def new_job(campaign, demo=False):
    return {
        "id": uuid.uuid4().hex,
        "key": str(uuid.uuid4()),
        "campaign": campaign,
        "demo": demo,
        "low": 4,
        "high": 6,
        "language": "de",
        "tags": "",
        "exclude": "",
        "created": time.time(),
        "phase": "waiting",
    }


def build(root):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    studio = Studio(root)
    app.state.studio = studio

    @app.middleware("http")
    async def guard(req: Request, call_next):
        if (
            req.headers.get("host") != "127.0.0.1:8765"
            or req.headers.get("sec-fetch-site") in ("cross-site", "same-site")
            or (
                req.method != "GET"
                and (
                    req.headers.get("origin") != ORIGIN
                    or req.headers.get("x-studio") != studio.token
                )
            )
        ):
            return JSONResponse({"detail": "Zugriff verweigert"}, 403)
        resp = await call_next(req)
        resp.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "same-origin",
                "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-eval'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'",
            }
        )
        return resp

    @app.exception_handler(RequestValidationError)
    async def invalid(_req, _exc):
        # The standard answer repeats the input, which could contain a key.
        return JSONResponse({"detail": "Bitte alle Eingaben prüfen."}, 422)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/vue.js")
    def vue():
        return FileResponse(VUE, media_type="application/javascript")

    @app.get("/state")
    def state():
        return studio.state()

    @app.post("/quick")
    def quick(q: Quick):
        try:
            studio.quick(q.action, q.id, q.data)
        except Problem as exc:
            raise HTTPException(400, str(exc)) from None
        return {"saved": True}

    @app.post("/secret")
    def secret(s: Secret):
        try:
            known = studio.ai.secret(s.provider, s.action, s.key.get_secret_value())
        except Problem as exc:
            raise HTTPException(400, str(exc)) from None
        except Exception:  # noqa: BLE001 - never repeat anything about the key
            raise HTTPException(
                400, "Geschützter Speicher nicht verfügbar. Nichts geändert."
            ) from None
        keys = dict(studio.data.get("keys") or {})
        if s.action == "test":
            keys[s.provider] = dict(keys.get(s.provider) or {}, **known)
        else:
            keys[s.provider] = known
        studio.save(studio.data, keys=keys)
        return {"saved": True}

    @app.post("/source")
    def source_again(job: str = Form(max_length=32), source: UploadFile = ...):
        item = next((j for j in studio.data["jobs"] if j["id"] == job), None)
        if not item:
            raise HTTPException(404, "Clip nicht gefunden.")
        if studio.running:
            raise HTTPException(409, "Auftrag läuft noch.")
        try:
            studio.relink(item, source.file)
        except Problem as exc:
            raise HTTPException(400, str(exc)) from None
        studio.error = ""
        return {"saved": True}

    @app.get("/history/{uid}")
    def versions(uid: str):
        job = next(
            (j for j in studio.data["jobs"] if j["id"] == uid and not j.get("removed")),
            None,
        )
        if not job:
            raise HTTPException(404)
        return {
            "versions": studio.versions(job),
            "steps": studio.store.steps(uid)[-40:],
            "costs": studio.ai.budget.steps(uid),
        }

    @app.get("/frame/{uid}/{ms}")
    def frame(uid: str, ms: int):
        job = next(
            (
                j
                for j in studio.data["jobs"]
                if j["id"] == uid and j.get("fingerprint") and not j.get("removed")
            ),
            None,
        )
        if not job or not 0 <= ms <= 200000:
            raise HTTPException(404)
        try:
            return Response(
                seen.still(studio.video_path(job), ms / 1000), media_type="image/jpeg"
            )
        except (Problem, OSError):
            raise HTTPException(404) from None

    @app.get("/edit/{uid}")
    def edit(uid: str):
        job = next((j for j in studio.data["jobs"] if j["id"] == uid), None)
        if not job or job.get("removed"):
            raise HTTPException(404)
        try:
            data = rework.load(studio.folder(job))
        except Problem as exc:
            raise HTTPException(404, str(exc)) from None
        return {k: data[k] for k in ("duration", "words", "original", "shots")}

    @app.get("/search/{uid}")
    def search_report(uid: str):
        job = next((j for j in studio.data["jobs"] if j["id"] == uid), None)
        report = studio.report_of(job) if job and not job.get("removed") else None
        if not report:
            raise HTTPException(404, "Zu diesem Auftrag gibt es keinen Suchbericht.")
        return report

    @app.get("/video/{uid}")
    def video(
        uid: str,
        version: Literal["", "variant", "scene", "source"] = "",
        revision: str = "",
    ):
        if version == "source":
            # The recording itself, to look at a passage no clip was made from.
            head = next((j for j in studio.data["jobs"] if j["id"] == uid and not j.get("removed")), None)  # fmt: skip
            path = studio.folder(head) / "source.mp4" if head else None
            if not path or not path.is_file():
                raise HTTPException(404, "Die Aufnahme liegt nicht mehr vor.")
            return FileResponse(path, media_type="video/mp4")
        job = next(
            (
                j
                for j in studio.data["jobs"]
                if j["id"] == uid and j.get("fingerprint") and not j.get("removed")
            ),
            None,
        )
        if not job:
            raise HTTPException(404)
        path = studio.video_path(job)
        if version == "variant":
            path = studio.folder(job) / ((job.get("variant") or {}).get("file") or "-")
        elif version == "scene":
            with suppress(Problem):
                path = studio.folder(job) / rework.load(studio.folder(job)).get("scene_file", "scene.mp4")  # fmt: skip
        elif revision:
            row = next(
                (r for r in studio.store.revisions(uid) if r["id"] == revision), None
            )
            path = studio.folder(job) / (
                row["body"]["job"].get("export") or "clip.mp4" if row else "-"
            )
        if not path.is_file():
            raise HTTPException(
                404, "Video nicht verfügbar. Laufwerk und Speicherort prüfen."
            )
        return FileResponse(path, media_type="video/mp4")

    @app.post("/action", status_code=202)
    def action(a: Action):
        studio.start(studio.action, a)
        return {"accepted": True}

    def target_campaign(cid):
        campaign = next(
            (c for c in studio.data["campaigns"] if c["id"] == cid and cid != "local"),
            None,
        )
        if not campaign:
            raise HTTPException(400, "Aktive Kampagne wählen.")
        return campaign

    @app.post("/briefing", status_code=202)
    def import_brief(
        campaign: str = Form(), brief: UploadFile = ..., use_ai: bool = Form(True)
    ):
        if (
            not (brief.filename or "").lower().endswith((".md", ".txt", ".markdown"))
            or not brief.size
            or brief.size > 65536
        ):
            raise HTTPException(400, "Markdown oder TXT mit bis zu 64 KiB wählen.")
        studio.start(
            studio.import_brief, target_campaign(campaign), brief.file.read(), use_ai
        )
        return {"accepted": True}

    @app.post("/profile")
    def profile(
        campaign: str = Form(),
        revision: str = Form(),
        data: str = Form(""),
        confirmed: bool = Form(False),
        discard: bool = Form(False),
        logo: UploadFile | None = None,
    ):
        with studio.lock:
            if studio.busy:
                raise HTTPException(409, "Auftrag läuft noch.")
            target = target_campaign(campaign)
            profiles = studio.data.get("profiles", {})
            pending = studio.proposal and studio.proposal["campaign"] == campaign
            original = studio.proposal if pending else profiles.get(campaign)
            if not original or original["id"] != revision:
                raise HTTPException(409, "Profil geändert. Auswahl aktualisieren.")
            if discard and pending:
                studio.proposal = None
                studio.error = ""
                return {"discarded": True}
            if not confirmed or (logo and (not logo.size or logo.size > 8 * 1024**2)):
                raise HTTPException(
                    400, "Profil bestätigen und PNG-Größe prüfen (max. 8 MiB)."
                )
            try:
                profile = briefing.confirm(
                    studio.root,
                    target,
                    original,
                    data,
                    logo.file.read() if logo else None,
                )
                with studio.store.transaction() as db:
                    # Every confirmed revision stays readable, the newest one is active.
                    db.execute(
                        "insert or replace into profiles values(?,?,?,?)",
                        (
                            profile["version"],
                            campaign,
                            json.dumps(profile),
                            time.time(),
                        ),
                    )
                    studio.save(studio.data, profiles={**profiles, campaign: profile})
            except Problem as exc:
                raise HTTPException(400, str(exc)) from None
            if pending:
                studio.proposal = None
            studio.error = ""
            return {"saved": True}

    @app.post("/render", status_code=202)
    def render(
        campaign: str = Form(),
        brief_id: str = Form("", max_length=32),
        selection: str = Form("", max_length=100000),
        original: bool = Form(False),
        use_ai: bool = Form(False),
        auto_voice: bool = Form(True),
        speaker_zoom: bool = Form(True),
        cache: bool = Form(True),
        count: int = Form(1, ge=0, le=10),
        rights: bool = Form(),
        low: int = Form(ge=3, le=180),
        high: int = Form(ge=3, le=180),
        language: Literal["de", "en", "auto"] = Form(),
        profile: Literal["speech", "rap"] = Form("speech"),
        whisper: Literal["auto", "small", "medium", "large-v3-turbo"] = Form("auto"),
        tags: str = Form("", max_length=400),
        exclude: str = Form("", max_length=500),
        keep_days: int = Form(0),
        auto_fix: bool = Form(True),
        auto_cut: bool = Form(True),
        fine_cut: Literal["", "off", "suggest", "auto"] = Form(""),
        ai_cap: float | None = Form(None, ge=0, le=1000),
        source_id: str = Form("", max_length=11),
        source: UploadFile | None = None,
        sub: UploadFile | None = None,
        voice: UploadFile | None = None,
        vocals: UploadFile | None = None,
    ):
        target = next(
            (c for c in [LOCAL] + studio.state()["campaigns"] if c["id"] == campaign),
            None,
        )
        if (
            not target
            or not rights
            or low > high
            or bool(source) == bool(source_id)
            or re.search("[<>]", tags)
        ):
            raise HTTPException(400, "Quelle, Rechte, Kampagne und Zeitgrenzen prüfen.")
        if voice and target["id"] == "local":
            raise HTTPException(
                400, "Gesprochene Werbung ist nur für Kampagnen vorgesehen."
            )
        if vocals and (profile != "rap" or sub):
            raise HTTPException(
                400,
                "Für eine Gesangsspur bitte Rap auswählen und die Untertiteldatei entfernen.",
            )
        job = new_job(target)
        job.update(
            low=low,
            high=high,
            language="" if language == "auto" else language,
            profile=profile,
            whisper=None if whisper == "auto" else whisper,
            rights=True,
            use_ai=use_ai,
            auto_voice=auto_voice and target["id"] != "local" and not voice,
            auto_hook=True,
            speaker_zoom=speaker_zoom and profile == "speech",
            cache=cache,
            count=count,
            source_id=source_id,
            tags=tags.strip(),
            exclude=exclude,
            auto_fix=auto_fix,
            # Without a choice the former behaviour stays. Songs are never shortened.
            auto_cut=auto_cut if fine_cut == "" else fine_cut == "auto",
            fine_cut="off" if profile == "rap" else fine_cut or "off",
            ai_cap=round(ai_cap * 1_000_000) if ai_cap is not None else None,
        )
        try:
            job["keep_until"] = sources.expiry(keep_days)
            if studio.proposal and studio.proposal["campaign"] == campaign:
                raise Problem(
                    "Offenen Briefing-Import zuerst bestätigen oder verwerfen."
                )
            briefing.attach(job, studio.active(job), brief_id, selection, original)
            folder = studio.allocate(job)
        except Problem as exc:
            raise HTTPException(400, str(exc)) from None
        try:
            source_hash = None
            for f, name, mb in [
                (source, "source.mp4", 4096),
                (sub, "captions.srt", 8),
                (voice, "voice.wav", 12),
                (vocals, "vocals.wav", 1024),
            ]:
                if f:
                    if not f.size or f.size > mb * 1024**2:
                        raise HTTPException(400, f"Datei leer oder größer als {mb} MB.")
                    # Fingerprint while copying, without another pass over large files.
                    sha, size = sources.copy(f.file, folder / name)
                    if f is source:
                        studio.register_source(job, sha, f.filename, size)
                    if cache and not sub and f is (vocals or source):
                        source_hash = sha
            job["source_hash"] = source_hash
            # The order is stored before any work starts and survives a restart.
            with studio.lock:
                studio.data["jobs"].insert(0, job)
                studio.save(studio.data)
                if not studio.busy:
                    studio.start(studio.render, job, source_hash)
        except Problem as exc:
            shutil.rmtree(folder, ignore_errors=True)
            raise HTTPException(400, str(exc)) from None
        except OSError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            raise HTTPException(400, sources.explain(exc)) from None
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return {"accepted": True}

    @app.get("/static/studio.js")
    def script():
        return FileResponse(STATIC / "studio.js", media_type="application/javascript")

    @app.get("/static/style.css")
    def css():
        return FileResponse(STATIC / "style.css", media_type="text/css")

    return app
