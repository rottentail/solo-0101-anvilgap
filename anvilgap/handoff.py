import json
import os
import re
from collections import deque
from datetime import datetime, timezone
from threading import Lock
from time import monotonic_ns
from uuid import uuid4

from .atomicfile import store_json
from .clock import distribution, elapsed_ms
from .problems import Problem, integer


FORMAT = "anvilgap-handoff/1"
MAX_BYTES = 128 * 1024
OPEN_LIMIT = 8
STORE_LIMIT = 16
IDENTIFIER = re.compile(r"[0-9a-f]{16}\Z")

RULES = [
    "即时核验 P95 仅对 proofs.completed 中 in_window 为真的记录按 duration_ms 重算。",
    "proofs.unfinished 是窗内开始、关窗时仍未完成的请求，不是成功样本，不得计入 P95。",
    "全扫推进量仅合计 sweeps.slices_finished 中 in_window 为真的 count；slices_unfinished 的块属于下一窗口。",
    "policy.changes 中 in_window 为真的发布，若落在某条记录的 started_ns 至 started_ns+wait_ms 之间，即与该次等待重叠。",
    "missing.events_before 非空表示请求的游标之前有事件已超出保留范围，本文件不含那些事件。",
    "只有同一 run 与 pid 下的序号和时间才可直接比较；其它进程的记录不得混入。",
]

JOB_EVENTS = ("sweep_queued", "sweep_started", "sweep_cancelling", "sweep_finished")


def wall_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def encode(document):
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class Handoffs:
    """Records observation windows and freezes each closed window into one review file."""

    def __init__(self, home, events, hot):
        self.dir = home / "handoffs"
        self.events = events
        self.hot = hot
        self.lock = Lock()
        self.windows = {}
        self.stored = deque()
        if self.dir.is_dir():
            existing = sorted(self.dir.glob("*.json"), key=lambda path: path.stat().st_mtime)
            for path in existing:
                if IDENTIFIER.fullmatch(path.stem):
                    self.stored.append(path.stem)
            while len(self.stored) > STORE_LIMIT:
                self.drop(self.stored.popleft())

    def drop(self, ident):
        try:
            os.unlink(self.dir / f"{ident}.json")
        except FileNotFoundError:
            pass

    def open(self, after=None):
        head, oldest = self.events.position()
        opened_ns = monotonic_ns()
        if after is None:
            after = head
        else:
            integer(after, 0, head, "事件游标")
        with self.lock:
            if len(self.windows) >= OPEN_LIMIT:
                raise Problem(429, "handoff_full", "同时打开的交接窗口过多。")
            ident = uuid4().hex[:16]
            self.windows[ident] = {
                "id": ident, "opened_ns": opened_ns, "opened_utc": wall_now(),
                "after": after, "base_sequence": head, "edition": self.hot.current().number,
                "run": self.events.run, "pid": os.getpid(),
            }
            return {**self.public_window(self.windows[ident]), "oldest_retained": oldest,
                    "open_windows": len(self.windows)}

    def public_window(self, window):
        return {
            "handoff": window["id"], "run": window["run"], "pid": window["pid"],
            "opened_ns": window["opened_ns"], "opened_utc": window["opened_utc"],
            "after": window["after"], "base_sequence": window["base_sequence"],
            "active_edition": window["edition"],
        }

    def lookup(self, ident):
        if not IDENTIFIER.fullmatch(ident):
            raise Problem(404, "handoff_missing", "未找到该交接窗口。")
        return ident

    def close(self, ident):
        self.lookup(ident)
        with self.lock:
            window = self.windows.pop(ident, None)
            already = ident in self.stored
        if window is None:
            if already:
                raise Problem(409, "handoff_closed", "该交接窗口已关闭。")
            raise Problem(404, "handoff_missing", "未找到该交接窗口。")
        began = monotonic_ns()
        oldest, head, events = self.events.retained_since(window["after"])
        closed_ns = monotonic_ns()
        document, size = assemble(window, closed_ns, oldest, head, events)
        self.dir.mkdir(exist_ok=True)
        store_json(self.dir / f"{ident}.json", document)
        with self.lock:
            self.stored.append(ident)
            while len(self.stored) > STORE_LIMIT:
                self.drop(self.stored.popleft())
        missing = document["missing"]
        return {
            "handoff": ident, "bytes": size, "assembly_ms": elapsed_ms(began),
            "events": len(events), "first_sequence": document["window"]["first_sequence"],
            "last_sequence": head, "detail_level": document["detail_level"],
            "completed_proofs": len(document["proofs"]["completed"]),
            "unfinished_proofs": missing["unfinished_proofs"],
            "slices_finished": len(document["sweeps"]["slices_finished"]),
            "slices_unfinished": missing["unfinished_slices"],
            "policy_changes": len(document["policy"]["changes"]),
            "missing": missing, "stored": f"handoffs/{ident}.json",
        }

    def read_file(self, ident):
        self.lookup(ident)
        with self.lock:
            if ident in self.windows:
                raise Problem(409, "handoff_open", "交接窗口尚未关闭。")
        try:
            with (self.dir / f"{ident}.json").open("rb") as source:
                raw = source.read(MAX_BYTES + 1)
        except FileNotFoundError as exc:
            raise Problem(404, "handoff_missing", "未找到该交接文件。") from exc
        if len(raw) > MAX_BYTES:
            raise Problem(500, "handoff_oversize", "交接文件超出大小限制。")
        return json.loads(raw)

    def list(self):
        with self.lock:
            open_windows = [self.public_window(window) for window in self.windows.values()]
            idents = list(self.stored)
        stored = []
        for ident in idents:
            path = self.dir / f"{ident}.json"
            try:
                with path.open("rb") as source:
                    document = json.loads(source.read(MAX_BYTES + 1))
            except (OSError, ValueError):
                continue
            window = document["window"]
            stored.append({
                "handoff": ident, "bytes": path.stat().st_size,
                "opened_utc": window["opened_utc"], "closed_utc": window["closed_utc"],
                "duration_ms": window["duration_ms"], "events": window["event_count"],
                "completed_proofs": len(document["proofs"]["completed"]),
                "unfinished_proofs": document["missing"]["unfinished_proofs"],
                "gap": document["missing"]["events_before"] is not None,
                "run": document["process"]["run"], "pid": document["process"]["pid"],
            })
        return {"open": open_windows, "stored": stored}


def assemble(window, closed_ns, oldest, head, events):
    for level in range(4):
        document = build(window, closed_ns, oldest, head, events, level)
        encoded = encode(document)
        if len(encoded) <= MAX_BYTES or level == 3:
            return document, len(encoded)


def build(window, closed_ns, oldest, head, events, level):
    opened_ns = window["opened_ns"]

    def in_window(at_ns):
        return opened_ns <= at_ns <= closed_ns

    starts, finished = {}, []
    slice_starts, slice_finished = {}, []
    changes, jobs, other = [], [], []
    for event in events:
        kind = event["event"]
        if kind == "proof_started":
            starts[event["receipt"]] = event
        elif kind == "proof_finished":
            finished.append(event)
        elif kind == "slice_started":
            slice_starts[(event["job"], event["first"])] = event
        elif kind == "slice_finished":
            slice_finished.append(event)
        elif kind == "policy_changed":
            changes.append(event)
        elif kind in JOB_EVENTS:
            jobs.append(event)
        else:
            other.append(event)
    done = {event["receipt"] for event in finished}
    completed = []
    for event in finished:
        record = {
            "receipt": event["receipt"], "medium": event["medium"], "first": event["first"],
            "count": event["count"], "edition": event["edition"],
            "started_ns": event["started_ns"], "finished_ns": event["at_ns"],
            "duration_ms": event["duration_ms"], "wait_ms": event["wait_ms"],
            "discrepancies": event["discrepancies"], "sequence": event["sequence"],
            "in_window": in_window(event["at_ns"]),
            "start_in_window": in_window(event["started_ns"]),
        }
        blocks = event.get("blocks")
        if blocks is not None and (level == 0 or (level == 1 and event["discrepancies"])):
            record["blocks"] = blocks
        else:
            record["blocks_included"] = False
        completed.append(record)
    unfinished = [
        {
            "receipt": event["receipt"], "medium": event["medium"], "first": event["first"],
            "count": event["count"], "edition": event["edition"], "started_ns": event["at_ns"],
            "sequence": event["sequence"], "in_window": in_window(event["at_ns"]),
        }
        for event in starts.values() if event["receipt"] not in done
    ]
    slices = [
        {
            "job": event["job"], "medium": event["medium"], "edition": event["edition"],
            "first": event["first"], "count": event["count"], "wait_ms": event["wait_ms"],
            "discrepancies": event["discrepancies"], "started_ns": event["started_ns"],
            "finished_ns": event["at_ns"], "sequence": event["sequence"],
            "in_window": in_window(event["at_ns"]),
        }
        for event in slice_finished
    ]
    slices_done = {(event["job"], event["first"]) for event in slice_finished}
    slices_open = [
        {
            "job": event["job"], "medium": event["medium"], "edition": event["edition"],
            "first": event["first"], "count": event["count"], "started_ns": event["at_ns"],
            "sequence": event["sequence"], "in_window": in_window(event["at_ns"]),
        }
        for event in slice_starts.values() if (event["job"], event["first"]) not in slices_done
    ]
    proofs = {"completed": completed, "unfinished": unfinished}
    if level >= 3:
        proofs["completed"] = []
        proofs["completed_summary"] = distribution([r["duration_ms"] for r in completed if r["in_window"]])
        proofs["completed_count"] = len(completed)
        proofs["completed_in_window"] = sum(record["in_window"] for record in completed)
    gap = None
    if window["after"] < oldest - 1:
        gap = {"requested_after": window["after"], "oldest_retained": oldest,
               "dropped": oldest - 1 - window["after"]}
    return {
        "format": FORMAT,
        "handoff": window["id"],
        "detail_level": level,
        "process": {"run": window["run"], "pid": window["pid"]},
        "window": {
            "opened_ns": opened_ns, "closed_ns": closed_ns,
            "opened_utc": window["opened_utc"], "closed_utc": wall_now(),
            "duration_ms": round((closed_ns - opened_ns) / 1_000_000, 3),
            "requested_after": window["after"], "base_sequence": window["base_sequence"],
            "first_sequence": events[0]["sequence"] if events else None,
            "last_sequence": head, "oldest_retained": oldest, "event_count": len(events),
        },
        "missing": {
            "events_before": gap,
            "unfinished_proofs": len(unfinished),
            "unfinished_slices": len(slices_open),
            "detail_dropped": level > 0,
        },
        "policy": {
            "active_at_open": window["edition"],
            "changes": [
                {
                    "sequence": event["sequence"], "at_ns": event["at_ns"],
                    "number": event["number"], "kind": event["kind"], "origin": event["origin"],
                    "limits": event["limits"], "in_window": in_window(event["at_ns"]),
                }
                for event in changes
            ],
        },
        "proofs": proofs,
        "sweeps": {
            "slices_finished": slices,
            "slices_unfinished": slices_open,
            "jobs": [
                {
                    "sequence": event["sequence"], "at_ns": event["at_ns"], "event": event["event"],
                    "job": event["job"], "medium": event["medium"],
                    "in_window": in_window(event["at_ns"]),
                    **{key: event[key] for key in ("state", "checked", "findings") if key in event},
                }
                for event in jobs
            ],
        },
        "events_other": [
            {"sequence": event["sequence"], "at_ns": event["at_ns"], "event": event["event"],
             "in_window": in_window(event["at_ns"])}
            for event in other
        ],
        "rules": RULES,
    }
