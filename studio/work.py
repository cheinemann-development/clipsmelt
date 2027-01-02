"""Steps, sources, revisions and checked corrections around one clip."""

import hashlib

import shutil
import time
import uuid
from contextlib import contextmanager, suppress

from . import (
    cutlist,
    findings,
    history,
    media,
    polish,
    quality,
    refine,
    repair,
    rework,
    seen,
    sources,
)
from .accounts import Problem
from .providers import AIError
from .selection import Selection

LABELS = {
    "recognition": "Ton erkennen", "produce": "Clip erstellen", "draft": "Texte entwerfen", "check": "Text prüfen",
    "edit": "Korrektur rendern", "frames": "Bilder prüfen", "evaluate": "Passagen bewerten", "listen": "Ton erneut erkennen",
    "publish": "Veröffentlichen", "topics": "Themen suchen", "refine": "Feinschnitt prüfen", "audit": "Fertige MP4 prüfen",
}  # fmt: skip


class Stop(Exception):
    """The person paused or cancelled. Raised only between steps, never during an upload."""

    def __init__(self, pause):
        super().__init__(
            "Produktion pausiert."
            if pause
            else "Auftrag abgebrochen. Fertige Clips bleiben erhalten."
        )
        self.pause = pause


def classify(exc):
    """Error classes decide whether a retry makes sense."""
    if isinstance(exc, Stop):
        return "paused" if exc.pause else "cancelled"
    if isinstance(exc, sources.Missing):
        return "missing_source"
    if isinstance(exc, AIError):
        return "provider_" + exc.kind
    if isinstance(exc, Problem):
        return "input"
    if isinstance(exc, OSError):
        return "storage"
    if (
        isinstance(exc, media.subprocess.SubprocessError)
        or type(exc).__name__ == "FFmpegError"
    ):
        return "media"
    return "internal"


class Work(Selection):
    # --- steps ------------------------------------------------------------------

    @contextmanager
    def step(self, job, kind, detail=""):
        uid, previous = self.store.begin(job["id"], kind, detail), self.step_now
        self.step_now = {
            "kind": kind,
            "started": time.time(),
            "typical": self.store.typical(kind),
        }
        try:
            yield
        except BaseException as exc:
            # After a real crash the entry stays open and is closed at the next start.
            if isinstance(exc, Exception):
                name = classify(exc)
                self.store.finish(
                    uid,
                    name if name in ("paused", "cancelled") else "failed",
                    name,
                    self.message(exc),
                )
            raise
        else:
            self.store.finish(uid, "done")
        finally:
            self.step_now = previous

    def work(self, now):
        """Running step with an estimate from own measurements. Without any, the time stays unknown."""
        step = self.step_now
        if not self.busy or not step:
            return None
        elapsed = now - step["started"]
        left = step["typical"] - elapsed if step["typical"] else None
        return {
            "label": LABELS.get(step["kind"], step["kind"]),
            "elapsed": int(elapsed),
            "eta": int(left) if left and left > 0 else None,
            "order": self.running,
        }

    def checkpoint(self, job=None):
        """Called before every clip and before every external request."""
        if self.data.get("halted"):
            raise Stop(True)
        if self.running in self.cancelled:
            raise Stop(False)

    # --- sources ----------------------------------------------------------------

    def source_row(self, job):
        row = (
            self.store.one("select * from sources where id=?", job["source_ref"])
            if job.get("source_ref")
            else None
        )
        return row

    def ask_source(self, head):
        """Name exactly the file that is missing."""
        if not sources.reachable(self.folder(head)):
            return "Das Laufwerk des Videoordners ist nicht erreichbar. Datenträger anschließen und fortsetzen."
        row = self.source_row(head)
        if not row:
            return "Die Originaldatei liegt nicht mehr vor. Bitte neu schneiden."
        self.save(
            head,
            wants={"name": row["name"], "bytes": row["bytes"], "sha": row["sha"][:12]},
        )
        return f"Originaldatei {sources.describe(row)} erneut auswählen."

    def original(self, head):
        path = self.folder(head) / "source.mp4"
        if not path.is_file():
            raise sources.Missing(self.ask_source(head))
        return path

    def relink(self, job, stream):
        head = self.head(job)
        row = self.source_row(head) if head else None
        if not row:
            raise Problem(
                "Für diesen Clip ist keine Originaldatei mit Prüfsumme bekannt. Bitte neu schneiden."
            )
        path = sources.relink(stream, self.folder(head), row)
        open_clips = any(
            (j is head or j.get("batch") == head["id"]) and j["phase"] == "failed"
            for j in self.data["jobs"]
        )
        # Without an explicit choice the copy is only kept until the work is done.
        until = max(head.get("keep_until") or 0, time.time() + 86400)
        self.save(head, wants=None, keep_until=until)
        self.store.keep(row["id"], path, until)
        if open_clips:
            self.resume(head)

    def retain(self, job, folder):
        until = job.get("keep_until")
        path = folder / "source.mp4"
        for file in folder.glob("source.*"):
            if not (file == path and until and until > time.time()):
                file.unlink(missing_ok=True)
        if job.get("source_ref"):
            kept = path.is_file()
            self.store.keep(
                job["source_ref"], path if kept else None, until if kept else None
            )

    def expired(self, now):
        """First finished order whose working copy of the original has reached its end."""
        for job in self.data["jobs"]:
            if (
                job.get("keep_until")
                and job["keep_until"] <= now
                and not any(
                    (j is job or j.get("batch") == job["id"])
                    and j["phase"] in ("waiting", "rendering")
                    for j in self.data["jobs"]
                )
            ):
                return job
        return None

    def drop_source(self, job):
        folder = self.folder(job)
        if folder.is_dir() and not folder.is_symlink():
            for file in folder.glob("source.*"):
                file.unlink(missing_ok=True)
        if job.get("source_ref"):
            self.store.keep(job["source_ref"], None, None)
        self.save(job, keep_until=None)

    def storage(self, now):
        rows = []
        for job in self.data["jobs"]:
            if job.get("keep_until"):
                row = self.source_row(job) or {}
                rows.append(
                    {
                        "job": job["id"],
                        "name": row.get("name", ""),
                        "bytes": row.get("bytes") or 0,
                        "until": job["keep_until"],
                    }
                )
        free = None
        with suppress(OSError):
            free = shutil.disk_usage(self.data.get("video_folder") or self.root).free
        return {"kept": rows, "total": sum(r["bytes"] for r in rows), "free": free}

    def api_costs(self, since):
        """Booked cloud spending per campaign in micro-USD. Unclear amounts count as reserved."""
        from .costs import BLOCKED

        return {
            r["campaign"] or "": r["total"]
            for r in self.store.rows(
                f"select campaign, sum({BLOCKED}) as total from charges where created>=? group by campaign",
                since,
            )
        }

    def intact(self, item):
        try:
            with self.video_path(item).open("rb") as stream:
                return (
                    hashlib.file_digest(stream, "sha256").hexdigest()
                    == item["fingerprint"]
                )
        except (OSError, KeyError):
            return False

    # --- revisions --------------------------------------------------------------

    def revise(self, job, reason):
        folder = self.folder(job)
        body = history.snapshot(folder, job)
        uid = self.store.revise(job, reason, body)
        self.save(job, revision_id=uid)
        self.refresh_findings(job, body["edit"])
        history.prune(folder, job, self.store.revisions(job["id"]))

    def versions(self, job):
        folder = self.folder(job)
        rows = []
        for row in self.store.revisions(job["id"]):
            body = row["body"]
            rows.append(
                {
                    "id": row["id"], "number": row["number"], "reason": row["reason"], "created": row["created"],
                    "parent": row["parent"], "active": row["id"] == job.get("revision_id"),
                    "duration": body["job"].get("duration"), "hook": body["job"].get("hook", ""),
                    "available": history.available(folder, row), "cutlist": body.get("cutlist"),
                    "errors": (body["job"].get("audit") or {}).get("errors", []),
                }
            )  # fmt: skip
        return rows

    def undo(self, job, data):
        """Going back creates a new revision, so nothing is lost and approvals become invalid."""
        row = next(
            (
                r
                for r in self.store.revisions(job["id"])
                if r["id"] == data.get("revision")
            ),
            None,
        )
        if not row:
            raise Problem("Diese Fassung gibt es nicht mehr.")
        fields = history.restore(self.folder(job), row)
        self.save(
            job,
            **{**{k: None for k in ("variant",)}, **fields},
            copy_review=None,
            seen={},
        )
        self.save(job, audit=self.audit(job, "Fassung wiederhergestellt"))
        self.revise(job, f"Zurück zu Fassung {row['number']}")
        self.validate_release(job)
        self.log(job, "edit", f"Fassung {row['number']} wiederhergestellt.")

    def audit(self, job, reason):
        """Check the file that would be uploaded and remember for which profile and why."""
        with self.step(job, "audit", reason):
            result = quality.audit(self.video_path(job), job, self.root)
        return dict(
            result,
            id=uuid.uuid4().hex,
            at=time.time(),
            fingerprint=job["fingerprint"],
            profile=job.get("brief_id"),
            reason=reason,
        )

    # --- cutting again ------------------------------------------------------------

    def recut(self, job, data):
        """New borders from the original recording. Needs the file, but no recognition."""
        try:
            start, end = round(float(data["start"]), 3), round(float(data["end"]), 3)
        except (KeyError, TypeError, ValueError):
            raise Problem("Anfang und Ende in Sekunden angeben.") from None
        if (
            not 0 <= start < end
            or not job["low"] - 1e-6 <= end - start <= job["high"] + 1e-6
        ):
            raise Problem(
                f"Der Ausschnitt muss {job['low']} bis {job['high']} s lang sein."
            )
        window = job.get("window")
        released = [window] if window else job.get("allowed") or []
        if released and not any(a - 1e-6 <= start and end <= b + 1e-6 for a, b in released):  # fmt: skip
            raise Problem(
                "Der Ausschnitt verlässt den im Briefing erlaubten Zeitbereich."
            )
        head = self.head(job)
        words = self.store.transcript(head["id"]) if head else None
        if not words:
            raise Problem("Das Transkript der Aufnahme fehlt. Bitte neu schneiden.")
        source = self.original(head)
        picked = [w for w in words if w["e"] > start and w["s"] < end]
        if not picked:
            raise Problem("In diesem Bereich gibt es keine Sprache.")
        clip = cutlist.attach(
            {"start": start, "end": end, "words": picked, "text": ""}, words
        )
        clip, edits, _ = polish.prepare(
            clip, job, "", False, manual=(source.parent / "captions.srt").exists()
        )
        folder = self.folder(job)
        scene = f"scene-{uuid.uuid4().hex}.mp4"
        self.progress("Neuen Ausschnitt übernehmen")
        edit = media.begin(source.parent, folder, job, clip, scene=scene)
        edit = self.fine_cut(job, edit, folder, clip["context"])
        self.rerender(
            job, edit, reason="Neuer Ausschnitt aus dem Original", start=round(start, 2), range=[start, end],
            corrections=edits, surroundings=clip["context"], copy_review=None, seen={}, advice=None,
        )  # fmt: skip

    # --- fine cut -------------------------------------------------------------------

    def fine_cut(self, job, edit, folder, context=None):
        """Let the chosen model propose cuts on word ids. Everything is decided locally."""
        mode = job.get("fine_cut") or "off"
        if (
            mode not in ("suggest", "auto")
            or not job.get("use_ai")
            or job["demo"]
            or job.get("profile") == "rap"
        ):
            return edit
        refine.label(edit["words"], edit.get("offset", 0.0))
        # The id depends on the audible words, so an answer for other words can never fit.
        candidate = "k" + refine.base(refine.current(edit))[:12]
        label = "Cloud" if self.ai.external("refine") else "Lokale KI"
        self.progress(label + " · Feinschnitt prüfen")
        provider = self.ai.choice("refine").provider
        try:
            with self.step(job, "refine"):
                plan, used = self.consult(
                    job, "refine", refine.PROMPT, refine.payload(edit, candidate, job, context),
                    refine.Cutplan, limit=refine.ANSWER,
                )  # fmt: skip
        except Problem as exc:
            # Without an answer the local suggestions stay as they are.
            refine.record(edit, None, [], [], mode=mode, model="", provider=provider)
            edit["refine"]["error"] = str(exc)
            return edit
        scene = folder / edit.get("scene_file", "scene.mp4")
        sound = db = level = None
        with suppress(OSError, ValueError):
            sound = media.hearing.samples(scene)
            db = media.hearing.envelope(sound)
            level = media.hearing.talking(db, edit.get("heard") or [])
        if db is not None and not len(db):
            sound = db = level = None
        entries, refused = refine.check(
            plan, edit, candidate, db=db, level=level, sound=sound,
            confirm=lambda a, b: self.listen_twice(scene, edit, job, a, b),
        )  # fmt: skip
        edit["cuts"] = refine.merge(edit, entries, low=job["low"], auto=mode == "auto")
        return refine.record(
            edit, plan, entries, refused, mode=mode, model=used, provider=provider
        )

    def listen_twice(self, scene, edit, job, a, b):
        """Recognise both attempts on their own. Only what is heard twice is a repetition."""
        words, n = refine.current(edit), b - a + 1
        head = refine.head(words, a, b)
        for first, last in ((a, b), (b + 1, min(len(words) - 1, b + n))):
            start = max(0.0, words[first]["s"] - 0.15)
            end = min(edit["duration"], words[last]["e"] + 0.15)
            try:
                got, _ = media.hear(scene, start, end, job)
            except media.SILENT:
                return ["Für die Hörprüfung dieser Stelle fehlt das lokale Sprachmodell."]  # fmt: skip
            said = media.hearing.canon(" ".join(w["w"] for w in media.hearing.whole(got)))  # fmt: skip
            if not head or not any(
                all(refine.kin(x, y) for x, y in zip(head, said[i:], strict=False))
                for i in range(len(said) - len(head) + 1)
            ):
                return ["Die zweite Erkennung bestätigt die beiden Anläufe nicht. Stelle anhören."]  # fmt: skip
        return []

    def refine_clip(self, job, data):
        """Check the fine cut of a finished clip again, without touching decisions by hand."""
        mode = data.get("mode")
        if mode not in refine.MODES:
            raise Problem("Feinschnitt: Aus, Vorschläge prüfen oder Sichere Kürzungen automatisch wählen.")  # fmt: skip
        folder = self.folder(job)
        edit = rework.load(folder)
        self.save(job, fine_cut=mode)
        if mode == "off":
            return
        if job.get("profile") == "rap":
            raise Problem("Für Musik und Rap gibt es keinen Feinschnitt.")
        self.save(job, use_ai=True)
        before = rework.active_cuts(edit)
        edit = self.fine_cut(job, edit, folder, job.get("surroundings"))
        if error := (edit.get("refine") or {}).get("error"):
            self.keep_edit(job, edit)
            raise Problem(error)
        if rework.active_cuts(edit) != before:
            self.rerender(job, edit, reason="Feinschnitt mit KI geprüft")
        else:
            self.keep_edit(job, edit)

    def keep_edit(self, job, edit):
        """Store decisions that do not change the picture or the sound."""
        rework.store(self.folder(job), edit)
        self.save(job, **self.derive(edit, job.get("lead", 0)))
        self.refresh_findings(job, edit)

    def decide_cut(self, job, data):
        """Accept or decline one proposal, or turn a decision back into a proposal."""
        edit = rework.load(self.folder(job))
        render = refine.decide(edit, data.get("cut"), data.get("state"), job["low"])
        if render is None:
            raise Problem("Schnittvorschlag nicht mehr aktuell.")
        names = {"accept": "Kürzung übernommen", "decline": "Kürzung abgelehnt", "reset": "Kürzung zurückgesetzt"}  # fmt: skip
        if render:
            return self.rerender(job, edit, reason=names[data["state"]])
        self.keep_edit(job, edit)
        self.log(job, "edit", names[data["state"]] + ".")

    # --- recognition of a single passage ---------------------------------------------

    def relisten(self, job, data):
        """Recognise one reported passage again. The result is only a suggestion."""
        item = self.finding(job, data, ("voice", "double"))
        edit = rework.load(self.folder(job))
        scene = self.folder(job) / edit.get("scene_file", "scene.mp4")
        plan = rework.plan(edit, job.get("lead", 0))
        a = rework.origin(item["t"], plan)
        b = rework.origin(item.get("until", item["t"] + 0.5), plan, end=True)
        start, end = max(0.0, a - 0.4), min(edit["duration"], b + 0.4)
        self.progress("Stelle erneut anhören")
        with self.step(job, "listen"):
            if self.ai.external("transcribe"):
                audio = media.sound_clip(scene, start, end)
                text, model = self.ai.listen(
                    audio, end - start, job=job, language=job.get("language") or None
                )
                words = self.timed_guess(text, a, b)
            else:
                words, model = media.hear(scene, start, end, job)
        taken = [(w["s"], w["e"]) for w in edit["words"]]
        # A measured border may touch the neighbouring word, as the captions allow it.
        words = [
            w
            for w in words
            if not any(min(e, w["e"]) - max(s, w["s"]) > 0.02 for s, e in taken)
        ]
        result = {
            "finding": item["id"],
            "words": words,
            "model": model,
            "at": time.time(),
        }
        self.save(job, heard_again=result)
        if not words:
            raise Problem(
                "An dieser Stelle wurde kein weiteres Wort erkannt. Bitte selbst anhören."
            )

    def timed_guess(self, text, a, b):
        tokens = text.split()[:12]
        size = (b - a) / len(tokens) if tokens else 0
        return [
            {
                "w": t,
                "s": round(a + n * size, 3),
                "e": round(a + (n + 1) * size, 3),
                "estimated": True,
            }
            for n, t in enumerate(tokens)
        ]

    def finding(self, job, data, kind):
        item = next(
            (
                f
                for f in job.get("findings", [])
                if f["id"] == data.get("finding")
                and f["kind"] in ((kind,) if isinstance(kind, str) else kind)
            ),
            None,
        )
        if not item:
            raise Problem("Befund nicht mehr aktuell.")
        return item

    # --- corrections --------------------------------------------------------------

    def undo_fix(self, job, data):
        """Take back automatic spellings, one or all. The decision then counts as intended."""
        edit = rework.load(self.folder(job))
        ids = set(data.get("ids") or [])
        hits = [w for w in edit["words"] if w.get("was") and w["ids"][0] in ids]
        if not hits:
            raise Problem("Diese Korrektur gibt es nicht mehr.")
        for word in hits:
            word.update(w=word.pop("was"), intended=True)
            word.pop("by", None)
        self.rerender(job, edit, reason="Korrektur zurückgenommen")

    def start_repair(self, job, _data=None):
        self.repair(job)

    def repair(self, job):
        """At most two automatic rounds. Identical findings or texts end it earlier."""
        folder = self.folder(job)

        def collect():
            return [f for f in findings.outstanding(job) if f["level"] == "block"]

        def apply(fixes):
            self.checkpoint()
            edit, fields = rework.load(folder), {}
            for fix in fixes:
                for word in edit["words"]:
                    if rework.plain(word["w"]) == fix["wrong"] and not word.get(
                        "intended"
                    ):
                        word.setdefault("was", word["w"])
                        word.update(
                            w=rework.respell(word["w"], fix["term"]), by="Wörterbuch"
                        )
                for name in ("title", "hook"):
                    old = fields.get(name, job.get(name) or "")
                    new = " ".join(
                        rework.respell(t, fix["term"])
                        if rework.plain(t) == fix["wrong"]
                        else t
                        for t in old.split()
                    )
                    if new != old:
                        fields[name] = new
            good = job.get("revision_id") if not (job.get("audit") or {}).get("errors") else None  # fmt: skip
            self.rerender(job, edit, reason="Automatische Korrektur", **fields)
            if good and (job.get("audit") or {}).get("errors"):
                # A correction that damages the file is taken back at once.
                self.undo(job, {"revision": good})
                raise Problem("Die Korrektur hat die Prüfung verschlechtert. Die letzte intakte Fassung ist wieder aktiv.")  # fmt: skip

        try:
            edit = rework.load(folder)
        except Problem:
            return
        result = repair.run(
            collect, lambda found: self.propose(job, edit, found), apply,
            lambda: repair.content(job, rework.load(folder)), stop=(Problem, OSError, media.ff.FFmpegError),
        )  # fmt: skip
        self.save(job, repair=dict(result, at=time.time()))
        if result["rounds"]:
            self.log(
                job, "repair", f"{result['rounds']} Korrekturrunden. {result['reason']}"
            )

    def propose(self, job, edit, found):
        return repair.propose(job, edit, found)

    # --- pictures -----------------------------------------------------------------

    def inspect_frames(self, job, _data=None):
        """Send selected stills of the finished file, if the person allowed it."""
        path = self.video_path(job)
        self.progress("Cloud · Einzelbilder des fertigen Clips prüfen")
        fingerprint = job["fingerprint"]
        try:
            with self.step(job, "frames"):
                result = seen.inspect(
                    path,
                    job,
                    rework.load(self.folder(job)),
                    self.ai,
                    self.folder(job) / "captions.ass",
                )
        except Problem as exc:
            # A failed check is an open check, never a passed one.
            self.save(
                job,
                vision={
                    "fingerprint": fingerprint,
                    "error": str(exc),
                    "at": time.time(),
                },
            )
            self.refresh_findings(job)
            raise
        self.save(job, vision=dict(result, fingerprint=fingerprint, at=time.time()))
        self.refresh_findings(job)

    def submitting(self, job):
        """Same key for the same attempt. An unclear one is asked again, never doubled."""
        known = self.store.one("select id, status from actions where dedupe=? and status in ('intent','sent','unclear')", "submit|" + job["key"])  # fmt: skip
        if known:
            return known["id"]
        return self.store.intend(
            "submit",
            job,
            "submit|" + job["key"],
            job["campaign"]["id"],
            {"url": job.get("url")},
            job.get("approval"),
        )

    def similar_uploads(self, job):
        """The same passage cut again is still the same post."""
        ref, span = job.get("source_sha"), job.get("range")
        result = []
        for other in self.data["jobs"]:
            if other is job or not (
                other.get("video") or other["phase"] in ("uploading", "uncertain")
            ):
                continue
            if (
                other.get("requested") != "public"
                or other["campaign"]["id"] != job["campaign"]["id"]
            ):
                continue
            theirs, share = other.get("range"), 0.0
            if ref and ref == other.get("source_sha") and span and theirs:
                common = min(span[1], theirs[1]) - max(span[0], theirs[0])
                share = max(0.0, common) / min(span[1] - span[0], theirs[1] - theirs[0])
            text = media.similar(
                {"text": job.get("text", "")}, {"text": other.get("text") or " ".join(w["w"] for w in other.get("timeline") or [])}
            )  # fmt: skip
            if share > 0.5 or text > 0.75:
                result.append(
                    {
                        "job": other["id"],
                        "title": other.get("title", ""),
                        "share": round(max(share, text), 2),
                        "same": share > 0.9,
                    }
                )
        return result
