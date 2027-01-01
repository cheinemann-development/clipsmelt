"""Persistence, migration, sources and external intentions. No media, no network."""

import io
import json
import sqlite3
import time

import pytest

from . import accounts, briefing, sources, store
from .accounts import Problem
from .app import Action, Studio, new_job
from .test_vision import clip, release  # noqa: F401 - shared fixture

LOCAL = {"id": "local", "name": "Lokal"}


def legacy(root, **extra):
    base = {
        "campaign": {"id": "cmp", "name": "K"},
        "demo": False,
        "low": 4,
        "high": 6,
        "created": 1,
        "title": "T",
    }
    jobs = [
        dict(base, id="a" * 32, key="k1", phase="uploaded", video="video000001", owner="ch", requested="public", sent=5, fingerprint="f1"),
        dict(base, id="b" * 32, key="k2", phase="uploading", owner="ch", requested="public", sent=6, fingerprint="f2"),
        dict(base, id="c" * 32, key="k3", phase="submitted", video="video000003", receipt="sub_1", removed=True, owner="ch", sent=7),
        dict(base, id="d" * 32, key="k4", phase="preview", directory=str(root / "anderswo"), fingerprint="f4"),
    ]  # fmt: skip
    data = {
        "jobs": jobs + [jobs[0]],
        "campaigns": [],
        "totals": None,
        "channel": {"id": "ch"},
        "profiles": {
            "cmp": {"version": "v", "rules": briefing.DEFAULT.model_dump(), "logo": ""}
        },
        "video_folder": "D:\\Clips",
        **extra,
    }
    (root / "state.json").write_text(json.dumps(data), "utf-8")
    return data


def test_empty_start_and_second_start(tmp_path):
    first = Studio(tmp_path)
    assert first.data["jobs"] == []
    first.save(first.data, model="m")
    assert Studio(tmp_path).data["model"] == "m"
    assert not (tmp_path / "sicherungen").exists()


def test_legacy_state_is_taken_over_once(tmp_path):
    data = legacy(tmp_path)
    raw = (tmp_path / "state.json").read_bytes()
    studio = Studio(tmp_path)
    assert [j["id"][0] for j in studio.data["jobs"]] == ["a", "b", "c", "d"], (
        "no duplicates, same order"
    )
    assert studio.data["jobs"][1]["phase"] == "uncertain"
    assert (
        studio.data["jobs"][2]["removed"]
        and studio.data["jobs"][3]["directory"] == data["jobs"][3]["directory"]
    )
    assert (
        studio.data["profiles"] == data["profiles"]
        and studio.data["video_folder"] == "D:\\Clips"
    )
    backup = next((tmp_path / "sicherungen").glob("state-*.json"))
    assert backup.read_bytes() == raw and not (tmp_path / "state.json").exists()
    actions = {(a["job"][0], a["kind"]): a["status"] for a in studio.store.actions()}
    assert actions == {
        ("a", "upload"): "confirmed",
        ("b", "upload"): "unclear",
        ("c", "upload"): "confirmed",
        ("c", "submit"): "confirmed",
    }
    # A second start changes nothing. A new state.json of an old version is reported, not merged.
    again = Studio(tmp_path)
    assert len(again.data["jobs"]) == 4 and len(again.store.actions()) == 4
    legacy(tmp_path, model="alt")
    third = Studio(tmp_path)
    assert (
        "ältere Studio-Version" in third.state()["notice"]
        and third.data.get("model") != "alt"
    )


def test_interrupted_migration_starts_over(tmp_path, monkeypatch):
    legacy(tmp_path)
    real = store.Store.evidence

    def crash(self, job):
        raise KeyboardInterrupt

    monkeypatch.setattr(store.Store, "evidence", crash)
    with pytest.raises(KeyboardInterrupt):
        Studio(tmp_path)
    assert (tmp_path / "state.json").exists()
    monkeypatch.setattr(store.Store, "evidence", real)
    assert len(Studio(tmp_path).data["jobs"]) == 4


def test_crash_between_import_and_renaming(tmp_path, monkeypatch):
    legacy(tmp_path)
    path = type(tmp_path)
    real = path.replace

    def crash(self, target):
        if self.name == "state.json":
            raise KeyboardInterrupt
        return real(self, target)

    monkeypatch.setattr(path, "replace", crash)
    with pytest.raises(KeyboardInterrupt):
        Studio(tmp_path)
    monkeypatch.setattr(path, "replace", real)
    studio = Studio(tmp_path)
    assert len(studio.data["jobs"]) == 4 and not studio.store.notice


def test_unreadable_files_are_not_overwritten(tmp_path):
    (tmp_path / "state.json").write_text("{kaputt")
    with pytest.raises(Problem, match="nicht lesbar"):
        Studio(tmp_path)
    assert (tmp_path / "state.json").read_text() == "{kaputt"
    other = tmp_path / "neu"
    other.mkdir()
    db = sqlite3.connect(other / store.NAME)
    db.execute("pragma user_version=99")
    db.close()
    with pytest.raises(Problem, match="neueren Version"):
        Studio(other)


def test_backup_and_restore(tmp_path):
    studio = Studio(tmp_path)
    studio.save(studio.data, model="vorher")
    backup = studio.store.backup("test")
    studio.save(studio.data, model="nachher")
    studio.store.close()
    with pytest.raises(Problem, match="keine lesbare"):
        bad = tmp_path / "bad.sqlite3"
        bad.write_bytes(b"x" * 5000)
        store.restore(tmp_path, bad)
    store.restore(tmp_path, backup)
    assert Studio(tmp_path).data["model"] == "vorher"
    assert any("ersetzt" in p.name for p in store.backups(tmp_path))


def test_failed_write_rolls_back(tmp_path):
    studio = Studio(tmp_path)
    studio.save(studio.data, model="a")
    with pytest.raises(TypeError):
        studio.save(studio.data, broken=object())
    studio.data.pop("broken")
    studio.save(studio.data, model="b")
    assert Studio(tmp_path).data["model"] == "b"


def test_only_one_studio(tmp_path):
    with store.single(tmp_path):
        with pytest.raises(Problem, match="läuft bereits"), store.single(tmp_path):
            pass
    with store.single(tmp_path):
        pass


def test_source_is_compared_by_checksum(tmp_path):
    studio = Studio(tmp_path)
    job = new_job(LOCAL)
    folder = studio.allocate(job)
    sha, size = sources.copy(io.BytesIO(b"original"), folder / "source.mp4")
    studio.register_source(job, sha, "Folge.mp4", size)
    job.update(phase="rendering")
    studio.save(studio.data, jobs=[job])
    (folder / "source.mp4").unlink()
    # After the restart the interface asks for exactly this file.
    again = Studio(tmp_path)
    job = again.data["jobs"][0]
    assert (
        job["phase"] == "failed"
        and job["wants"]["name"] == "Folge.mp4"
        and "Folge.mp4" in job["error"]
    )
    assert any(
        t["title"] == "Originaldatei wird gebraucht" for t in again.state()["tasks"]
    )
    with pytest.raises(Problem, match="nicht die ursprüngliche"):
        again.relink(job, io.BytesIO(b"andere!!"))
    assert not list(folder.glob("source*"))
    again.relink(job, io.BytesIO(b"original"))
    assert (
        job["phase"] == "waiting"
        and (folder / "source.mp4").read_bytes() == b"original"
        and not job["wants"]
    )
    assert again.storage(time.time())["total"] == size
    # The copy expires once nothing needs it any more.
    job["phase"] = "preview"
    step = again.next_step(time.time() + 2 * 86400)
    step[0](*step[1:])
    assert (
        not (folder / "source.mp4").exists() and not again.storage(time.time())["kept"]
    )


def test_storage_problems_have_their_own_message(tmp_path, monkeypatch):
    studio = Studio(tmp_path)
    job = new_job(LOCAL)
    job["directory"] = str(tmp_path / "abgezogen")
    studio.register_source(job, "a" * 64, "Folge.mp4", 8)
    studio.save(studio.data, jobs=[job])
    with pytest.raises(Problem, match="Laufwerk"):
        studio.relink(job, io.BytesIO(b"x"))
    (tmp_path / "abgezogen").mkdir()
    monkeypatch.setattr(
        sources.shutil, "disk_usage", lambda _: type("U", (), {"free": 1})
    )
    with pytest.raises(Problem, match="voll"):
        studio.relink(job, io.BytesIO(b"original"))
    import errno

    assert "voll" in studio.message(
        OSError(errno.ENOSPC, "x")
    ) and "Laufwerk" in studio.message(OSError(errno.ENOENT, "x"))
    assert "voll" in studio.message(
        sqlite3.OperationalError("database or disk is full")
    )


def test_intention_exists_before_the_upload(release, monkeypatch):  # noqa: F811
    studio, jobs, upload, plan = release
    seen = []

    def check(*_args, **_kw):
        # Another connection sees the durable intention while the request is running.
        db = sqlite3.connect(studio.store.path)
        seen.append(db.execute("select status from actions").fetchone()[0])
        seen.append(
            json.loads(
                db.execute(
                    "select body from jobs where id=?", (jobs[0]["id"],)
                ).fetchone()[0]
            )["phase"]
        )
        db.close()
        return "video000001"

    upload.side_effect = check
    studio.action(plan)
    studio.tick(time.time() + 1)
    assert seen == ["intent", "uploading"]
    action = studio.store.actions(jobs[0]["id"])[0]
    assert (
        action["status"] == "confirmed"
        and action["receipt"] == {"video": "video000001"}
        and action["approval"]
    )
    assert (
        studio.store.one("select status from approvals where id=?", action["approval"])[
            "status"
        ]
        == "used"
    )


def test_second_worker_cannot_repeat(release):  # noqa: F811
    studio, jobs, upload, _ = release
    job = jobs[0]
    a = Action(
        action="upload",
        job=job["id"],
        approved=True,
        visibility="public",
        title=job["title"],
        description="Werbung",
        channel="channel",
        fingerprint=job["fingerprint"],
    )
    studio.publish(job, a)
    # A stale copy of the job, as a parallel worker would hold it.
    job.update(phase="preview", video=None, requested=None)
    with pytest.raises(Problem, match="bereits ausgeführt"):
        studio.publish(job, a)
    assert upload.call_count == 1


def test_unlocking_allows_one_new_attempt(release, monkeypatch):  # noqa: F811
    studio, jobs, upload, _ = release
    job = jobs[0]
    a = Action(
        action="upload",
        job=job["id"],
        approved=True,
        visibility="public",
        title=job["title"],
        description="Werbung",
        channel="channel",
        fingerprint=job["fingerprint"],
    )
    upload.side_effect = [ConnectionError(), "video000002"]
    monkeypatch.setattr(accounts, "find_uploads", lambda *_: [])
    with pytest.raises(ConnectionError):
        studio.publish(job, a)
    assert studio.store.actions(job["id"])[0]["status"] == "unclear"
    studio.save(job, sent=time.time() - 3600)
    studio.confirm_absent(job)
    studio.publish(job, a)
    assert [x["status"] for x in studio.store.actions(job["id"])] == [
        "absent",
        "confirmed",
    ]


@pytest.mark.parametrize(
    "change", ["title", "fingerprint", "prefix", "channel", "time", "brief_id"]
)
def test_every_change_invalidates_the_approval(release, change):  # noqa: F811
    studio, jobs, upload, plan = release
    studio.action(plan)
    job = jobs[0]
    if change == "channel":
        studio.data["channel"] = {"id": "anderer"}
    elif change == "time":
        job["release"]["at"] -= 60
    else:
        job[change] = "anders"
    studio.run_release(job)
    assert job["release"]["status"] == "held"
    upload.assert_not_called()


def test_stop_per_campaign_holds_planned_work(release):  # noqa: F811
    studio, jobs, upload, plan = release
    studio.action(plan)
    studio.quick("stop", "cmp", {"on": True})
    assert not studio.tick(time.time() + 1)
    with pytest.raises(Problem, match="angehalten"):
        studio.unpaused(jobs[0])
    studio.quick("stop", "cmp", {"on": False})
    assert studio.tick(time.time() + 1) and upload.call_count == 1


def test_expired_campaign_and_closed_rights(release, monkeypatch):  # noqa: F811
    studio, jobs, upload, _ = release

    async def gone(_job):
        raise Problem("Kampagne geändert oder inaktiv.")

    monkeypatch.setattr(studio, "current", gone)
    a = Action(
        action="upload",
        job=jobs[0]["id"],
        approved=True,
        visibility="public",
        title=jobs[0]["title"],
        description="Werbung",
        channel="channel",
        fingerprint=jobs[0]["fingerprint"],
    )
    with pytest.raises(Problem, match="inaktiv"):
        studio.publish(jobs[0], a)
    upload.assert_not_called()


def test_same_passage_rendered_again_is_a_duplicate(release):  # noqa: F811
    studio, jobs, *_ = release
    for job, span in zip(jobs, ([10, 40], [11, 40], [25, 60]), strict=True):
        job.update(source_sha="s", range=span, text="")
    jobs[0].update(video="video000001", requested="public", phase="uploaded")
    studio.refresh_findings(jobs[1])
    studio.refresh_findings(jobs[2])
    same = next(f for f in jobs[1]["findings"] if f["kind"] == "similar")
    near = [f for f in jobs[2]["findings"] if f["kind"] == "similar"]
    assert same["level"] == "block" and not near
    jobs[2]["range"] = [22, 50]
    studio.refresh_findings(jobs[2])
    item = next(f for f in jobs[2]["findings"] if f["kind"] == "similar")
    with pytest.raises(Problem, match="begründen"):
        studio.quick("seen", jobs[2]["id"], {"finding": item["id"]})
    studio.quick(
        "seen",
        jobs[2]["id"],
        {"finding": item["id"], "reason": "Anderer Schwerpunkt der Aussage"},
    )
    assert "Schwerpunkt" in jobs[2]["events"][-1]["text"]


def test_rule_mode_only_rehearses(release, monkeypatch):  # noqa: F811
    from .test_vision import RULE, automatic

    studio, jobs, upload, _ = release
    automatic(studio, jobs, monkeypatch)
    studio.save(
        jobs[2],
        phase="submitted",
        video="old",
        owner="channel",
        requested="public",
        sent=1,
        decision={"state": "accepted"},
    )
    studio.quick("policy", "cmp", RULE)
    studio.tick()
    studio.tick()
    assert all(not j.get("release") and j["rehearsal"]["at"] for j in jobs[:2])
    for job in jobs[:2]:
        studio.quick("release_hold", job["id"], {})
    studio.action(Action(action="rehearse", data={"campaign": "cmp"}))
    rows = studio.data["rehearsals"]["cmp"]["rows"]
    days = {time.strftime("%j", time.localtime(r["at"])) for r in rows}
    assert len(rows) == 2 and len(days) == 2
    upload.assert_not_called()


def test_times_over_the_clock_change(release, monkeypatch):  # noqa: F811
    studio, *_ = release
    monkeypatch.setenv("TZ", "Europe/Berlin")
    if not hasattr(time, "tzset"):
        pytest.skip("Zeitzone lässt sich hier nicht umstellen")
    time.tzset()
    try:
        policy = {
            "channel": "x",
            "visibility": "public",
            "gap": 60,
            "daily": 1,
            "start_hour": 9,
            "end_hour": 21,
        }
        evening = time.mktime((2027, 3, 27, 22, 0, 0, 0, 0, -1))
        at = studio.slot(policy, evening)
        assert time.strftime("%d %H:%M", time.localtime(at)) == "28 09:00"
        assert at - evening == 10 * 3600, "one hour is missing in this night"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_manual_campaign(tmp_path):
    studio = Studio(tmp_path)
    with pytest.raises(Problem, match="https"):
        studio.quick("campaign", "", {"name": "Test", "url": "javascript:alert(1)"})
    studio.quick(
        "campaign",
        "",
        {
            "name": "Eigene Liste",
            "url": "https://example.com/a",
            "membership": "available",
            "rate": 150,
        },
    )
    target = studio.data["campaigns"][0]
    job = new_job(target)
    assert briefing.manual(job, None), "never submitted automatically"
    assert not studio.unchecked(job)
    target["checked"] = 0
    assert "heute prüfen" in studio.unchecked(job)
    row = studio.state()["fits"][0]
    assert any("noch nicht beigetreten" in c["text"] for c in row["checks"])


def test_pause_and_cancel_before_the_next_step(tmp_path):
    from .work import Stop

    studio = Studio(tmp_path)
    studio.quick("halt", "", {"on": True})
    with pytest.raises(Stop) as stop:
        studio.checkpoint()
    assert stop.value.pause
    job = dict(new_job(LOCAL), phase="waiting")
    studio.save(studio.data, jobs=[job])
    assert studio.next_step(0) is None
    studio.quick("halt", "", {"on": False})
    studio.running = job["id"]
    studio.quick("cancel", job["id"], {})
    with pytest.raises(Stop) as stop:
        studio.checkpoint()
    assert not stop.value.pause


def test_state_shows_only_listed_fields(tmp_path):
    studio = Studio(tmp_path)
    studio.save(studio.data, keys={"openai": {"set": True}}, intern="nicht zeigen")
    text = json.dumps(studio.state(), default=str)
    assert "nicht zeigen" not in text and "intern" not in studio.state()
