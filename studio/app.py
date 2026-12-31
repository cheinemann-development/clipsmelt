"""One local operator, one worker. All remote writes require an explicit action."""

import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Literal

import trame_client
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import accounts as remote
from . import media
from .accounts import Problem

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
        "sync", "youtube", "demo", "upload", "submit", "refresh", "discard", "reconnect"
    ]
    job: str = ""
    visibility: Literal["private", "public"] = "private"
    approved: bool = False
    submit: bool = False
    synthetic: bool = False
    title: str = Field(default="", max_length=100)
    description: str = Field(default="", max_length=4500)
    channel: str = ""
    fingerprint: str = ""


class Studio:
    def __init__(self, root):
        self.root = root
        root.mkdir(exist_ok=True, parents=True)
        self.vault = remote.Vault(root)
        self.lock = threading.RLock()
        self.token = secrets.token_urlsafe(32)
        self.busy = self.error = ""
        self.file = root / "state.json"
        self.data = (
            json.loads(self.file.read_text("utf-8"))
            if self.file.exists()
            else {"jobs": [], "campaigns": [], "totals": None, "channel": None}
        )
        for job in self.data["jobs"]:
            if job["phase"] == "rendering":
                job.update(
                    phase="failed", error="Schnitt unterbrochen. Bitte neu erstellen."
                )
            if job["phase"] == "uploading":
                job.update(
                    phase="uncertain",
                    error="Upload unterbrochen. YouTube Studio prüfen.",
                )

    def save(self, target, **fields):
        with self.lock:
            target.update(fields)
            temp = self.file.with_suffix(".tmp")
            temp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
            temp.replace(self.file)

    def state(self):
        with self.lock:
            return dict(
                **json.loads(json.dumps(self.data)),
                token=self.token,
                busy=self.busy,
                error=self.error,
                ai=bool(os.getenv("STUDIO_AI")),
                local=LOCAL,
                google=(self.root / "youtube-client.json").exists(),
                now=time.time(),
            )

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
        self.busy = stage

    def render(self, job):
        path = self.root / job["id"]
        with self.lock:
            self.data["jobs"].insert(0, job)
            self.save(job, phase="rendering")
        try:
            meta = media.process(path, job, self.progress)
            self.save(
                job, **meta, fingerprint=digest(path / "clip.mp4"), phase="preview"
            )
        except Exception as exc:
            self.save(job, phase="failed", error=self.message(exc))
            raise
        finally:
            (path / "vocals.wav").unlink(missing_ok=True)
            for file in path.glob("source.*"):
                file.unlink(missing_ok=True)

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
                self.save(self.data, totals=await remote.payouts(session))

    async def current(self, job):
        async with remote.creator(self.vault) as session:
            if job["campaign"] not in await remote.campaigns(session):
                raise Problem(
                    "Kampagne geändert oder inaktiv. Neu synchronisieren und prüfen."
                )
            if "create_my_submission" not in await remote.available(session):
                raise Problem("Content Rewards benötigt Lese- und Schreibzugriff.")

    async def receipt(self, job):
        async with remote.creator(self.vault) as session:
            if not job.get("receipt") and time.time() - job["sent"] >= WINDOW:
                raise Problem("30-Minuten-Fenster abgelaufen. Creator-Konto prüfen.")
            self.save(job, **await remote.submission(session, job), phase="submitted")

    def inspect(self, service, job):
        self.progress("YouTube-Status prüfen")
        stats = remote.details(service, job["video"])
        if stats.pop("channel") != job["owner"]:
            raise Problem("Das Video gehört zu einem anderen Kanal.")
        self.save(job, **stats)

    def submit(self, service, job, wait=False):
        if (
            job.get("receipt")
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

    def publish(self, job, a):
        if (
            job["phase"] != "preview"
            or job["demo"]
            or not job.get("rights")
            or not a.approved
            or not a.title.strip()
            or re.search("[<>]", a.title + a.description)
            or not a.description.startswith(job["description"].strip())
            or not a.channel
            or a.channel != (self.data.get("channel") or {}).get("id")
        ):
            raise Problem("Freigabe, Titel, Pflichttext und YouTube-Kanal prüfen.")
        path = self.root / job["id"] / "clip.mp4"
        if digest(path) != job["fingerprint"] or a.fingerprint != job["fingerprint"]:
            raise Problem("Videodatei geändert. Bitte neu rendern.")
        if any(
            other.get("fingerprint") == a.fingerprint
            and other["phase"] in ("uploaded", "submitted", "uploading", "uncertain")
            and other.get("requested") == a.visibility
            for other in self.data["jobs"]
        ):
            raise Problem("Identischer Clip bereits hochgeladen oder Status unklar.")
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
        self.save(
            job,
            phase="uploading",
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
                service, path, a.title, a.description, a.visibility, a.synthetic
            )
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
                raise Problem("YouTube hat keine Video-ID bestätigt.")
        except Exception:
            self.save(
                job,
                phase="uncertain",
                error="Uploadstatus unklar. Vor einem weiteren Upload YouTube Studio prüfen.",
            )
            raise
        self.save(
            job,
            video=video,
            sent=time.time(),
            phase="uploaded",
            url="https://www.youtube.com/shorts/" + video,
        )
        if a.submit:
            self.submit(service, job, wait=True)
        else:
            self.inspect(service, job)

    def action(self, a):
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
            self.progress("Google-Anmeldung")
            self.save(self.data, channel=None)
            return self.save(
                self.data, channel=remote.channel(remote.youtube(self.vault, True))
            )
        if a.action == "demo":
            job = new_job(LOCAL, True)
            (self.root / job["id"]).mkdir()
            return self.render(job)
        job = next((x for x in self.data["jobs"] if x["id"] == a.job), None)
        if not job:
            raise Problem("Clip nicht gefunden.")
        if a.action == "discard" and job["phase"] in ("failed", "preview"):
            shutil.rmtree(self.root / job["id"], ignore_errors=False)
            with self.lock:
                self.data["jobs"].remove(job)
                self.save(self.data)
            return
        if a.action == "upload":
            return self.publish(job, a)
        if not job.get("video"):
            raise Problem("Kein bestätigter Upload.")
        if a.action == "submit" and a.approved:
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

    @app.get("/video/{uid}")
    def video(uid: str):
        if not any(
            j["id"] == uid and j.get("fingerprint") for j in studio.state()["jobs"]
        ):
            raise HTTPException(404)
        return FileResponse(root / uid / "clip.mp4", media_type="video/mp4")

    @app.post("/action", status_code=202)
    def action(a: Action):
        studio.start(studio.action, a)
        return {"accepted": True}

    @app.post("/render", status_code=202)
    def render(
        campaign: str = Form(),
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
            source_id=source_id,
            tags=tags.strip(),
            exclude=exclude,
        )
        folder = root / job["id"]
        folder.mkdir()
        try:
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
                        shutil.copyfileobj(f.file, stream)
            studio.start(studio.render, job)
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
