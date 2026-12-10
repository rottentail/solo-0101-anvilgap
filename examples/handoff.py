"""Export one second of same-rail slow reads into handoff files and review them offline."""

import argparse
import json
from math import ceil
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic, sleep
from urllib.request import urlopen

from access import eventually, install, request, wait_job
from instance import instance, medium_home


MAX_BYTES = 128 * 1024
FETCH_BUDGET_MS = 600


def percentile(values):
    ordered = sorted(values)
    return round(ordered[ceil(len(ordered) * .95) - 1], 3) if ordered else None


class ProofStream:
    """One steady short-read path; keeps its own client receipts for cross-checking."""

    def __init__(self, base, medium, first, count, period):
        self.base, self.medium, self.first, self.count = base, medium, first, count
        self.period = period
        self.stop = Event()
        self.lock = Lock()
        self.records = []
        self.worker = Thread(target=self.poll, daemon=True)

    def poll(self):
        planned = monotonic()
        while not self.stop.is_set():
            planned = max(planned + self.period, monotonic())
            if self.stop.wait(max(0, planned - monotonic())):
                break
            began = monotonic()
            try:
                response = request(self.base, "proofs",
                                   {"medium": self.medium, "first": self.first, "count": self.count})
            except Exception as error:
                record = {"start": began, "end": monotonic(), "error": str(error)}
            else:
                record = {"start": began, "end": monotonic(), "receipt": response["receipt"],
                          "verdicts": [block["outcome"] for block in response["blocks"]],
                          "duration_ms": response["duration_ms"], "wait_ms": response["wait_ms"],
                          "edition": response["edition"], "run": response["run"]}
            with self.lock:
                self.records.append(record)

    def start(self):
        self.worker.start()

    def join(self):
        self.stop.set()
        self.worker.join()


def fetch_bytes(base, path):
    with urlopen(f"{base}/anvil/v1/{path}", timeout=5) as result:
        return result.read()


def review(path):
    """Recompute window facts from one handoff file without touching the service."""
    raw = Path(path).read_bytes()
    problems = []
    if len(raw) > MAX_BYTES:
        problems.append(f"文件 {len(raw)} 字节超过 128 KiB")
    document = json.loads(raw)
    if document.get("format") != "anvilgap-handoff/1":
        problems.append(f"未知格式 {document.get('format')}")
    window = document["window"]
    missing = document["missing"]
    completed_all = document["proofs"]["completed"]
    completed = [item for item in completed_all if item["in_window"]]
    unfinished = document["proofs"]["unfinished"]
    receipts_done = {item["receipt"] for item in completed_all}
    if receipts_done & {item["receipt"] for item in unfinished}:
        problems.append("未完成回执与已完成回执重叠")
    if missing["unfinished_proofs"] != len(unfinished):
        problems.append("missing.unfinished_proofs 与证据列表不一致")
    if missing["unfinished_slices"] != len(document["sweeps"]["slices_unfinished"]):
        problems.append("missing.unfinished_slices 与证据列表不一致")
    if window["first_sequence"] is None:
        if window["event_count"] != 0:
            problems.append("事件计数与空窗口矛盾")
    elif window["event_count"] != window["last_sequence"] - window["first_sequence"] + 1:
        problems.append("事件序号范围与事件计数不一致")
    for item in completed:
        if item["discrepancies"] and "blocks" in item:
            bad = [block for block in item["blocks"] if block["outcome"] != "matched"]
            if len(bad) != item["discrepancies"] or any("expected" not in block for block in bad):
                problems.append(f"回执 {item['receipt']} 的错块证据不完整")
    p95 = percentile([item["duration_ms"] for item in completed])
    progress = {}
    for item in document["sweeps"]["slices_finished"]:
        if item["in_window"]:
            slot = progress.setdefault(item["job"], {"medium": item["medium"], "blocks": 0})
            slot["blocks"] += item["count"]
    overlaps = []
    for change in document["policy"]["changes"]:
        if not change["in_window"]:
            continue
        waiting = []
        for item in completed_all:
            if item["in_window"] and item["wait_ms"] > 0 and \
                    item["started_ns"] <= change["at_ns"] <= item["started_ns"] + item["wait_ms"] * 1e6:
                waiting.append({"receipt": item["receipt"], "wait_ms": item["wait_ms"]})
        for item in document["sweeps"]["slices_finished"]:
            if item["in_window"] and item["wait_ms"] > 0 and \
                    item["started_ns"] <= change["at_ns"] <= item["started_ns"] + item["wait_ms"] * 1e6:
                waiting.append({"job": item["job"], "first": item["first"], "wait_ms": item["wait_ms"]})
        overlaps.append({"edition": change["number"], "kind": change["kind"], "waiting": waiting})
    return {
        "file": str(path), "bytes": len(raw), "format_ok": not problems,
        "run": document["process"]["run"], "pid": document["process"]["pid"],
        "window_ms": window["duration_ms"],
        "sequences": [window["first_sequence"], window["last_sequence"]],
        "missing": missing,
        "proof_samples": len(completed), "proof_p95_ms": p95,
        "unfinished_not_counted": len(unfinished),
        "sweep_progress": progress, "publish_overlaps": overlaps,
        "problems": problems,
    }


def check_first(document, raw, streams, closed_at, published, summary):
    assert len(raw) <= MAX_BYTES, "交接文件超过 128 KiB"
    assert document["format"] == "anvilgap-handoff/1" and document["detail_level"] == 0
    window = document["window"]
    assert 700 <= window["duration_ms"] <= 1800, window["duration_ms"]
    assert summary["assembly_ms"] < FETCH_BUDGET_MS
    completed = {item["receipt"]: item for item in document["proofs"]["completed"]}
    assert len(completed) >= 12, f"窗内完成样本过少：{len(completed)}"
    assert document["proofs"]["unfinished"], "关窗时应有在途请求被单独标出"
    assert all(item["in_window"] for item in document["proofs"]["unfinished"])
    changes = [item for item in document["policy"]["changes"] if item["in_window"]]
    assert [item["number"] for item in changes] == [published["number"]]
    slices = [item for item in document["sweeps"]["slices_finished"] if item["in_window"]]
    assert len(slices) >= 3 and sum(item["count"] for item in slices) > 0
    assert all(item["sequence"] >= window["first_sequence"] for item in completed.values())
    clients = {}
    for stream in streams:
        for record in stream.records:
            assert "error" not in record, f"导出期间客户端请求失败：{record['error']}"
            clients[record["receipt"]] = record
    certain = {key: record for key, record in clients.items() if record["end"] <= closed_at}
    assert certain, "关窗前应有已完成的客户端回执"
    for key, record in certain.items():
        proof = completed.get(key)
        assert proof is not None, f"回执 {key} 的完成事件在文件中缺失"
        assert [block["outcome"] for block in proof["blocks"]] == record["verdicts"], key
        for block, verdict in zip(proof["blocks"], record["verdicts"]):
            if verdict != "matched":
                assert len(block["expected"]) == 64 and len(block["observed"]) == 64, key
    for key in completed:
        assert key in clients, f"文件出现客户端未见过的回执 {key}"
    assert not set(completed) & {item["receipt"] for item in document["proofs"]["unfinished"]}
    return {"completed": len(completed), "unfinished": len(document["proofs"]["unfinished"]),
            "certain_receipts": len(certain), "slices": len(slices)}


def scenario(base, home, out):
    first = request(base, "handoffs", {}, 201)
    second = request(base, "handoffs", {}, 201)
    streams = [ProofStream(base, "chalk", 9, 4, 0.025), ProofStream(base, "chalk", 10, 2, 0.04)]
    for stream in streams:
        stream.start()
    sweep = request(base, "sweeps", {"medium": "copper"}, 202)["job"]
    eventually(lambda: request(base, "pulse"), lambda pulse: pulse["rails"]["kiln"]["active"] == "sweep")
    sleep(0.45)
    published = install(base, request(base, "policy")["active"]["number"], 3, 5)
    sleep(0.55)
    began = monotonic()
    summary1 = request(base, f"handoffs/{first['handoff']}/close", {})
    raw1 = fetch_bytes(base, f"handoffs/{first['handoff']}")
    fetch_ms = (monotonic() - began) * 1000
    assert fetch_ms < FETCH_BUDGET_MS, f"关窗后取件耗时 {fetch_ms:.1f}ms"
    for stream in streams:
        stream.join()
    request(base, f"sweeps/{sweep}/cancel", {})
    wait_job(base, sweep, "cancelled", "complete")
    burst = [ProofStream(base, "chalk", 0, 1, 0.001) for _ in range(4)]
    for stream in burst:
        stream.start()
    eventually(lambda: request(base, "events?limit=1"),
               lambda page: page["head"] - second["after"] > 300)
    for stream in burst:
        stream.join()
    summary2 = request(base, f"handoffs/{second['handoff']}/close", {})
    raw2 = fetch_bytes(base, f"handoffs/{second['handoff']}")
    alive = request(base, "proofs", {"medium": "chalk", "first": 11, "count": 1})
    assert alive["run"] == first["run"] and alive["blocks"][0]["outcome"] == "mismatch"
    document1, document2 = json.loads(raw1), json.loads(raw2)
    on_disk1 = json.loads((home / "handoffs" / f"{first['handoff']}.json").read_bytes())
    on_disk2 = json.loads((home / "handoffs" / f"{second['handoff']}.json").read_bytes())
    assert document1 == on_disk1 and document2 == on_disk2, "HTTP 取件与落盘文件不一致"
    check1 = check_first(document1, raw1, streams, began, published, summary1)
    gap = document2["missing"]["events_before"]
    assert gap and gap["dropped"] > 0, "游标掉队后应如实标注缺口"
    assert document2["window"]["first_sequence"] == gap["oldest_retained"]
    assert document2["process"] == document1["process"], "两份文件应属于同一进程"
    assert document2["proofs"]["completed"], "掉队交接仍应保留可核对的在册事件"
    assert all(item["sequence"] >= document2["window"]["first_sequence"]
               for item in document2["proofs"]["completed"])
    listing = request(base, "handoffs")
    stored = {item["handoff"]: item for item in listing["stored"]}
    assert not listing["open"] and stored[first["handoff"]]["gap"] is False
    assert stored[second["handoff"]]["gap"] is True
    out.mkdir(parents=True, exist_ok=True)
    (out / "normal.json").write_bytes(raw1)
    (out / "cursor-lagged.json").write_bytes(raw2)
    return {"fetch_ms": round(fetch_ms, 1), "bytes": [len(raw1), len(raw2)],
            "gap_dropped": gap["dropped"], **check1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    run = modes.add_parser("run", help="在线演练并导出两份交接文件")
    run.add_argument("--read-ms", type=int, default=6, choices=(4, 6, 8))
    run.add_argument("--out", type=Path, default=Path("handoff-out"))
    check = modes.add_parser("review", help="离线复核交接文件")
    check.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    if args.mode == "review":
        failed = False
        for path in args.files:
            report = review(path)
            failed = failed or bool(report["problems"])
            print(json.dumps(report, ensure_ascii=False), flush=True)
        raise SystemExit(1 if failed else 0)
    with medium_home() as home, instance(home, read_ms=args.read_ms) as base:
        result = scenario(base, home, args.out)
        print(json.dumps({"workflow": "handoff", **result}, ensure_ascii=False), flush=True)
        for name in ("normal", "cursor-lagged"):
            report = review(args.out / f"{name}.json")
            assert not report["problems"], report["problems"]
            print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
