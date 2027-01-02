"""The one persistent store of the studio: SQLite, versioned and backed up.

Orders, settings and profiles are documents. Everything that has to survive a
crash exactly once (external writes, cost bookings, approvals, revisions) has its
own table with constraints, so a second worker cannot repeat it.
"""

import hashlib
import json
import re
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from statistics import median

from .accounts import Problem

NAME = "studio.sqlite3"
VERSION = 1
EMPTY = {"jobs": [], "campaigns": [], "totals": None, "channel": None}

TABLES = """
create table meta(key text primary key, value text not null);
create table docs(key text primary key, body text not null);
create table jobs(id text primary key, body text not null);
create table sources(
  id text primary key, sha text, name text not null default '', bytes integer, duration real,
  path text, kept_until real, created real not null);
create unique index source_sha on sources(sha) where sha is not null;
create table transcripts(job text primary key, source text, body text not null, created real not null);
create table revisions(
  id text primary key, job text not null, number integer not null, reason text not null,
  parent text, fingerprint text not null, body text not null, created real not null,
  unique(job, number));
create table profiles(id text primary key, campaign text not null, body text not null, created real not null);
create table approvals(
  id text primary key, job text not null, key text not null, body text not null,
  status text not null, created real not null, closed real);
create table actions(
  id text primary key, kind text not null, job text not null, revision text, approval text,
  dedupe text not null, target text not null, status text not null, request text not null,
  receipt text, created real not null, updated real not null);
create unique index one_open_action on actions(dedupe)
  where status in ('intent', 'sent', 'unclear', 'confirmed');
create table steps(
  id text primary key, job text not null, kind text not null, status text not null,
  started real not null, finished real, error_class text, detail text not null default '');
create index step_kind on steps(kind, status);
create table charges(
  id text primary key, job text, batch text, campaign text, task text not null, provider text not null,
  model text not null, prices text not null, period text not null, status text not null,
  reserved integer not null check(reserved >= 0), actual integer check(actual >= 0),
  usage text, response text, attempt integer not null default 1, note text not null default '',
  created real not null, settled real);
create index charge_period on charges(period, status);
create unique index one_response on charges(provider, response) where response is not null;
create table answers(key text primary key, body text not null, charge text, created real not null);
"""
# Later versions append a script here. Each one runs once, in order, after a backup.
STEPS = {1: TABLES}
OPEN = ("intent", "sent", "unclear")
REVISION = re.compile(r"[a-f0-9]{8}-v\d{1,4}")


def dump(value):
    return json.dumps(value, ensure_ascii=False)


def checksum(value):
    """Reproducible over restarts and dictionary order."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def full(exc):
    text = str(exc).casefold()
    return "full" in text or "disk i/o" in text


class Store:
    def __init__(self, root):
        self.root = root
        self.path = root / NAME
        self.lock = threading.RLock()
        self.depth = 0
        self.known = {}
        self.notice = ""
        fresh = not self.path.exists()
        self.db = sqlite3.connect(
            self.path, timeout=15, isolation_level=None, check_same_thread=False
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma synchronous=full")
        try:
            self.upgrade(fresh)
            self.adopt()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        with self.lock:
            self.db.close()

    # --- schema ---------------------------------------------------------------

    def upgrade(self, fresh):
        try:
            current = self.db.execute("pragma user_version").fetchone()[0]
        except sqlite3.DatabaseError:
            raise Problem(
                "Die Studio-Datenbank ist beschädigt. Sicherung im Ordner „sicherungen“ wiederherstellen."
            ) from None
        if current > VERSION:
            raise Problem(
                "Die Studio-Datenbank stammt aus einer neueren Version. Bitte das Studio aktualisieren."
            )
        if current and current < VERSION:
            self.backup(f"vor-version-{VERSION}")
        for number in range(current + 1, VERSION + 1):
            # executescript would commit on its own, so run the statements one by one.
            with self.transaction():
                for statement in STEPS[number].split(";\n"):
                    if statement.strip():
                        self.db.execute(statement)
                self.db.execute(f"pragma user_version={number}")

    def backup(self, label):
        folder = self.root / "sicherungen"
        folder.mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        target = folder / f"studio-{stamp}-{label}.sqlite3"
        copy = sqlite3.connect(target)
        try:
            with self.lock:
                self.db.backup(copy)
        finally:
            copy.close()
        return target

    def adopt(self):
        """Take over state.json once. The original stays byte for byte in the backup folder."""
        legacy = self.root / "state.json"
        if not legacy.exists():
            return
        raw = legacy.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        known = self.meta("legacy")
        if known is None and not self.db.execute("select 1 from jobs").fetchone():
            try:
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
                    raise ValueError
            except ValueError:
                raise Problem(
                    "state.json ist nicht lesbar. Nichts wurde verändert. Datei prüfen oder eine Sicherung einsetzen."
                ) from None
            folder = self.root / "sicherungen"
            folder.mkdir(exist_ok=True)
            copy = folder / f"state-{sha[:12]}.json"
            if not copy.exists() or copy.read_bytes() != raw:
                temp = copy.with_suffix(".tmp")
                temp.write_bytes(raw)
                temp.replace(copy)
            seen, jobs = set(), []
            for job in data["jobs"]:
                if job["id"] not in seen:
                    seen.add(job["id"])
                    jobs.append(job)
            data["jobs"] = jobs
            with self.transaction():
                self.write({**EMPTY, **data})
                for job in jobs:
                    self.evidence(job)
                self.set_meta("legacy", sha)
        elif known != sha:
            self.notice = (
                "Eine ältere Studio-Version hat state.json neu angelegt. Diese Datei wird nicht übernommen. "
                "Geführt wird der Bestand aus studio.sqlite3."
            )
            return
        # A crash before this line repeats only the renaming.
        legacy.replace(self.root / "state.json.uebernommen")

    def evidence(self, job):
        """Uploads of earlier versions keep their protection against a second upload."""
        now = time.time()
        rows = []
        if job.get("video"):
            rows.append(("upload", "confirmed", {"video": job["video"]}))
        elif job.get("phase") in ("uploading", "uncertain"):
            rows.append(("upload", "unclear", None))
        if job.get("receipt"):
            rows.append(("submit", "confirmed", {"receipt": job["receipt"]}))
        for kind, status, receipt in rows:
            # Earlier versions allowed the same file once per visibility. Conflicts stay visible as notes.
            dedupe = (
                upload_key(job.get("owner"), job.get("requested"), job.get("fingerprint") or job["id"])
                if kind == "upload"
                else "submit|" + job["key"]
            )  # fmt: skip
            with suppress(sqlite3.IntegrityError):
                self.db.execute(
                    "insert into actions values(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, kind, job["id"], None, None, dedupe, job.get("owner") or "", status,
                     dump({"title": job.get("title"), "imported": True}), dump(receipt) if receipt else None,
                     job.get("sent") or now, now),
                )  # fmt: skip

    @contextmanager
    def transaction(self):
        with self.lock:
            if self.depth:
                yield self.db
                return
            self.db.execute("begin immediate")
            self.depth = 1
            known = dict(self.known)
            try:
                yield self.db
            except BaseException:
                self.known = known
                with suppress(sqlite3.Error):
                    self.db.execute("rollback")
                raise
            else:
                try:
                    self.db.execute("commit")
                except sqlite3.Error:
                    self.known = known
                    with suppress(sqlite3.Error):
                        self.db.execute("rollback")
                    raise
            finally:
                self.depth = 0

    def rows(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args)]

    def one(self, sql, *args):
        return next(iter(self.rows(sql, *args)), None)

    def meta(self, key):
        row = self.one("select value from meta where key=?", key)
        return row["value"] if row else None

    def set_meta(self, key, value):
        self.db.execute("insert or replace into meta values(?,?)", (key, value))

    # --- documents ------------------------------------------------------------

    def read(self):
        data = dict(EMPTY, jobs=[])
        with self.lock:
            order = []
            for row in self.db.execute("select key, body from docs"):
                self.known["docs", row["key"]] = row["body"]
                if row["key"] == "order":
                    order = json.loads(row["body"])
                else:
                    data[row["key"]] = json.loads(row["body"])
            jobs = {}
            for row in self.db.execute("select id, body from jobs"):
                self.known["jobs", row["id"]] = row["body"]
                jobs[row["id"]] = json.loads(row["body"])
        data["jobs"] = [jobs.pop(i) for i in order if i in jobs] + list(jobs.values())
        return data

    def write(self, data):
        """Store only what changed. Jobs and settings are always consistent with each other."""
        wanted = {
            ("docs", k): dump(v)
            for k, v in data.items()
            if k != "jobs" and k != "order"
        }
        wanted["docs", "order"] = dump([j["id"] for j in data["jobs"]])
        wanted.update({("jobs", j["id"]): dump(j) for j in data["jobs"]})
        with self.transaction():
            for (table, key), body in wanted.items():
                if self.known.get((table, key)) != body:
                    column = "key" if table == "docs" else "id"
                    self.db.execute(
                        f"insert into {table} values(?,?) on conflict({column}) do update set body=excluded.body",
                        (key, body),
                    )
            for table, key in [k for k in self.known if k not in wanted]:
                column = "key" if table == "docs" else "id"
                self.db.execute(f"delete from {table} where {column}=?", (key,))
            self.known = wanted

    # --- sources and transcripts ----------------------------------------------

    def source(self, sha, name, size, duration=None):
        with self.transaction():
            row = self.one("select * from sources where sha=?", sha)
            if row:
                return row["id"]
            uid = uuid.uuid4().hex
            self.db.execute(
                "insert into sources(id,sha,name,bytes,duration,created) values(?,?,?,?,?,?)",
                (uid, sha, name[:200], size, duration, time.time()),
            )
            return uid

    def keep(self, uid, path, until):
        with self.transaction():
            self.db.execute(
                "update sources set path=?, kept_until=? where id=?",
                (str(path) if path else None, until, uid),
            )

    def transcript(self, job, words=None, source=None, renew=False):
        """The original recognition. Corrections never change it, only a new recognition does."""
        if words is not None:
            with self.transaction():
                self.db.execute(
                    f"insert or {'replace' if renew else 'ignore'} into transcripts values(?,?,?,?)",
                    (job, source, dump(words), time.time()),
                )
        row = self.one("select body from transcripts where job=?", job)
        return json.loads(row["body"]) if row else None

    # --- revisions ------------------------------------------------------------

    def revise(self, job, reason, body):
        with self.transaction():
            last = self.one(
                "select id, number from revisions where job=? order by number desc limit 1", job["id"]
            )  # fmt: skip
            number = last["number"] + 1 if last else 1
            uid = f"{job['id'][:8]}-v{number}"
            self.db.execute(
                "insert into revisions values(?,?,?,?,?,?,?,?)",
                (uid, job["id"], number, reason, job.get("revision_id"), job["fingerprint"], dump(body), time.time()),
            )  # fmt: skip
            return uid

    def revisions(self, job):
        rows = self.rows("select * from revisions where job=? order by number", job)
        return [dict(r, body=json.loads(r["body"])) for r in rows]

    def forget(self, job):
        """Private content goes with the clip. Costs and external evidence stay."""
        with self.transaction():
            for table in ("revisions", "transcripts"):
                self.db.execute(f"delete from {table} where job=?", (job,))

    # --- external writes ------------------------------------------------------

    def intend(self, kind, job, dedupe, target, request, approval=None):
        """Record the intention before anything leaves this computer. Refuses a second one."""
        uid, now = uuid.uuid4().hex, time.time()
        with self.transaction():
            try:
                self.db.execute(
                    "insert into actions values(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (uid, kind, job["id"], job.get("revision_id"), approval, dedupe, target, "intent",
                     dump(request), None, now, now),
                )  # fmt: skip
            except sqlite3.IntegrityError:
                raise Problem(
                    "Diese Aktion wurde bereits ausgeführt oder ihr Ergebnis ist noch unklar."
                ) from None
        return uid

    def settle_action(self, uid, status, receipt=None):
        with self.transaction():
            self.db.execute(
                "update actions set status=?, receipt=coalesce(?,receipt), updated=? where id=?",
                (status, dump(receipt) if receipt else None, time.time(), uid),
            )

    def close_actions(self, job, kind, status, receipt=None):
        """Settle every open attempt of one clip, for example after a comparison."""
        for row in self.rows(
            f"select id from actions where job=? and kind=? and status in ({','.join('?' * len(OPEN))})",
            job, kind, *OPEN,
        ):  # fmt: skip
            self.settle_action(row["id"], status, receipt)

    def actions(self, job=None):
        where, args = ("where job=?", (job,)) if job else ("", ())
        return [
            dict(r, request=json.loads(r["request"]), receipt=json.loads(r["receipt"]) if r["receipt"] else None)
            for r in self.rows(f"select * from actions {where} order by created", *args)
        ]  # fmt: skip

    def approve(self, job, key, body):
        uid = uuid.uuid4().hex
        with self.transaction():
            self.revoke(job)
            self.db.execute(
                "insert into approvals values(?,?,?,?,?,?,?)",
                (uid, job, key, dump(body), "active", time.time(), None),
            )
        return uid

    def revoke(self, job, status="revoked"):
        with self.transaction():
            self.db.execute(
                "update approvals set status=?, closed=? where job=? and status='active'",
                (status, time.time(), job),
            )

    # --- steps ----------------------------------------------------------------

    def begin(self, job, kind, detail=""):
        uid = uuid.uuid4().hex
        with self.transaction():
            self.db.execute(
                "insert into steps(id,job,kind,status,started,detail) values(?,?,?,?,?,?)",
                (uid, job, kind, "running", time.time(), detail),
            )
        return uid

    def finish(self, uid, status, error_class=None, detail=""):
        with self.transaction():
            self.db.execute(
                "update steps set status=?, finished=?, error_class=?, detail=case when ?='' then detail else ? end where id=?",
                (status, time.time(), error_class, detail, detail[:400], uid),
            )

    def typical(self, kind):
        """Median of the last finished runs. None without own measurements."""
        rows = self.rows(
            "select finished-started as s from steps where kind=? and status='done' order by started desc limit 15", kind
        )  # fmt: skip
        return median(r["s"] for r in rows) if rows else None

    def steps(self, job):
        return self.rows("select * from steps where job=? order by started", job)

    def interrupted(self):
        """Nothing runs right after the start, so open entries belong to a dead process."""
        with self.transaction():
            self.db.execute(
                "update steps set status='interrupted', finished=?, error_class='interrupted' where status='running'",
                (time.time(),),
            )
            self.db.execute(
                "update actions set status='unclear', updated=? where status in ('intent','sent')", (time.time(),)
            )  # fmt: skip
            # The request may have reached the provider. Its amount stays blocked until clarified.
            self.db.execute(
                "update charges set status='unclear', note='Studio wurde während der Anfrage beendet.' where status='reserved'"
            )


def upload_key(channel, visibility, fingerprint):
    return f"upload|{channel}|{visibility}|{fingerprint}"


def backups(root):
    folder = root / "sicherungen"
    return sorted(folder.glob("studio-*.sqlite3")) if folder.is_dir() else []


def restore(root, source):
    """Put a backup in place of the current database. The current one is kept next to it."""
    check = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    try:
        good = check.execute("pragma integrity_check").fetchone()[0] == "ok"
        good = (
            good and 0 < check.execute("pragma user_version").fetchone()[0] <= VERSION
        )
    except sqlite3.DatabaseError:
        good = False
    finally:
        check.close()
    if not good:
        raise Problem("Diese Datei ist keine lesbare Studio-Sicherung.")
    target = root / NAME
    if target.exists():
        folder = root / "sicherungen"
        folder.mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        target.replace(folder / f"studio-{stamp}-ersetzt.sqlite3")
    temp = target.with_suffix(".tmp")
    shutil.copyfile(source, temp)
    temp.replace(target)


@contextmanager
def single(root):
    """Two studios on one database would contradict each other."""
    root.mkdir(parents=True, exist_ok=True)
    stream = (root / "studio.lock").open("a+b")
    try:
        try:
            try:
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except ImportError:
                import fcntl

                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Problem(
                "Das Studio läuft bereits. Das vorhandene Fenster verwenden."
            ) from None
        yield
    finally:
        stream.close()
