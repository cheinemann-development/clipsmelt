"""Revisions of one clip. Every finished MP4 can be compared with and restored from its predecessor."""

import hashlib
import re
from contextlib import suppress

from . import rework
from .accounts import Problem

KEEP = 3
FIELDS = (
    "duration text timeline rendered_logo audit_required framing landscape layout lead voice_offset voice_mixed"
    " voice_covers uncaptioned words_low suggestions shots scene framed base export base_hash fingerprint hook"
    " hook_source audit corrections start rules brief_id logo prefix low high tags zooms range"
    " voice_conflict voice_span plan voiced listening recovered hook_rejected refine scene_file"
).split()
# State of one render. A version saved before these existed has to clear them.
RENDERED = (
    "voice_conflict voice_span plan voiced listening recovered hook_rejected refine".split()
)
OWN = re.compile(r"(?:clip|opening|scene)-[a-f0-9]{32}\.mp4|clip\.mp4|scene\.mp4")


def snapshot(folder, job):
    edit = None
    with suppress(Problem):
        edit = rework.load(folder)
    captions = ""
    with suppress(OSError):
        captions = (folder / "captions.ass").read_text("utf-8")
    return {
        "job": {k: job[k] for k in FIELDS if k in job},
        "edit": edit,
        "captions": captions,
        "cutlist": cutlist(job, edit),
    }


def cutlist(job, edit):
    """What was taken from the original, in source time, independent of the rendered file."""
    if not edit:
        return None
    at = edit.get("offset", job.get("start", 0))
    return {
        "source": job.get("source_ref"),
        "start": at,
        "end": round(at + edit["duration"], 3),
        "words": [i for w in edit["words"] for i in w.get("ids", [])],
        "removed": [
            [round(at + a, 3), round(at + b, 3)] for a, b in rework.active_cuts(edit)
        ],
    }


def files(body):
    job, edit = body["job"], body.get("edit") or {}
    return {
        job.get("base", "clip.mp4"),
        job.get("export"),
        edit.get("scene_file", "scene.mp4"),
    } - {None}


def prune(folder, job, rows):
    """Keep the files of the last revisions and of the active one. Never touch other files."""
    # Clips of earlier versions carry no „base“ and use the original name.
    wanted = {job.get("base", "clip.mp4"), job.get("export")}
    for row in rows[-KEEP:]:
        wanted |= files(row["body"])
    for path in folder.iterdir():
        if (
            OWN.fullmatch(path.name)
            and path.name not in wanted
            and path.name != "scene.mp4"
        ):
            with suppress(OSError):
                path.unlink()


def available(folder, row):
    return all((folder / name).is_file() for name in files(row["body"]))


def restore(folder, row):
    """Check the files before anything of the active version changes."""
    body = row["body"]
    if not available(folder, row) or not body.get("edit"):
        raise Problem("Die Dateien dieser Fassung sind nicht mehr vorhanden.")
    job = body["job"]
    for name, known in (
        (job.get("export") or job.get("base", "clip.mp4"), job["fingerprint"]),
        (job.get("base", "clip.mp4"), job["base_hash"]),
    ):
        with (folder / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != known:
                raise Problem(
                    "Die Datei dieser Fassung wurde verändert und lässt sich nicht übernehmen."
                )
    temp = folder / "captions.tmp"
    temp.write_text(body["captions"], encoding="utf-8")
    temp.replace(folder / "captions.ass")
    rework.store(folder, body["edit"])
    # Fields that only exist in the newer version must not survive the step back.
    return {k: job.get(k) for k in FIELDS if k in job or k in RENDERED}
