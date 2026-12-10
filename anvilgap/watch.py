"""按介质与块订阅处置结论的有界观察簿。

结论状态只由真正完成的读组裁决推进：即时核验（proof）与全扫读组（sweep）
共享同一份逐块语义，因此订阅快照与同一进程的核验回执必然来自同一批裁决。

订阅续读复用 :class:`anvilgap.eventlog.EventLog` 的单进程序号与保留窗口：
完成事件携带本批逐块观察（``watch_items``），订阅游标就是事件序号。游标
越过最早保留号时返回 ``watch_gap``，订阅方取 ``snapshot`` 重新同步后从
当前 ``head`` 继续。推送（SSE）为每连接独立有界邮箱，慢消费者只丢推送
缓冲并标记缺口，绝不阻塞读路径，订阅者掉线也不会让正常短读失败。
"""

from __future__ import annotations

import json
from queue import Empty, Full, Queue
from threading import Condition, Lock
from time import monotonic_ns
from uuid import uuid4

from .problems import Problem, integer

CONCLUSION_LABELS = {
    "unverified": "尚无结论",
    "ok": "吻合",
    "anomaly_mismatch": "摘要不符",
    "anomaly_short": "短读",
    "anomaly_unreadable": "读取失败",
}
OUTCOME_CONCLUSION = {
    "matched": "ok",
    "mismatch": "anomaly_mismatch",
    "short": "anomaly_short",
    "unreadable": "anomaly_unreadable",
}

MAX_WATCHES = 32
MAX_SUBSCRIPTIONS = 128
FEED_LIMIT = 100
MAILBOX_SIZE = 1024


def watch_key(medium, block):
    return f"{medium}:{block}"


class Mailbox:
    """One SSE connection's bounded push buffer.

    On overflow the oldest buffered observation is dropped and the mailbox is
    flagged so the stream can emit an explicit gap instead of silently skipping.
    """

    def __init__(self):
        self.queue = Queue(maxsize=MAILBOX_SIZE)
        self.gap = False

    def push(self, item):
        try:
            self.queue.put_nowait(item)
        except Full:
            try:
                self.queue.get_nowait()
            except Empty:
                pass
            self.gap = True
            try:
                self.queue.put_nowait(item)
            except Full:
                pass


class Subscription:
    def __init__(self, watches, cursor):
        self.sid = "sub_" + uuid4().hex[:20]
        self.watches = tuple(watches)
        self.cursor = cursor
        now = monotonic_ns()
        self.created_ns = now
        self.last_used_ns = now
        self.mailboxes = set()

    def keys(self):
        return {watch_key(medium, block) for medium, block in self.watches}

    def public(self):
        return {
            "subscription": self.sid,
            "cursor": self.cursor,
            "created_at_ns": self.created_ns,
            "watches": [{"medium": medium, "block": block} for medium, block in self.watches],
        }


class WatchDesk:
    def __init__(self, events):
        self.events = events
        self.lock = Lock()
        self.condition = Condition(self.lock)
        self.states = {}
        self.subscriptions = {}

    # ------------------------------------------------------------------ ingest
    def prepare(self, source, ref, edition, medium, results):
        """Advance dispositions for one completed read group and build feed items.

        Called before the completion event is appended so the event carries the
        fully computed per-block items. The items are later stamped with the
        event sequence by :meth:`publish`.
        """
        items = []
        with self.lock:
            for verdict in results:
                block = verdict["block"]
                key = watch_key(medium, block)
                state, transition, changed = self._advance(
                    self.states.get(key), medium, block, verdict,
                    source, ref, edition,
                )
                self.states[key] = state
                items.append(self._item(state, verdict, source, ref, edition,
                                        transition, changed))
        return items

    def publish(self, event, items):
        """Stamp the logged event identity and fan out to live SSE mailboxes."""
        for item in items:
            item["sequence"] = event["sequence"]
            item["at_ns"] = event["at_ns"]
            item["run"] = self.events.run
            state = self.states.get(item["key"])
            if state is not None:
                state["updated_sequence"] = event["sequence"]
                state["updated_at_ns"] = event["at_ns"]
        with self.condition:
            if items:
                for sub in self.subscriptions.values():
                    wanted = sub.keys()
                    matched = [item for item in items if item["key"] in wanted]
                    if matched:
                        for mailbox in list(sub.mailboxes):
                            for item in matched:
                                mailbox.push(item)
                self.condition.notify_all()

    def _advance(self, previous, medium, block, verdict, source, ref, edition):
        outcome = verdict["outcome"]
        conclusion = OUTCOME_CONCLUSION[outcome]
        is_anomaly = outcome != "matched"
        evidence = self._evidence(verdict, source, ref, edition)
        if previous is None:
            witnesses = 1
            anomaly_seen = is_anomaly
            recovered = False
            transition = "first_anomaly" if is_anomaly else "first_verified_ok"
            changed = True
            first = evidence
            sources = {source: 1}
        else:
            witnesses = previous["witnesses"] + 1
            anomaly_seen = previous["anomaly_seen"] or is_anomaly
            recovered = previous["recovered"]
            sources = dict(previous["sources"])
            sources[source] = sources.get(source, 0) + 1
            first = previous["first"]
            if conclusion == previous["conclusion"]:
                transition, changed = "repeat", False
            else:
                changed = True
                if conclusion == "ok" and previous["conclusion"].startswith("anomaly_"):
                    transition = "recovered"
                    recovered = True
                elif conclusion.startswith("anomaly_") and previous["conclusion"] == "ok":
                    transition = "anomaly_returned"
                else:
                    transition = "conclusion_changed"
        state = {
            "key": watch_key(medium, block),
            "medium": medium,
            "block": block,
            "conclusion": conclusion,
            "label": CONCLUSION_LABELS[conclusion],
            "coarse": "anomaly" if is_anomaly else "ok",
            "outcome": outcome,
            "witnesses": witnesses,
            "first": first,
            "last": evidence,
            "sources": sources,
            "anomaly_seen": anomaly_seen,
            "recovered": recovered,
            "updated_sequence": None,
            "updated_at_ns": None,
            "last_transition": transition,
        }
        return state, transition, changed

    @staticmethod
    def _evidence(verdict, source, ref, edition):
        return {
            "source": source,
            "ref": ref,
            "edition": edition,
            "outcome": verdict["outcome"],
            "offset": verdict.get("offset"),
            "expected_bytes": verdict["expected_bytes"],
            "observed_bytes": verdict["observed_bytes"],
            "expected": verdict.get("expected"),
            "observed": verdict.get("observed"),
        }

    @staticmethod
    def _item(state, verdict, source, ref, edition, transition, changed):
        return {
            "event": "block_observation",
            "key": state["key"],
            "medium": state["medium"],
            "block": state["block"],
            "outcome": verdict["outcome"],
            "conclusion": state["conclusion"],
            "label": state["label"],
            "transition": transition,
            "changed": changed,
            "witness": state["witnesses"],
            "source": source,
            "ref": ref,
            "edition": edition,
            "offset": verdict.get("offset"),
            "expected_bytes": verdict["expected_bytes"],
            "observed_bytes": verdict["observed_bytes"],
            "expected": verdict.get("expected"),
            "observed": verdict.get("observed"),
            "recovered": state["recovered"],
        }

    @staticmethod
    def _unverified(medium, block):
        return {
            "key": watch_key(medium, block),
            "medium": medium,
            "block": block,
            "conclusion": "unverified",
            "label": CONCLUSION_LABELS["unverified"],
            "coarse": "unverified",
            "outcome": None,
            "witnesses": 0,
            "first": None,
            "last": None,
            "sources": {},
            "anomaly_seen": False,
            "recovered": False,
            "updated_sequence": None,
            "updated_at_ns": None,
            "last_transition": None,
        }

    def _snapshot_locked(self, watches):
        result = {}
        for medium, block in watches:
            key = watch_key(medium, block)
            state = self.states.get(key)
            result[key] = dict(state) if state is not None else self._unverified(medium, block)
        return result

    def snapshot(self, watches):
        with self.lock:
            return self._snapshot_locked(list(watches))

    # ------------------------------------------------------------- subscriptions
    def create(self, watches):
        normalized = []
        seen = set()
        for medium, block in watches:
            key = watch_key(medium, block)
            if key in seen:
                continue
            seen.add(key)
            normalized.append((medium, block))
        with self.lock:
            if len(self.subscriptions) >= MAX_SUBSCRIPTIONS:
                oldest = min(self.subscriptions,
                             key=lambda sid: self.subscriptions[sid].last_used_ns)
                self.subscriptions.pop(oldest, None)
            sub = Subscription(normalized, self.events.sequence)
            self.subscriptions[sub.sid] = sub
            payload = sub.public()
            payload["run"] = self.events.run
            payload["snapshot"] = self._snapshot_locked(normalized)
            return 201, payload

    def _get(self, sid):
        sub = self.subscriptions.get(sid)
        if sub is None:
            raise Problem(404, "unknown_subscription",
                           "订阅不存在，或属于已结束的服务进程；请重新订阅。")
        return sub

    def detail(self, sid):
        sub = self._get(sid)
        with self.lock:
            sub.last_used_ns = monotonic_ns()
            payload = sub.public()
            payload["run"] = self.events.run
            payload["snapshot"] = self._snapshot_locked(sub.watches)
            return payload

    def close(self, sid):
        with self.lock:
            sub = self.subscriptions.pop(sid, None)
        if sub is None:
            raise Problem(404, "unknown_subscription", "订阅不存在。")
        return {"subscription": sid, "closed": True, "run": self.events.run}

    def dispositions(self, watches):
        return {"run": self.events.run, "snapshot": self.snapshot(watches)}

    def all_known(self):
        with self.lock:
            return {"run": self.events.run,
                    "snapshot": {key: dict(state) for key, state in self.states.items()}}

    # --------------------------------------------------------------------- feed
    def poll(self, sid, after, limit, wait_ms, run):
        sub = self._get(sid)
        if run and run != self.events.run:
            raise Problem(409, "watch_run_changed",
                          "订阅游标来自旧服务进程，请重新订阅后同步当前状态。",
                          run=self.events.run)
        if after is None:
            after = sub.cursor
        integer(after, 0, self.events.sequence, "订阅游标")
        integer(limit, 1, FEED_LIMIT, "事件页大小")
        integer(wait_ms, 0, 5000, "长等毫秒")
        deadline = monotonic_ns() + wait_ms * 1_000_000 if wait_ms else 0
        while True:
            page = self._page(sub, after, limit)
            if page["events"] or not wait_ms or monotonic_ns() >= deadline:
                with self.lock:
                    sub.cursor = page["next"]
                    sub.last_used_ns = monotonic_ns()
                return page
            remaining = (deadline - monotonic_ns()) / 1_000_000_000
            with self.condition:
                self.condition.wait(timeout=max(0.001, min(remaining, wait_ms / 1000)))

    def _page(self, sub, after, limit):
        with self.events.lock:
            retained = list(self.events.events)
            head = self.events.sequence
        oldest = retained[0]["sequence"] if retained else head + 1
        if after < oldest - 1:
            with self.lock:
                snapshot = self._snapshot_locked(sub.watches)
            raise Problem(
                409, "watch_gap",
                "订阅游标已跨过事件保留窗口，缺口内的证据无法补读；请重新取当前状态后续读。",
                oldest=oldest, head=head, run=self.events.run, after=after,
                subscription=sub.sid, snapshot=snapshot,
            )
        wanted = sub.keys()
        groups = []
        for event in retained:
            sequence = event["sequence"]
            if sequence <= after:
                continue
            raw_items = event.get("watch_items")
            if not raw_items:
                continue
            matched = [item for item in raw_items if item["key"] in wanted]
            if matched:
                groups.append((sequence, event.get("at_ns"), event.get("run"), matched))
        events_out = []
        next_cursor = after
        truncated = False
        for sequence, at_ns, run, matched in groups:
            if events_out and len(events_out) + len(matched) > limit:
                truncated = True
                break
            # 单个读组最多 24 块；即使请求页很小，也整组交付以免丢块。
            for item in matched:
                envelope = dict(item)
                envelope["sequence"] = sequence
                envelope["at_ns"] = at_ns if at_ns is not None else item.get("at_ns")
                envelope["run"] = run or self.events.run
                events_out.append(envelope)
            next_cursor = sequence
        if not truncated:
            next_cursor = head
        with self.lock:
            snapshot = self._snapshot_locked(sub.watches)
        return {
            "subscription": sub.sid,
            "run": self.events.run,
            "oldest": oldest,
            "head": head,
            "after": after,
            "next": next_cursor,
            "events": events_out,
            "snapshot": snapshot,
        }

    # ---------------------------------------------------------------------- SSE
    def attach(self, sid):
        sub = self._get(sid)
        mailbox = Mailbox()
        with self.lock:
            sub.mailboxes.add(mailbox)
            sub.last_used_ns = monotonic_ns()
        return sub, mailbox

    def detach(self, sid, mailbox):
        with self.lock:
            sub = self.subscriptions.get(sid)
            if sub is not None:
                sub.mailboxes.discard(mailbox)


class SseStream:
    """Minimal text/event-stream transport served by the HTTP handler."""

    def __init__(self, watch, sid):
        self.watch = watch
        self.sid = sid

    def serve(self, handler):
        sub, mailbox = self.watch.attach(self.sid)
        handler.request.settimeout(None)
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("X-Accel-Buffering", "no")
        handler.end_headers()

        def emit(event, payload):
            chunk = (f"event: {event}\n"
                     f"data: {json.dumps(payload, ensure_ascii=False)}\n\n").encode("utf-8")
            handler.wfile.write(chunk)
            handler.wfile.flush()

        try:
            emit("snapshot", {
                "run": self.watch.events.run,
                "subscription": sub.sid,
                "cursor": sub.cursor,
                "snapshot": self.watch.snapshot(list(sub.watches)),
            })
            while True:
                try:
                    item = mailbox.queue.get(timeout=15)
                except Empty:
                    handler.wfile.write(b": keepalive\n\n")
                    handler.wfile.flush()
                    continue
                if mailbox.gap:
                    mailbox.gap = False
                    emit("gap", {"run": self.watch.events.run,
                                 "message": "推送缓冲出现证据缺口，请用订阅快照重新同步。"})
                emit("block_observation", item)
        except OSError:
            return
        finally:
            self.watch.detach(sub.sid, mailbox)
