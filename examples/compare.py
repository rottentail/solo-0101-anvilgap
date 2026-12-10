"""Record live client latency and completed scan blocks around an in-process policy change."""

import argparse
import json
from collections import Counter
from math import ceil
from threading import Event, Lock, Thread
from time import monotonic, sleep

from access import eventually, install, request, wait_job
from instance import instance, medium_home


def percentile(values):
    ordered = sorted(values)
    return round(ordered[ceil(len(ordered) * .95) - 1], 3) if ordered else None


class Traffic:
    def __init__(self, base, medium, first, count, period):
        self.base, self.medium, self.first, self.count = base, medium, first, count
        self.period = period
        self.stop = Event()
        self.lock = Lock()
        self.records = []
        self.workers = [Thread(target=self.poll, args=(index,), daemon=True) for index in range(2)]

    def poll(self, index):
        planned = monotonic() + index * self.period / 2
        while not self.stop.wait(max(0, planned - monotonic())):
            began = monotonic()
            try:
                response = request(self.base, "proofs", {"medium": self.medium, "first": self.first, "count": self.count})
            except Exception as error:
                record = {"start": began, "end": monotonic(), "error": str(error)}
            else:
                end = monotonic()
                record = {"start": began, "end": end, "client_ms": (end - began) * 1000,
                          "edition": response["edition"], "wait_ms": response["wait_ms"], "run": response["run"],
                          "verdicts": [block["outcome"] for block in response["blocks"]]}
            with self.lock:
                self.records.append(record)
            planned = max(planned + self.period, monotonic())

    def __enter__(self):
        for worker in self.workers:
            worker.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        for worker in self.workers:
            worker.join()

    def summarize(self, intervals, changes):
        result = {}
        for name, start, stop in intervals:
            active = [record for record in self.records if start <= record["start"] < stop]
            accepted = [record for record in active if "error" not in record]
            result[name] = {
                "completed": len(accepted), "errors": len(active) - len(accepted),
                "p95_ms": percentile([record["client_ms"] for record in accepted]),
                "gate_p95_ms": percentile([record["wait_ms"] for record in accepted]),
                "editions": dict(Counter(record["edition"] for record in accepted)),
                "verdicts": [list(items) for items in sorted(set(tuple(record["verdicts"]) for record in accepted))],
            }
        result["nested_changes"] = {
            name: sum(record["start"] < before <= after < record["end"] for record in self.records if "error" not in record)
            for name, before, after in changes
        }
        result["runs"] = sorted({record["run"] for record in self.records if "error" not in record})
        return result


def compare(base, seconds, study=False):
    source = request(base, "process")
    initial = request(base, "policy")["active"]
    intervals, changes, advancement = [], [], {}

    def window(name, job=None):
        progress = lambda: request(base, f"sweeps/{job}")["checked"] if job else 0
        first = progress()
        start = monotonic()
        sleep(seconds)
        stop = monotonic()
        last = progress()
        intervals.append((name, start, stop))
        advancement[name] = last - first

    with Traffic(base, "chalk", 10, 3, 0.05) as traffic:
        window("idle")
        other = request(base, "sweeps", {"medium": "flint"}, 202)["job"]
        window("other_rail", other)
        request(base, f"sweeps/{other}/cancel", {})
        wait_job(base, other, "cancelled", "complete")
        same = request(base, "sweeps", {"medium": "copper"}, 202)["job"]
        eventually(lambda: request(base, "pulse"), lambda pulse: pulse["rails"]["kiln"]["active"] == "sweep")
        window("same_rail", same)
        before = monotonic()
        update = install(base, initial["number"], 3, 5)
        changes.append(("install", before, monotonic()))
        window("hot", same)
        before = monotonic()
        restored = request(base, "policy/restore", {"base": update["number"], "origin": initial["number"]}, 201)
        changes.append(("restore", before, monotonic()))
        window("restored", same)
        request(base, f"sweeps/{same}/cancel", {})
        report = wait_job(base, same, "cancelled", "complete")
    runs = traffic.summarize(intervals, changes)
    last = request(base, "process")
    output = {"windows": runs, "advance": advancement, "process_start": source, "process_end": last,
              "revisions": report["recent_edition_blocks"], "restored_as": restored["number"]}
    if study:
        output["traffic"] = traffic.records
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=.65, choices=(.4, .65, 1.0))
    parser.add_argument("--read-ms", type=int, default=6, choices=(4, 6, 8))
    parser.add_argument("--raw", action="store_true")
    args = parser.parse_args()
    with medium_home() as home, instance(home, read_ms=args.read_ms) as base:
        print(json.dumps(compare(base, args.seconds, args.raw), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
