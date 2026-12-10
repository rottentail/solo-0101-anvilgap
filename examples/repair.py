"""Drill in-place block recovery on the seeded demo volumes while scans and proofs stay online."""

import hashlib
import json
from threading import Event, Thread
from time import monotonic, sleep

from access import eventually, request, wait_job
from instance import instance, medium_home

BLOCK_BYTES = 65536
CHALK_TAIL = 12288
FLINT_TAIL = 8192
FLINT_SHORT = FLINT_TAIL - 512


def reference(name, block, size):
    # 演示盘面的确定性配方（见 anvilgap/seed.py），值守员据此提供可信完整字节。
    return hashlib.shake_256(f"anvilgap/face/v1/{name}/{block}".encode()).digest(size)


class ProofTraffic:
    """Sampling reads overlapping the repair window, on either rail."""

    def __init__(self, base, medium, first, count, watch=None):
        self.base, self.medium, self.first, self.count = base, medium, first, count
        self.watch = watch
        self.stop = Event()
        self.seen = []
        self.worker = Thread(target=self.poll, daemon=True)

    def poll(self):
        while not self.stop.is_set():
            try:
                result = request(self.base, "proofs",
                                 {"medium": self.medium, "first": self.first, "count": self.count})
                block = result["blocks"][self.watch] if self.watch is not None else result["blocks"][0]
                self.seen.append((block["outcome"], block["observed"]))
            except Exception:
                pass
            sleep(0.03)

    def __enter__(self):
        self.worker.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.worker.join()


def drill(base, home):
    report = {}
    faces = {name: home / f"{name}.face" for name in ("chalk", "flint")}
    sizes_before = {name: path.stat().st_size for name, path in faces.items()}

    # 1. 实测两处读回差异：白垩盘第 11 块摘要不符，燧石盘末块短读。
    chalk11 = request(base, "proofs", {"medium": "chalk", "first": 11, "count": 1})["blocks"][0]
    flint191 = request(base, "proofs", {"medium": "flint", "first": 191, "count": 1})["blocks"][0]
    assert chalk11["outcome"] == "mismatch" and chalk11["observed"] != chalk11["expected"]
    assert (flint191["outcome"], flint191["observed_bytes"]) == ("short", FLINT_SHORT)
    report["differences"] = {
        "chalk_11": {"outcome": chalk11["outcome"], "expected": chalk11["expected"], "observed": chalk11["observed"]},
        "flint_191": {"outcome": flint191["outcome"], "observed_bytes": flint191["observed_bytes"],
                      "expected_bytes": flint191["expected_bytes"]},
    }

    # 2. 修复前完成一次白垩盘全扫，留下当时的异常记录。
    chalk_scan = request(base, "sweeps", {"medium": "chalk"}, 202)["job"]
    chalk_scan_done = wait_job(base, chalk_scan, "complete")
    assert chalk_scan_done["outcomes"]["mismatch"] == 1 and chalk_scan_done["findings"][0]["block"] == 11

    # 3. 同通道抽读与全扫交叠时修复白垩盘第 11 块；副线无关卷继续推进。
    process_before = request(base, "process")
    copper_scan = request(base, "sweeps", {"medium": "copper"}, 202)["job"]
    eventually(lambda: request(base, "pulse"), lambda pulse: pulse["rails"]["kiln"]["active"] == "sweep")
    with ProofTraffic(base, "chalk", 10, 3, watch=1) as same_rail, \
            ProofTraffic(base, "flint", 40, 2) as other_rail:
        copper_at_start = request(base, f"sweeps/{copper_scan}")["checked"]
        other_at_start = len(other_rail.seen)
        began = monotonic()
        repaired = request(base, "repairs", {"medium": "chalk", "block": 11,
                                             "bytes": reference("chalk", 11, BLOCK_BYTES).hex()})
        client_ms = round((monotonic() - began) * 1000, 3)
        # 同通道全扫与副线无关卷在修复交叠期间都继续推进。
        eventually(lambda: request(base, f"sweeps/{copper_scan}")["checked"],
                   lambda checked: checked > copper_at_start)
        eventually(lambda: len(other_rail.seen), lambda count: count > other_at_start)
        other_during = len(other_rail.seen) - other_at_start
    assert repaired["before"]["outcome"] == "mismatch" and repaired["after"]["outcome"] == "matched"
    assert repaired["written"] is True and repaired["after"]["observed"] == chalk11["expected"]
    assert client_ms < 500 and repaired["duration_ms"] < 500
    explainable = {("mismatch", chalk11["observed"]), ("matched", chalk11["expected"])}
    assert same_rail.seen and set(same_rail.seen) <= explainable
    neighbors = request(base, "proofs", {"medium": "chalk", "first": 10, "count": 3})["blocks"]
    assert [item["outcome"] for item in neighbors] == ["matched"] * 3
    assert all(item["observed_bytes"] == BLOCK_BYTES for item in neighbors)
    report["overlap_repair"] = {"client_ms": client_ms, "duration_ms": repaired["duration_ms"],
                                "wait_ms": repaired["wait_ms"], "written": repaired["written"],
                                "other_rail_completed": other_during,
                                "spanning_reads": sorted({outcome for outcome, _ in same_rail.seen})}
    request(base, f"sweeps/{copper_scan}/cancel", {})
    wait_job(base, copper_scan, "cancelled", "complete")

    # 4. 修复燧石盘末块短读，盘面恰好恢复到封存长度，不多补一个字节。
    flint_scan = request(base, "sweeps", {"medium": "flint"}, 202)["job"]
    flint_scan_done = wait_job(base, flint_scan, "complete")
    assert flint_scan_done["outcomes"]["short"] == 1
    fixed = request(base, "repairs", {"medium": "flint", "block": 191,
                                      "bytes": reference("flint", 191, FLINT_TAIL).hex()})
    assert fixed["before"]["outcome"] == "short" and fixed["after"]["outcome"] == "matched"
    assert fixed["written"] is True and fixed["after"]["observed_bytes"] == FLINT_TAIL
    assert faces["flint"].stat().st_size == 191 * BLOCK_BYTES + FLINT_TAIL
    report["flint_repair"] = {"duration_ms": fixed["duration_ms"], "face_bytes": faces["flint"].stat().st_size}

    # 5. 三类参考一起验收：正常末块幂等、摘要不对拒收、半截参考拒收。
    tail = reference("chalk", 143, CHALK_TAIL)
    healthy = request(base, "repairs", {"medium": "chalk", "block": 143, "bytes": tail.hex()})
    assert healthy["before"]["outcome"] == "matched" and healthy["after"]["outcome"] == "matched"
    assert healthy["written"] is False
    corrupted = bytes([tail[0] ^ 1]) + tail[1:]
    rejected_digest = request(base, "repairs", {"medium": "chalk", "block": 143, "bytes": corrupted.hex()}, 422)
    assert rejected_digest["error"] == "repair_digest"
    rejected_length = request(base, "repairs", {"medium": "chalk", "block": 143, "bytes": tail[:6144].hex()}, 422)
    assert rejected_length["error"] == "repair_length"
    tail_now = request(base, "proofs", {"medium": "chalk", "first": 143, "count": 1})["blocks"][0]
    assert (tail_now["outcome"], tail_now["observed_bytes"]) == ("matched", CHALK_TAIL)
    assert faces["chalk"].stat().st_size == sizes_before["chalk"]
    report["tail_acceptance"] = {"healthy_written": healthy["written"],
                                 "digest_rejected": rejected_digest["error"],
                                 "length_rejected": rejected_length["error"],
                                 "face_bytes": faces["chalk"].stat().st_size}

    # 6. 边界拒绝与进程身份保持。
    request(base, "repairs", {"medium": "chalk", "block": 144, "bytes": "00"}, 422)
    request(base, "repairs", {"medium": "elsewhere", "block": 0, "bytes": "00"}, 404)
    request(base, "repairs", {"medium": "chalk", "block": 0, "bytes": "zz"}, 422)
    process_after = request(base, "process")
    assert (process_before["pid"], process_before["run"]) == (process_after["pid"], process_after["run"])

    # 7. 修复后核验与原封存摘要吻合；修复前的回执与全扫记录仍解释当时读数。
    after_chalk = request(base, "proofs", {"medium": "chalk", "first": 11, "count": 1})["blocks"][0]
    after_flint = request(base, "proofs", {"medium": "flint", "first": 191, "count": 1})["blocks"][0]
    assert after_chalk["outcome"] == "matched" and after_chalk["observed"] == chalk11["expected"]
    assert after_flint["outcome"] == "matched" and after_flint["observed_bytes"] == FLINT_TAIL
    chalk_rescan = wait_job(base, request(base, "sweeps", {"medium": "chalk"}, 202)["job"], "complete")
    flint_rescan = wait_job(base, request(base, "sweeps", {"medium": "flint"}, 202)["job"], "complete")
    assert chalk_rescan["outcomes"]["mismatch"] == 0 and chalk_rescan["checked"] == 144
    assert flint_rescan["outcomes"]["short"] == 0 and flint_rescan["checked"] == 192
    old_chalk = request(base, f"sweeps/{chalk_scan}")
    old_flint = request(base, f"sweeps/{flint_scan}")
    assert old_chalk["outcomes"]["mismatch"] == 1 and old_chalk["findings"][0]["observed"] == chalk11["observed"]
    assert old_flint["outcomes"]["short"] == 1 and old_flint["findings"][0]["observed_bytes"] == FLINT_SHORT
    report["history"] = {"pre_repair_chalk_scan": old_chalk["outcomes"]["mismatch"],
                         "pre_repair_flint_scan": old_flint["outcomes"]["short"],
                         "post_repair_mismatch": chalk_rescan["outcomes"]["mismatch"],
                         "post_repair_short": flint_rescan["outcomes"]["short"]}

    # 8. 事件与计数在同一进程内可查。
    events = request(base, "events?limit=100")
    kinds = [item["event"] for item in events["events"]]
    assert "repair_started" in kinds and "repair_finished" in kinds and "repair_rejected" in kinds
    assert events["run"] == process_after["run"]
    pulse = request(base, "pulse")
    assert pulse["totals"]["repairs"] == 3 and pulse["totals"]["repair_groups"] == 3
    report["identity"] = {"pid": process_after["pid"], "run": process_after["run"],
                          "repairs": pulse["totals"]["repairs"]}
    return report


def main():
    with medium_home() as home, instance(home, read_ms=6) as base:
        print(json.dumps(drill(base, home), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
