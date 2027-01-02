"""Run the search over a recording: requests, packets, rounds, budget and the stored report.

The rules live in search.py and cutlist.py. This part talks to the chosen model, keeps
the spending limit, and writes down what happened before anything can stop the run.
"""

import json
import time
import uuid
from collections import deque

import httpx

from . import costs, cutlist, editorial, media, polish, providers, search, transcripts
from .accounts import Problem
from .ai import THINKING

LOCAL_PACKET, LOCAL_BYTES = 4, 24_000


class Trouble(Problem):
    """A failed request with its class. Budget, consent and disturbances end the requests."""

    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


class Selection:
    # --- one request ------------------------------------------------------------

    def consult(self, job, task, system, payload, schema, *, limit, timeout=600):
        """One validated answer of the model chosen for this task, kept for a continued run."""
        try:
            engine = self.ai.engine(task, job)
            self.checkpoint(job)
            if not isinstance(engine, str):
                raw, used = engine.complete(system, payload, schema, limit)
                return schema.model_validate_json(raw), used
            # Without a fixed local model only the same order may reuse an answer.
            scope = "" if engine else job.get("batch") or job["id"]
            shape = json.dumps(providers.strict_schema(schema))
            key = self.ai.key(
                "local", task, engine, scope, system, payload, shape, limit, job.get("brief_id")
            )  # fmt: skip
            hit = self.ai.stored(key)
            self.ai.count(job, task, hit is not None)
            if hit is not None:
                known = json.loads(hit)
                return schema.model_validate(known["value"]), known["model"]
            raw, used = editorial.inference(
                system, payload, engine, limit=limit, schema=schema, read_timeout=timeout
            )  # fmt: skip
            value = schema.model_validate(editorial.parse_object(raw))
            self.ai.remember(
                key, json.dumps({"value": value.model_dump(), "model": used})
            )
            return value, used
        except httpx.TimeoutException:
            raise Trouble("timeout", "Das Modell antwortet zu langsam.") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise Trouble(
                "provider",
                "Lokale KI nicht erreichbar. Magnitude starten oder unter KI & Kosten einen Anbieter wählen.",
            ) from None
        except Problem as exc:
            raise Trouble(search.trouble(exc), str(exc)) from None
        except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):  # fmt: skip
            raise Trouble(
                "invalid", "Die KI-Antwort passt nicht zum vereinbarten Format."
            ) from None

    # --- second recognition of the sound ------------------------------------------

    def second_hearing(self, job, folder, words, spans, recording=False):
        """Optional cloud recognition of the given passages. Times stay local."""
        if (
            not self.ai.external("transcribe")
            or not job.get("use_ai")
            or job["demo"]
            or job.get("profile") == "rap"
            or (folder / "captions.srt").exists()
        ):
            return words
        replaced, changed, warning, sent = {}, 0, "", 0.0
        used = set()
        with self.step(job, "listen"):
            for start, end in sorted(spans):
                at = start
                while at < end and not warning:
                    stop = min(at + 600, end)
                    part = [
                        w
                        for w in words
                        if at <= (w["s"] + w["e"]) / 2 < stop and id(w) not in used
                    ]
                    used |= {id(w) for w in part}
                    if part:
                        self.progress("Cloud · Ton ein zweites Mal erkennen")
                        try:
                            audio = media.sound_clip(folder / "source.mp4", at, stop)
                            text, _ = self.ai.listen(
                                audio, stop - at, job=job, language=job["language"] or None,
                                terms=polish.terms(job), recording=recording,
                            )  # fmt: skip
                            fresh, n = cutlist.merge_text(part, text)
                            replaced[id(part[0])] = (len(part), fresh)
                            changed += n
                            sent += stop - at
                        except Problem as exc:
                            # Local words stay in place. The person sees why the second pass is missing.
                            warning = str(exc)
                    at = stop
        self.save(
            job,
            hearing={"changed": changed, "warning": warning, "seconds": round(sent), "whole": recording},
        )  # fmt: skip
        result, skip = [], 0
        for word in words:
            if id(word) in replaced:
                skip, fresh = replaced[id(word)]
                result += fresh
            if skip:
                skip -= 1
                continue
            result.append(word)
        return result

    # --- estimate ---------------------------------------------------------------

    def price_search(self, job, parts, sentences, wanted):
        """(expected, upper bound) of topic search and rating in micro-USD, follow-up rounds included."""
        low = high = 0
        system = len(search.TOPICS.encode())
        for part in parts:
            size = system + search._bytes(sentences, part["from"], part["to"]) + 900
            a, b = self.ai.quote("topics", size, search.TOPIC_TOKENS)
            low, high = low + a, high + b
        count = search.target(wanted)
        per = self.packet_size()
        packets = -(-count // per)
        size = len(cutlist.PROMPT.encode()) + per * 4200
        a, b = self.ai.quote("select", size, 400 + per * search.RATING_TOKENS)
        # Later rounds never rate more than as many passages again.
        return low + packets * a, high + 2 * packets * b

    def packet_size(self):
        """Ratings per request, so that the answer fits into the output of the chosen model."""
        if not self.ai.external("select"):
            return LOCAL_PACKET
        model = costs.catalog(self.root).models.get(self.ai.choice("select").model)
        if not model:
            return LOCAL_PACKET
        room = model.max_output - 400 - THINKING
        return max(1, min(20, room // search.RATING_TOKENS))

    # --- report -----------------------------------------------------------------

    def publish_report(self, job, report, **fields):
        """Store the state of the search. The rows live in a file beside the recording."""
        report.update(fields)
        rows = report["rows"]
        report.update(
            rated=sum(r["rated"] for r in rows),
            refused=sum(r["decision"] == "refused" for r in rows),
            unrated=sum(r["decision"] == "unrated" for r in rows),
            chosen=sum(r["decision"] == "chosen" for r in rows),
            at=time.time(),
        )
        usage = self.ai.usage.get(job["id"], {})
        report["requests"] = {t: dict(v) for t, v in usage.items()}
        report["cost"] = self.ai.budget.used(job=job["id"])
        folder = self.folder(job)
        if folder.is_dir():
            temp = folder / "search.tmp"
            temp.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
            temp.replace(folder / "search.json")
        self.save(
            job,
            wanted=report["wanted"],
            search={k: v for k, v in report.items() if k != "rows"},
        )

    def report_of(self, job):
        try:
            return json.loads((self.folder(job) / "search.json").read_text("utf-8"))
        except (OSError, ValueError):
            return None

    def local_report(self, job, clips, transcript, mode):
        """What was decided without a model, in the same form."""
        report = search.empty(transcript.get("wanted") or len(clips), mode)
        rows = [search.row(dict(c, origin="Lokale Vorauswahl" if mode == "auto" else "Schnittliste"), "chosen") for c in clips]  # fmt: skip
        for item in transcript.get("skipped") or []:
            rows.append(search.row(dict(item, origin="Lokale Vorauswahl"), "refused", item.get("code", "surplus"), item["reason"]))  # fmt: skip
        report.update(rows=rows, found=len(rows), coverage=1.0 if mode == "auto" else None, stop="fertig")  # fmt: skip
        report["sentence"] = search.sentence(report)
        self.publish_report(job, report)
        return report

    # --- topics of the whole transcript ---------------------------------------------

    def search_topics(self, job, report, sentences, low, high, rules, windows, keep):
        """Finds of the model per section. `keep`: amount that has to stay for the rating."""
        parts = search.sections(sentences)
        report["sections"]["total"] = len(parts)
        finds, rows, done, failures = [], [], [], 0
        if self.ai.choice("topics").provider == "none":
            report["notes"].append("Themensuche ist ausgeschaltet. Es zählt die lokale Vorauswahl.")  # fmt: skip
            return finds, rows
        meter = transcripts.Meter("Themensuche", len(parts))
        order = parts
        if self.ai.external("topics"):
            prices = [
                self.ai.quote("topics", len(search.TOPICS.encode()) + search._bytes(sentences, p["from"], p["to"]) + 900, search.TOPIC_TOKENS)
                for p in parts
            ]  # fmt: skip
            free = self.ai.budget.free(job) - keep
            mean = max(1, sum(a for a, _ in prices) // max(1, len(prices)))
            # Every request still reserves its own upper bound before it is sent.
            room = max((b for _, b in prices), default=0)
            count = 0 if free < room else min(len(parts), 1 + (free - room) // mean)
            order = search.spread(parts, count)
            if len(order) < len(parts):
                report["notes"].append(
                    f"Das Ausgabenlimit deckt {len(order)} von {len(parts)} Abschnitten der Themensuche."
                )  # fmt: skip
        self.report(meter)
        try:
            with self.step(job, "topics"):
                for n, part in enumerate(order, 1):
                    self.progress(f"Themen suchen · Abschnitt {n}/{len(order)}")
                    try:
                        answer, used = self.consult(
                            job, "topics", search.TOPICS,
                            search.section_payload(part, sentences, low, high, rules),
                            cutlist.Topics, limit=search.TOPIC_TOKENS,
                        )  # fmt: skip
                    except Trouble as exc:
                        failures += 1
                        report["sections"]["failed"] += 1
                        report["notes"].append(f"Themensuche, Abschnitt {n}: {exc}")
                        if exc.code in search.FINAL or failures > search.FAILURES:
                            break
                        continue
                    failures = 0
                    done.append(part)
                    report["model_topics"] = used
                    good, bad = search.found(
                        answer, part, sentences, low, high, windows
                    )
                    finds += good
                    rows += [search.row(b, "refused", b["code"], b["reason"]) for b in bad]  # fmt: skip
                    report["sections"]["done"] = len(done)
                    report["coverage"] = search.covered(sentences, done)
                    meter.advance(n)
                    self.publish_report(job, report, stage="topics", rows=rows)
        finally:
            self.report(None)
        report["sections"]["done"] = len(done)
        report["coverage"] = search.covered(sentences, done)
        report["notes"] = list(dict.fromkeys(report["notes"]))
        return finds, rows

    # --- rating -----------------------------------------------------------------

    def rate(self, job, report, batch, words, sentences, rules, done=None):
        """Ratings of one batch in packets. Returns (given, allowed ids, failures by id, final code)."""
        clips = [cutlist.attach(c, words) for c in batch]
        body, allowed = cutlist.payload(clips, words, rules, sentences)
        cloud = self.ai.external("select")
        size = LOCAL_BYTES
        if cloud:
            model = costs.catalog(self.root).models.get(self.ai.choice("select").model)
            size = int((model.max_input if model else 60_000) * 0.8) - 12_000
        given, failed, failures, final = {}, {}, 0, ""
        # A passage rated before keeps its rating, whatever other passages are asked about now.
        choice, fresh, keys = self.ai.choice("select"), [], {}
        scope = "" if choice.model else job.get("batch") or job["id"]
        shape = json.dumps(providers.strict_schema(cutlist.Ratings))
        for row in body["candidates"]:
            uid = row["id"]
            keys[uid] = self.ai.key(
                "rating", choice.provider, choice.model, scope, cutlist.PROMPT, shape, body["rules"],
                {k: v for k, v in row.items() if k != "id"}, job.get("brief_id"),
            )  # fmt: skip
            hit = self.ai.stored(keys[uid])
            if hit is None:
                fresh.append(row)
                continue
            self.ai.count(job, "select", True)
            known = json.loads(hit)
            report["model"] = known["model"]
            # The id of another passage only meant something in its own packet.
            given[uid] = cutlist.Rating.model_validate(known["value"] | {"id": uid, "duplicate_of": ""})  # fmt: skip
        waiting = deque(
            (p, 0) for p in search.packets(fresh, count=self.packet_size(), size=size)
        )

        def give_up(packet, code, text):
            for row in packet:
                failed[row["id"]] = (code, text)

        while waiting:
            packet, tries = waiting.popleft()
            if final:
                give_up(packet, *final)
                continue
            asked = [r["id"] for r in packet]
            self.progress(
                f"Passagen bewerten · {len(given) + (done or 0)} von {len(batch) + (done or 0)}"
            )
            try:
                answer, used = self.consult(
                    job, "select", cutlist.PROMPT, dict(body, candidates=packet), cutlist.Ratings,
                    limit=400 + search.RATING_TOKENS * len(packet),
                )  # fmt: skip
            except Trouble as exc:
                if exc.code == "invalid" and len(packet) > 1 and tries < 2:
                    # An answer that is too long or broken may work for fewer passages.
                    half = len(packet) // 2
                    waiting.extendleft([(packet[half:], tries + 1), (packet[:half], tries + 1)])  # fmt: skip
                    continue
                failures += 1
                give_up(packet, exc.code, str(exc))
                report["notes"].append(f"Bewertung: {exc}")
                if exc.code in search.FINAL or failures >= search.FAILURES:
                    final = (exc.code, str(exc))
                continue
            failures = 0
            report["model"] = used
            got, missing, notes = search.answers(answer.ratings, asked)
            given.update(got)
            for uid, rating in got.items():
                self.ai.remember(keys[uid], json.dumps({"value": rating.model_dump(), "model": used}))  # fmt: skip
            report["notes"] += notes
            if missing and not tries:
                waiting.appendleft(([r for r in packet if r["id"] in missing], 2))
            elif missing:
                give_up([r for r in packet if r["id"] in missing], "invalid", "Das Modell hat diese Stelle nicht bewertet.")  # fmt: skip
        report["notes"] = list(dict.fromkeys(report["notes"]))
        return given, allowed, failed, final

    def choose_passages(self, job, words, clips, ranker, transcript, info):
        """Automatic selection: search, admission, rating in rounds and a stored explanation."""
        wanted = transcript.get("wanted") or len(clips)
        report = search.empty(wanted, "auto")
        rules = job.get("rules") or {}
        low = job["low"]
        high = max(low, job["high"] - job.get("notice_room", 0.0))
        forbidden = cutlist.forbidden(job.get("exclude", ""), rules.get("banned"))
        windows = media.spans(job, info.duration) or None
        sentences = cutlist.segments(words)
        campaign = bool(rules.get("content") or job["campaign"].get("brief"))
        parts = search.sections(sentences)
        expected, upper = self.price_search(job, parts, sentences, wanted)
        report["estimate"] = [expected, upper]
        # The topic search may not use up what the rating of the first round needs.
        keep = self.price_search(job, [], sentences, wanted)[0]
        finds, refused_rows = self.search_topics(
            job, report, sentences, low, high, rules, windows, keep
        )
        report["sections"]["finds"] = len(finds)
        queue = search.name(search.merge(finds, transcript.get("pool") or clips))
        report["found"] = len(queue) + len(refused_rows)
        refused, waiting = [], deque()
        for clip in queue:
            code, reason = search.admit(clip, low=low, high=high, forbidden=forbidden, windows=windows)  # fmt: skip
            if code:
                refused.append(dict(clip, code=code, reason=reason))
            else:
                waiting.append(clip)
        good, unrated, chosen, left = [], [], [], []
        sent, number, final = set(), len(queue), ""
        room = 2 * report["target"]

        def rows():
            return (
                [search.row(c, "chosen") for c in chosen]
                + [search.row(c, "left", c["code"], c["reason"]) for c in left]
                + [search.row(c, "refused", c["code"], c["reason"]) for c in refused]
                + [search.row(c, "unrated", c["code"], c["reason"]) for c in unrated]
                + refused_rows
            )[: search.ROWS]

        with self.step(job, "evaluate"):
            for turn in range(1, search.ROUNDS + 1):
                batch = []
                size = report["target"] if turn == 1 else max(5, report["target"] // 2)
                if turn > 1:
                    # First complete what only lacks its question or answer, then other subjects.
                    for clip in [c for c in refused if c.get("missing") and not c.get("parent") and not c.get("tried")]:  # fmt: skip
                        clip["tried"] = True
                        wider = search.extended(clip, clip["missing"], sentences, low, high, windows)  # fmt: skip
                        if wider and search.key(wider) not in sent and len(batch) < wanted + 3:  # fmt: skip
                            code, _ = search.admit(wider, low=low, high=high, forbidden=forbidden, windows=windows)  # fmt: skip
                            if not code:
                                number += 1
                                batch.append(dict(wider, uid=f"c{number:02d}"))
                while waiting and len(batch) < size and len(sent) + len(batch) < room:
                    clip = waiting.popleft()
                    if search.key(clip) not in sent:
                        batch.append(clip)
                if not batch:
                    break
                sent |= {search.key(c) for c in batch}
                for clip in batch:
                    clip["round"] = turn
                given, allowed, failed, final = self.rate(
                    job,
                    report,
                    batch,
                    words,
                    sentences,
                    rules,
                    len(good) + len(refused),
                )
                fine, bad, missing = cutlist.judge(
                    [cutlist.attach(c, words) for c in batch], given, allowed,
                    low=low, high=high, forbidden=forbidden, words=words, campaign=campaign,
                )  # fmt: skip
                refused += bad
                for clip in missing:
                    code, reason = failed.get(
                        clip["uid"], ("invalid", "Nicht bewertet.")
                    )
                    unrated.append(dict(clip, code=code, reason=reason))
                for clip in fine:
                    # A corrected border has to pass the same rules as the first one.
                    code, reason = search.admit(clip, low=low, high=high, forbidden=forbidden, windows=windows)  # fmt: skip
                    (refused if code else good).append(dict(clip, code=code, reason=reason) if code else clip)  # fmt: skip
                chosen, left = cutlist.choose(good, wanted)
                report["rounds"] = turn
                self.publish_report(job, report, stage="evaluate", rows=rows())
                if len(chosen) >= wanted or final or len(sent) >= room:
                    break
        if final:
            unrated += [dict(c, code=final[0], reason=final[1]) for c in waiting]
        report["stop"] = final[1] if final else "Genug geeignete Passagen." if len(chosen) >= wanted else "Alle Runden ausgeschöpft."  # fmt: skip
        if unrated and len(chosen) < wanted:
            self.fill(job, report, chosen, unrated, refused, clips, wanted, bool(good or refused and any(c.get("rating") for c in refused)))  # fmt: skip
            unrated = [u for u in unrated if all(u["uid"] != c["uid"] for c in chosen)]
        report["sentence"] = ""
        self.publish_report(job, report, stage="done", rows=rows())
        report["sentence"] = search.sentence(report)
        self.publish_report(job, report)
        if not chosen:
            raise search.NothingFound(
                report["sentence"]
                + " Die Gründe stehen im Schnittplatz. Dort eine Stelle von Hand übernehmen oder mit anderen Grenzen neu suchen."
            )
        rated = [c for c in chosen if c.get("rating")]
        if not rated:
            return chosen, ranker
        name = f"Bewertet mit {report.get('model', 'KI')[:80]}"
        return chosen, name if len(rated) == len(chosen) else name + " · teilweise ohne Bewertung"  # fmt: skip

    def fill(self, job, report, chosen, unrated, refused, clips, wanted, some):
        """The requests stopped early: take local passages, visibly unrated, never refused ones."""
        why = unrated[0]["reason"]
        self.save(job, selection_warning=why)
        # Without a single rating the local selection of the whole batch is the better plan.
        # Finds of the topic search follow, so that nothing already paid for is lost.
        pool = unrated if some else [
            dict(next((u for u in unrated if search.share(u, c) > 0.8), dict(c, uid=f"l{n}")), **{k: c[k] for k in ("start", "end", "words", "text")})
            for n, c in enumerate(clips, 1)
        ] + unrated  # fmt: skip
        for clip in sorted(pool, key=lambda c: not c.get("complete", True)) if some else pool:  # fmt: skip
            if len(chosen) >= wanted:
                break
            if search.tainted(clip, refused) or any(search.share(clip, c) > 0 for c in chosen):  # fmt: skip
                continue
            chosen.append(
                dict(clip, rating=None, unrated=why, code="", why=(clip.get("why") or "lokal ausgewählt") + " · ohne KI-Bewertung")
            )  # fmt: skip
        chosen.sort(key=lambda c: c["start"])

    # --- passages a person marked -----------------------------------------------------

    def review_passages(self, job, words, clips, ranker):
        """Ratings for chosen time ranges. They add reasons and advice, they never change a range."""
        if len(clips) < 2 and not self.ai.external("select"):
            return clips, ranker
        rules = job.get("rules") or {}
        report = search.empty(len(clips), "timed")
        sentences = cutlist.segments(words)
        batch = search.name([dict(c, origin="Schnittliste") for c in clips])
        with self.step(job, "evaluate"):
            given, allowed, failed, _ = self.rate(
                job, report, batch, words, sentences, rules
            )
        result, rows = [], []
        for clip in batch:
            uid = clip["uid"]
            rating = given.get(uid)
            if rating is None:
                code, reason = failed.get(uid, ("invalid", "Nicht bewertet."))
                self.save(job, selection_warning=reason)
                kept = dict(clip, unrated=reason)
                rows.append(search.row(dict(kept, why=reason), "chosen", code, reason))
                result.append(kept)
                continue
            score, parts = cutlist.points(
                rating, clip, allowed[uid], words, bool(rules)
            )
            kept = dict(
                clip, points=score, parts=parts, why=rating.reason,
                rating=rating.model_dump(exclude={"segments", "grounds"}),
            )  # fmt: skip
            if not (rating.use and rating.standalone and rating.faithful):
                kept["doubt"] = "KI: " + rating.reason
            if rating.segments:
                changed, note = cutlist.proposal(clip, rating.segments, allowed[uid], job["low"], job["high"])  # fmt: skip
                if changed and (abs(changed["start"] - clip["start"]) > 0.3 or abs(changed["end"] - clip["end"]) > 0.3):  # fmt: skip
                    kept["advice"] = {
                        "start": round(changed["start"], 2), "end": round(changed["end"], 2), "reason": rating.reason,
                    }  # fmt: skip
                kept["refused_cut"] = note
            rows.append(search.row(kept, "chosen"))
            result.append(kept)
        report.update(rows=rows, found=len(rows), stop="fertig", rounds=1)
        report["sentence"] = search.sentence(report)
        self.publish_report(job, report, stage="done")
        model = report.get("model")
        return result, f"Zeitmarken aus Briefing · bewertet mit {model[:80]}" if model else ranker  # fmt: skip

    # --- after an empty result ---------------------------------------------------------

    def failed_search(self, job):
        head = self.head(job)
        if not head or head["phase"] != "failed" or not head.get("search"):
            raise Problem("Für diesen Auftrag gibt es keine offene Suche.")
        return head

    def search_again(self, job, data):
        """The same recording with other limits. Transcript and fitting answers are reused."""
        head = self.failed_search(job)
        rules = head.get("rules")
        try:
            low, high, count = int(data["low"]), int(data["high"]), int(data.get("count", head.get("count", 1)))  # fmt: skip
        except (KeyError, TypeError, ValueError):
            raise Problem("Mindest- und Höchstlänge in Sekunden angeben.") from None
        if not 3 <= low <= high <= 180 or not 0 <= count <= 10:
            raise Problem("Länge zwischen 3 und 180 Sekunden und höchstens 10 Clips wählen.")  # fmt: skip
        if rules and not rules["low"] <= low <= high <= rules["high"]:
            raise Problem(f"Das Kampagnenprofil erlaubt {rules['low']} bis {rules['high']} Sekunden.")  # fmt: skip
        self.replace_batch(head)
        # The former summary stays until the new one is written, so the way back stays open.
        self.save(head, low=low, high=high, count=count, selection_warning="")
        (self.folder(head) / "plan.json").unlink(missing_ok=True)
        self.resume(head)

    def replace_batch(self, head):
        """A new choice replaces the unfinished clips of the former one. Finished clips stay."""
        self.discard(
            [j for j in self.data["jobs"] if j is not head and j.get("batch") == head["id"] and j["phase"] in ("waiting", "failed")]
        )  # fmt: skip
        self.save(head, total=None, batch=None, position=None)

    def take_passages(self, job, data):
        """Passages a person picked from the report become drafts, with the objection kept visible."""
        head = self.failed_search(job)
        report, words = self.report_of(head), self.store.transcript(head["id"])
        ids = data.get("ids")
        rows = [r for r in (report or {}).get("rows", []) if r["id"] in (ids or []) and r["span"]]  # fmt: skip
        if not rows or not words or len(rows) > 10:
            raise Problem("Diese Stellen sind nicht mehr verfügbar. Bitte neu suchen.")
        clips, place = [], {i: n for n, w in enumerate(words) for i in w.get("ids", [])}
        for row in sorted(rows, key=lambda r: r["start"]):
            a, b = place.get(row["span"][0]), place.get(row["span"][1])
            size = row["end"] - row["start"]
            if a is None or b is None or not head["low"] - 0.1 <= size <= head["high"] + 0.1:  # fmt: skip
                raise Problem("Eine Stelle verletzt die Längenvorgabe. Mit anderen Grenzen neu suchen.")  # fmt: skip
            if any(c["start"] < row["end"] and row["start"] < c["end"] for c in clips):
                raise Problem("Die gewählten Stellen überschneiden sich.")
            clips.append(
                cutlist.attach(
                    {"start": row["start"], "end": row["end"], "words": words[a : b + 1], "text": "", "uid": row["id"],
                     **({"window": window} if (window := search.inside(row, head.get("allowed"))) else {}),
                     "why": "Von Hand aus dem Bericht übernommen", "doubt": row["reason"], "topic": row["topic"]},
                    words,
                )
            )  # fmt: skip
        plan = {
            "transcript": {"model": (head.get("heard_as") or {}).get("model", ""), "mode": (head.get("heard_as") or {}).get("mode", "")},
            "clips": clips, "ranker": "Von Hand gewählt",
            "ids": [head["id"], *(uuid.uuid4().hex for _ in clips[1:])],
        }  # fmt: skip
        self.replace_batch(head)
        self.store_plan(self.folder(head), plan)
        self.resume(head)
