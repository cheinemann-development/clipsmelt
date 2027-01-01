"""One local operator, one worker. All remote writes require an explicit action."""

import asyncio
import hashlib
import json
import re
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Literal

import trame_client
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import accounts as remote
from . import (
    briefing,
    disclosure,
    editorial,
    evidence,
    findings,
    fit,
    ledger,
    media,
    polish,
    quality,
    rework,
    transcripts,
)
from .accounts import Problem
from .flow import Flow, Plan, parse

ORIGIN = "http://127.0.0.1:8765"
STATIC = Path(__file__).parent / "static"
VUE = Path(trame_client.__file__).parent / "module/vue3-www/vue.global.js"
LOCAL = {
    "id": "local",
    "name": "Lokaler Schnitt",
    "brief": "Für eigene Aufnahmen und Tests. Keine Einreichung.",
}
WINDOW = 30 * 60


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
        self.lock = threading.RLock()
        self.token = secrets.token_urlsafe(32)
        self.busy = self.error = ""
        self.models = []
        self.proposal = None
        self.meter = None
        self.brief_started = None
        self.scan_result = None
        self.stage_prefix = ""
        self.file = root / "state.json"
        self.data = (
            json.loads(self.file.read_text("utf-8"))
            if self.file.exists()
            else {"jobs": [], "campaigns": [], "totals": None, "channel": None}
        )
        self.recover()

    def save(self, target, **fields):
        with self.lock:
            target.update(fields)
            temp = self.file.with_suffix(".tmp")
            temp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
            temp.replace(self.file)

    def state(self):
        with self.lock:
            now = time.time()
            live = [j for j in self.data["jobs"]]
            statuses = {j["id"]: ledger.status(j, self.active(j), now) for j in live}
            return dict(
                **json.loads(json.dumps(self.data)),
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
                tasks=ledger.tasks(self.data, statuses, now),
                fits=fit.rank(self.data, self.data.get("can_submit")),
                figures={
                    "all": ledger.metrics(self.data),
                    "90": ledger.metrics(self.data, now - 90 * 86400),
                    "30": ledger.metrics(self.data, now - 30 * 86400),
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
                self.data.get("model", ""),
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
        review = editorial.local(
            editorial.check, job, a.title, a.description, self.data.get("model", "")
        )
        self.save(job, copy_review=review)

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
        if isinstance(exc, Problem):
            return str(exc)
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
                            r"(?:clip(?:-[a-f0-9]{32})?\.mp4|variant-[a-f0-9]{32}\.mp4|scene\.mp4|(?:edit|plan)\.(?:json|tmp)|campaign\.png|captions\.(?:srt|ass)|(?:voice|vocals)\.wav|mix\.mp4|opening\.ass|opening-[a-f0-9]{32}\.mp4|source\.[a-zA-Z0-9.]+)",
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
                    ):
                        item.pop(field, None)
                    ledger.note(item, "cleanup", "Lokale Dateien entfernt.")
                else:
                    self.data["jobs"].remove(item)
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

    def change_hook(self, job, text, **updates):
        self.progress("Einstieg rendern")
        folder = self.folder(job)
        base = folder / job.get("base", "clip.mp4")
        if digest(base) != job["base_hash"]:
            raise Problem("Grundvideo geändert. Bitte neu schneiden.")
        name = media.opening(
            folder, text, base.name, (job.get("layout") or {}).get("hook", 350)
        )
        updates.setdefault("hook_source", "Manuell" if text else "")
        if job.get("audit_required"):
            self.progress("Gerenderte MP4 prüfen")
            updates["audit"] = quality.audit(
                folder / name, dict(job, hook=text), self.root
            )
        self.save(
            job, hook=text, export=name, fingerprint=digest(folder / name), **updates
        )
        self.refresh_findings(job)
        self.validate_release(job)
        for previous in folder.glob("opening-*.mp4"):
            if previous.name != name and re.fullmatch(
                r"opening-[a-f0-9]{32}\.mp4", previous.name
            ):
                with suppress(OSError):
                    previous.unlink()

    def generate(self, job):
        """Titles, description and hook from the words that are really in the clip."""
        self.progress("Lokale KI · Titel, Beschreibung und Einstieg")
        data = editorial.local(
            editorial.generate, job, self.history(), self.data.get("model", "")
        )
        data.update(
            revision=uuid.uuid4().hex,
            ai_error="",
            hook_error="",
            hook_source="Lokale KI",
        )
        try:
            self.change_hook(job, data["draft"]["hook"], **data)
        except Problem as exc:
            data["hook_error"] = str(exc)
            self.save(job, **data)

    def report(self, meter):
        with self.lock:
            self.meter = meter

    def analyse(self, job, folder, source_hash):
        """Recognition and selection. The result survives a restart in plan.json."""
        started = time.monotonic()
        _, transcript, clips, ranker = media.prepare(
            folder, job, self.progress, report=self.report, source_hash=source_hash
        )
        transcript = transcript or {}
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
        temp = folder / "plan.tmp"
        temp.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        temp.replace(folder / "plan.json")
        self.save(
            job,
            skipped=transcript.get("skipped", []),
            wanted=job.get("count", 1),
            analysis_seconds=round(time.monotonic() - started, 1),
        )
        ledger.note(
            job,
            "analysis",
            f"Auswertung abgeschlossen · {len(clips)} Ausschnitte · {transcript.get('mode', 'Untertiteldatei')}",
        )
        return plan

    def saved_plan(self, job, folder):
        try:
            plan = json.loads((folder / "plan.json").read_text("utf-8"))
            return plan if plan["ids"][0] == job["id"] else None
        except (OSError, ValueError, KeyError, IndexError):
            return None

    def render(self, job, source_hash=None):
        """Produce all clips of one order. Finished clips are skipped when it continues."""
        source_folder = self.folder(job)
        with self.lock:
            if not any(j is job for j in self.data["jobs"]):
                self.data["jobs"].insert(0, job)
            self.save(job, source_hash=source_hash)
            if job["phase"] not in ("preview", "uploaded", "submitted"):
                self.save(job, phase="rendering", error="")
        keep_source = False
        batch = [job]
        try:
            if job.get("logo"):
                shutil.copyfile(self.logo(job), source_folder / "campaign.png")
            plan = self.saved_plan(job, source_folder)
            if plan:
                self.progress("Auftrag fortsetzen")
                ledger.note(job, "resume", "Nach Unterbrechung fortgesetzt.")
                if not (source_folder / "source.mp4").is_file():
                    if job["demo"]:
                        media.fixture(source_folder)
                    else:
                        media.fetch(job["source_id"], source_folder)
            else:
                plan = self.analyse(job, source_folder, source_hash)
            transcript, clips, ranker = (
                plan["transcript"],
                plan["clips"],
                plan["ranker"],
            )
            if "voice_source" not in job:
                if job.get("auto_voice"):
                    self.progress("Lokalen Werbehinweis vorbereiten")
                job.pop("voice_error", None)
                job.update(disclosure.prepare(source_folder, job))
            job.pop("cuts", None)
            shared = (
                "campaign demo low high language tags exclude rules brief_id logo source_confirmed"
                " is_20vc profile whisper rights use_ai auto_voice auto_hook speaker_zoom cache count"
                " source_id voice_source voice_error auto source_name created"
            ).split()
            batch = []
            with self.lock:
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
                batch_meter.advance(index - 1)
                self.stage_prefix = (
                    f"Clip {index}/{len(batch)} · " if len(batch) > 1 else ""
                )
                started = time.monotonic()
                try:
                    offline = self.produce(
                        job, item, clip, transcript, ranker, source_folder, offline
                    )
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
        except Exception as exc:
            # Missing models or a broken connection can be solved, wrong settings cannot.
            keep_source = keep_source or not isinstance(exc, Problem)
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
            (source_folder / "campaign.png").unlink(missing_ok=True)
            if not keep_source:
                for name in ("vocals.wav", "plan.json"):
                    (source_folder / name).unlink(missing_ok=True)
                for file in source_folder.glob("source.*"):
                    file.unlink(missing_ok=True)

    def produce(self, job, item, clip, transcript, ranker, source_folder, offline):
        """One clip from selection to checked MP4. Returns a lasting AI outage, if any."""
        self.progress("Hochformat und Untertitel rendern")
        if item is job:
            folder = source_folder
        elif self.folder(item).is_dir():
            folder = self.folder(item)
        else:
            folder = self.allocate(item)
        if isinstance(clip, dict) and clip.get("words"):
            correct = (
                item.get("use_ai")
                and not item["demo"]
                and not (source_folder / "captions.srt").exists()
                and not offline
            )
            if correct:
                self.progress("Lokale KI · Schreibweisen mit dem Briefing abgleichen")
            clip, edits, warning = polish.prepare(
                clip, item, self.data.get("model", ""), correct
            )
            if warning and ("nicht erreichbar" in warning or "ohne Antwort" in warning):
                offline = warning
            item.update(corrections=edits, correction_warning=warning or offline)
            self.progress(
                "Sprecherzoom und Untertitel rendern"
                if item.get("speaker_zoom")
                else "Hochformat und Untertitel rendern"
            )
        meta = media.render_clip(
            source_folder, folder, item, None, transcript, clip, ranker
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
        )
        if item.get("use_ai") and not item["demo"]:
            if not offline:
                try:
                    self.generate(item)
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
                    hook_source="Lokaler Ersatz · vor Freigabe prüfen",
                    copy_review=None,
                )
            except Problem as exc:
                self.save(item, hook_error=str(exc))
        if item.get("audit_required") and not item.get("audit"):
            self.progress("Gerenderte MP4 prüfen")
            self.save(item, audit=quality.audit(self.video_path(item), item, self.root))
        self.refresh_findings(item, edit)
        return offline

    async def sync(self):
        self.progress("Content Rewards · Anmeldung und Kampagnen")
        async with remote.creator(self.vault) as session:
            items = await remote.campaigns(session)
            names = await remote.available(session)
            self.save(
                self.data,
                campaigns=items,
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
        async with remote.creator(self.vault) as session:
            # Newer versions store more details. Compare what was known when cutting.
            known = job["campaign"]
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
            try:
                result = await remote.submission(session, job)
            except remote.Refused as exc:
                # A refusal is final for its key. After an unclear error the key must stay.
                if not job.get("receipt") and exc.code in (
                    "permission_denied",
                    "invalid_request",
                ):
                    self.save(job, key=str(uuid.uuid4()))
                raise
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
                self.unpaused()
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

    def unpaused(self):
        if self.data.get("paused"):
            raise Problem("Veröffentlichungen und Einreichungen sind pausiert.")

    def publish(self, job, a):
        self.unpaused()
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
            audit = quality.audit(path, job, self.root)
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
            text["findings"] = findings.collect(text, edit)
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
        self.unpaused()
        self.save(
            job,
            phase="uploading",
            approved_at=job.get("approved_at") or time.time(),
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

    @app.get("/video/{uid}")
    def video(uid: str, version: Literal["", "variant", "scene"] = ""):
        job = next(
            (
                j
                for j in studio.state()["jobs"]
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
            path = studio.folder(job) / "scene.mp4"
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
        )
        try:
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
                    with (folder / name).open("wb") as stream:
                        if cache and not sub and f is (vocals or source):
                            # Fingerprint the recognition input while copying it, without
                            # another pass over multi-gigabyte source files.
                            sha = hashlib.sha256()
                            while chunk := f.file.read(1024**2):
                                sha.update(chunk)
                                stream.write(chunk)
                            source_hash = sha.hexdigest()
                        else:
                            shutil.copyfileobj(f.file, stream)
            job["source_hash"] = source_hash
            # The order is stored before any work starts and survives a restart.
            with studio.lock:
                studio.data["jobs"].insert(0, job)
                studio.save(studio.data)
                if not studio.busy:
                    studio.start(studio.render, job, source_hash)
        except OSError:
            shutil.rmtree(folder, ignore_errors=True)
            raise HTTPException(
                400, "Datei konnte nicht gespeichert werden. Freien Speicher prüfen."
            ) from None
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
