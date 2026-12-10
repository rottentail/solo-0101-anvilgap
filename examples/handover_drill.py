"""交接班留存与清理演练（隔离 Linux 上的 60 单对照）。

流程严格对应任务要求：

1. 在独立临时目录启动真实服务（默认交接台账上限 256 KiB），把后台读组
   调为 6 块，保证取消边界可复现；
2. 对照跑 60 单：奇数单全扫白垩盘 chalk（第 11 块摘要不符），偶数单全扫
   燧石盘 flint（末块短读 7680 字节），并在指定序号夹入运行中取消与排队
   取消；
3. 新作业把早先作业挤出 SweepDesk 的 24 单内存窗口后，凭原编号经
   handover/trace、handover/records 与 recheck 复核选中的异常单和取消边界；
4. 持续抽查交接查询延迟，要求 250 毫秒内答复；
5. 在有作业运行时执行清理与手动释放，验证运行作业不受影响、已发结论不变、
   进程 PID 不变；
6. 同目录重启新进程，验证交接台账跨进程留存；
7. 另起两个隔离实例分别演练“台账容量占满（4 KiB 小上限 + 24 单）”和
   “TTL 到期（2 秒）”，核对容量淘汰与到期原因。

用法：python3 examples/handover_drill.py
输出：reports/handover-drill-report.json 与中文摘要；任一断言失败以非零码退出。
"""

import argparse
import json
import math
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from threading import Event, Lock, Thread

from access import install, request
from instance import instance, medium_home

ROOT = Path(__file__).resolve().parent.parent
REPORT_DIR = ROOT / "reports"
REPORT_PATH = REPORT_DIR / "handover-drill-report.json"

TOTAL_ORDERS = 60
SLICE_BLOCKS = 6
READ_MS = 1
CAP_BYTES_256K = 256 * 1024
LATENCY_LIMIT_MS = 250.0

CHALK = "chalk"
FLINT = "flint"

# 60 单序列中（1 起）指定的运行中取消边界：target 为驱动观察到的已核验块门槛。
RUNNING_CANCEL = {
    3: {"target": 12, "note": "白垩取消边界，跨第 11 异常块"},
    4: {"target": 6, "note": "燧石早期取消边界，远未到末块短读"},
    7: {"target": 6, "note": "白垩早期取消边界"},
    15: {"target": 12, "note": "白垩取消边界"},
    27: {"target": 6, "note": "燧石取消边界"},
    39: {"target": 12, "note": "白垩取消边界"},
    51: {"target": 6, "note": "燧石取消边界"},
}
# 这些序号在主作业运行期间额外提交一个排队单并立即取消（不计入 60 单）。
QUEUED_CANCEL_INDICES = [8, 20, 32, 44, 56]
# 被新作业挤过窗口后仍须凭原编号复核的选中单。
ANCHOR_INDICES = [1, 2, 5, 6]
CANCEL_PICK_INDICES = [3, 4]


class Checks:
    def __init__(self):
        self.items = []

    def check(self, name, ok, detail=""):
        ok = bool(ok)
        self.items.append({"name": name, "ok": ok, "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""), flush=True)
        return ok

    @property
    def ok(self):
        return all(item["ok"] for item in self.items)


def percentile(values, quantile):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, math.ceil(quantile * len(ordered)) - 1)
    return round(ordered[index], 3)


class LatencySampler:
    """持续抽查交接查询延迟，并顺带核对容量不变量。"""

    def __init__(self, base, job_ids):
        self.base = base
        self.job_ids = job_ids
        self.stop_event = Event()
        self.latencies = []
        self.errors = []
        self.max_records_bytes = 0
        self.cap_bytes = None
        self.over_cap_samples = 0
        self._lock = Lock()
        self.thread = Thread(target=self._run, name="handover-latency-sampler", daemon=True)

    def _run(self):
        paths = ["handover/usage", "handover/records?limit=40", "handover/audit?limit=20",
                 "handover/usage", "handover/records?medium=chalk&limit=20"]
        tick = 0
        while not self.stop_event.is_set():
            path = paths[tick % len(paths)]
            tick += 1
            if self.job_ids and tick % 5 == 0:
                path = f"handover/trace/{self.job_ids[tick % len(self.job_ids)]}"
            started = time.perf_counter()
            try:
                result = request(self.base, path)
            except Exception as exc:  # 抽查期间任何失败都要计入
                with self._lock:
                    self.errors.append(f"{path}: {exc}")
            else:
                elapsed_ms = (time.perf_counter() - started) * 1000
                with self._lock:
                    self.latencies.append(elapsed_ms)
                if "records_bytes" in result:
                    with self._lock:
                        self.cap_bytes = result.get("cap_bytes")
                        self.max_records_bytes = max(self.max_records_bytes, result["records_bytes"])
                        if result["records_bytes"] > result["cap_bytes"]:
                            self.over_cap_samples += 1
            self.stop_event.wait(0.02)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=5)

    def stats(self):
        with self._lock:
            values = list(self.latencies)
            errors = list(self.errors)
            max_bytes = self.max_records_bytes
            cap = self.cap_bytes
            over = self.over_cap_samples
        return {
            "samples": len(values), "errors": len(errors), "error_detail": errors[:5],
            "p50_ms": percentile(values, 0.50), "p95_ms": percentile(values, 0.95),
            "p99_ms": percentile(values, 0.99), "max_ms": round(max(values), 3) if values else None,
            "over_250_count": sum(1 for value in values if value > LATENCY_LIMIT_MS),
            "max_records_bytes_observed": max_bytes, "cap_bytes_observed": cap,
            "over_cap_polls": over,
        }


def wait_terminal(base, job, seconds=30):
    deadline = time.monotonic() + seconds
    last = None
    while time.monotonic() < deadline:
        last = request(base, f"sweeps/{job}")
        if last["state"] in ("complete", "cancelled", "failed"):
            return last
        time.sleep(0.01)
    raise RuntimeError(f"作业 {job} 未在 {seconds}s 内终态：{last}")


def run_main_phase(base, checks):
    process_start = request(base, "process")
    pid_start = process_start["pid"]
    install(base, 0, SLICE_BLOCKS, 0)  # 代次 1：每组 6 块、无留白，边界整齐

    recent_jobs = []
    sampler = LatencySampler(base, recent_jobs)
    sampler.start()

    orders = []
    queued_reserves = []
    try:
        for index in range(1, TOTAL_ORDERS + 1):
            medium = CHALK if index % 2 == 1 else FLINT
            submitted = request(base, "sweeps", {"medium": medium}, 202)
            job_id = submitted["job"]
            row = {"index": index, "medium": medium, "job": job_id,
                   "planned": "running_cancel" if index in RUNNING_CANCEL else "full"}
            recent_jobs.append(job_id)

            if index in RUNNING_CANCEL:
                spec = RUNNING_CANCEL[index]
                target = spec["target"]
                deadline = time.monotonic() + 20
                observed = None
                while time.monotonic() < deadline:
                    observed = request(base, f"sweeps/{job_id}")
                    if observed["state"] in ("running", "cancelling") and observed["checked"] >= target:
                        break
                    time.sleep(0.01)
                else:
                    raise RuntimeError(f"第 {index} 单未推进到取消门槛 {target}：{observed}")
                request(base, f"sweeps/{job_id}/cancel", {})
                terminal = wait_terminal(base, job_id, 20)
                row.update({
                    "actual_state": terminal["state"], "checked": terminal["checked"],
                    "total": terminal["total"], "outcomes": terminal["outcomes"],
                    "finding_blocks": [item["block"] for item in terminal["findings"]],
                    "cancel_target": target, "note": spec["note"],
                })
                checks.check(
                    f"第{index:02d}单 {medium} 运行中取消边界",
                    terminal["state"] == "cancelled"
                    and target <= terminal["checked"] < terminal["total"]
                    and terminal["checked"] % SLICE_BLOCKS == 0
                    and sum(terminal["outcomes"].values()) == terminal["checked"],
                    f"checked={terminal['checked']} target={target} outcomes={terminal['outcomes']}")
            else:
                if index in QUEUED_CANCEL_INDICES:
                    # 等主作业确已在工作线程上运行，再塞一个排队单并立即取消。
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        primary = request(base, f"sweeps/{job_id}")
                        if primary["state"] == "running":
                            break
                        time.sleep(0.01)
                    reserve_medium = CHALK if medium == FLINT else FLINT
                    reserve = request(base, "sweeps", {"medium": reserve_medium}, 202)
                    reserve_id = reserve["job"]
                    cancelled = request(base, f"sweeps/{reserve_id}/cancel", {})
                    queued_reserves.append({"index": index, "job": reserve_id,
                                            "medium": reserve_medium, "checked": cancelled["checked"]})
                    recent_jobs.append(reserve_id)
                    checks.check(f"第{index:02d}单夹入排队取消（原编号 {reserve_id[:8]}）",
                                 cancelled["state"] == "cancelled" and cancelled["checked"] == 0,
                                 f"state={cancelled['state']} checked={cancelled['checked']}")
                terminal = wait_terminal(base, job_id, 30)
                row.update({
                    "actual_state": terminal["state"], "checked": terminal["checked"],
                    "total": terminal["total"], "outcomes": terminal["outcomes"],
                    "finding_blocks": [item["block"] for item in terminal["findings"]],
                })
                if medium == CHALK:
                    checks.check(f"第{index:02d}单 白垩全扫异常块 11",
                                  terminal["state"] == "complete" and terminal["checked"] == 144
                                  and terminal["outcomes"]["mismatch"] == 1
                                  and any(f["block"] == 11 and f["outcome"] == "mismatch"
                                          for f in terminal["findings"]),
                                  f"outcomes={terminal['outcomes']} blocks={row['finding_blocks']}")
                else:
                    checks.check(f"第{index:02d}单 燧石全扫末块短读 191/7680",
                                  terminal["state"] == "complete" and terminal["checked"] == 192
                                  and terminal["outcomes"]["short"] == 1
                                  and any(f["block"] == 191 and f["outcome"] == "short"
                                          and f["observed_bytes"] == 7680
                                          for f in terminal["findings"]),
                                  f"outcomes={terminal['outcomes']} blocks={row['finding_blocks']}")
            orders.append(row)

        # 60 主单 + 5 个排队取消单都应进入交接台账。
        expected_records = TOTAL_ORDERS + len(queued_reserves)
        deadline = time.monotonic() + 10
        usage = None
        while time.monotonic() < deadline:
            usage = request(base, "handover/usage")
            if usage["records"] >= expected_records:
                break
            time.sleep(0.02)
        checks.check("65 个终态单全部沉淀交接记录", usage["records"] >= expected_records,
                     f"records={usage['records']} cap={usage['cap_bytes']} bytes={usage['records_bytes']}")
        flushed = request(base, "handover/flush", {})
        checks.check("台账同步落盘", flushed["flushed"] is True, f"file_bytes={usage.get('file_bytes')}")

        by_index = {row["index"]: row for row in orders}

        # ---- 新作业挤过 24 单内存窗口后，旧选中单只能凭原编号在台账复核 ----
        for index in ANCHOR_INDICES + CANCEL_PICK_INDICES:
            job_id = by_index[index]["job"]
            missing = request(base, f"sweeps/{job_id}", expected=404)
            checks.check(f"选中单 #{index} 已被挤出在册窗口", missing["error"] == "unknown_sweep",
                         f"sweeps/{job_id[:8]} -> 404 {missing['error']}")
        recent_job = by_index[TOTAL_ORDERS]["job"]
        recent_view = request(base, f"sweeps/{recent_job}")
        checks.check("最新第 60 单仍在在册列表可查", recent_view["state"] == "complete",
                     f"{recent_job[:8]} state={recent_view['state']}")

        selected_anomaly = []
        selected_cancel = []
        anchor_recheck_before = {}
        for index in ANCHOR_INDICES:
            row = by_index[index]
            job_id = row["job"]
            trace = request(base, f"handover/trace/{job_id}")
            record = request(base, f"handover/records/{job_id}")
            recheck = request(base, f"handover/records/{job_id}/recheck", {})
            block = row["finding_blocks"][0]
            proof = request(base, "proofs", {"medium": row["medium"], "first": block, "count": 1})
            live_block = proof["blocks"][0]
            stored = record["findings"][0]
            ok = (trace["disposition"] == "handover_retained"
                  and trace["live"] is None
                  and record["job"] == job_id
                  and record["checked"] == row["checked"]
                  and [f["block"] for f in record["findings"]] == row["finding_blocks"]
                  and recheck["conclusion_unchanged"] is True
                  and live_block["outcome"] == stored["outcome"]
                  and live_block["observed"] == stored["observed"])
            checks.check(f"异常选中单 #{index}（{row['medium']} 块{block}）凭原编号复核一致", ok,
                          f"disposition={trace['disposition']} recheck={recheck['conclusion_unchanged']} "
                          f"live={live_block['outcome']}/{live_block['observed_bytes']}")
            anchor_recheck_before[job_id] = recheck
            selected_anomaly.append({"index": index, "job": job_id, "medium": row["medium"],
                                     "block": block, "outcome": stored["outcome"],
                                     "observed_bytes": stored["observed_bytes"],
                                     "recheck_match": all(e["match"] for e in recheck["evidence"])})

        for index in CANCEL_PICK_INDICES:
            row = by_index[index]
            job_id = row["job"]
            trace = request(base, f"handover/trace/{job_id}")
            record = request(base, f"handover/records/{job_id}")
            recheck = request(base, f"handover/records/{job_id}/recheck", {})
            boundary = record.get("boundary") or {}
            ok = (trace["disposition"] == "handover_retained"
                  and record["state"] == "cancelled"
                  and boundary.get("checked") == row["checked"]
                  and bool(boundary.get("last_group"))
                  and recheck["boundary_invariant"] is True
                  and recheck["conclusion_unchanged"] is True
                  and all(item["match"] for item in recheck["boundary_blocks"]))
            checks.check(f"取消边界选中单 #{index}（{row['medium']} checked={row['checked']}）凭原编号复核",
                          ok, f"boundary_blocks={len(recheck['boundary_blocks'])} "
                              f"invariant={recheck['boundary_invariant']}")
            selected_cancel.append({"index": index, "job": job_id, "medium": row["medium"],
                                    "checked": row["checked"],
                                    "boundary_group_blocks": [b["block"] for b in recheck["boundary_blocks"]],
                                    "recheck_match": recheck["conclusion_unchanged"]})

        # ---- 清理安全演练：作业运行期间清理/释放，不得回收运行作业或改动结论 ----
        install(base, 1, 4, 20)  # 代次 2：每组 4 块、组间 20ms，给守卫作业足够运行窗口
        guard = request(base, "sweeps", {"medium": "copper"}, 202)["job"]
        deadline = time.monotonic() + 15
        guard_view = None
        while time.monotonic() < deadline:
            guard_view = request(base, f"sweeps/{guard}")
            if guard_view["state"] == "running" and guard_view["checked"] >= 4:
                break
            time.sleep(0.01)
        checks.check("安全演练守卫作业已进入运行", guard_view["state"] == "running" and guard_view["checked"] >= 4,
                     f"guard={guard[:8]} checked={guard_view['checked']}")

        disposable = queued_reserves[-1]["job"]
        guard_during_cleanup = []
        for round_index in range(4):
            cleanup = request(base, "handover/cleanup", {})
            guard_during_cleanup.append(request(base, f"sweeps/{guard}"))
            trace_guard = request(base, f"handover/trace/{guard}")
            if round_index == 0:
                released = request(base, f"handover/records/{disposable}/release", {})
                checks.check("手动释放一个排队取消台账记录", released["released"] == disposable,
                             f"usage records={released['usage']['records']}")
                trace_q = request(base, f"handover/trace/{disposable}")
                roster_q = request(base, f"sweeps/{disposable}")
                checks.check("被释放单的台账层给出 manual_release 原因，内存窗口副本不受影响",
                             trace_q["handover_state"] == "manual_release"
                             and trace_q["decisions"][-1]["reason"] == "manual_release"
                             and roster_q["state"] == "cancelled",
                             f"disposition={trace_q['disposition']} handover_state={trace_q['handover_state']} "
                             f"roster_state={roster_q['state']}")
            checks.check(f"清理第 {round_index + 1} 轮期间守卫作业仍在册运行",
                         guard_during_cleanup[-1]["state"] in ("running", "cancelling")
                         and trace_guard["disposition"] == "live_running"
                         and trace_guard["record"] is None,
                         f"sweep_state={guard_during_cleanup[-1]['state']} "
                         f"trace={trace_guard['disposition']} cleanup_removed={len(cleanup['removed'])}")

        guard_final = wait_terminal(base, guard, 30)
        checks.check("守卫作业清理后完整完成且 768 块全部吻合（已发结论未受影响）",
                     guard_final["state"] == "complete" and guard_final["checked"] == 768
                     and guard_final["outcomes"]["matched"] == 768,
                     f"state={guard_final['state']} outcomes={guard_final['outcomes']}")

        anchor_job = by_index[ANCHOR_INDICES[0]]["job"]
        after_recheck = request(base, f"handover/records/{anchor_job}/recheck", {})
        before = anchor_recheck_before[anchor_job]
        before_sig = [(e["block"], e["live_outcome"], e["live_observed"]) for e in before["evidence"]]
        after_sig = [(e["block"], e["live_outcome"], e["live_observed"]) for e in after_recheck["evidence"]]
        checks.check("清理前后异常块结论逐字节不变", before_sig == after_sig
                     and after_recheck["conclusion_unchanged"] is True, f"{after_sig}")

        final_cleanup = request(base, "handover/cleanup", {})
        usage_final = request(base, "handover/usage")
        checks.check("主实例台账始终不超过 256 KiB 配置",
                      usage_final["records_bytes"] <= CAP_BYTES_256K
                      and usage_final["cap_bytes"] == CAP_BYTES_256K,
                      f"records_bytes={usage_final['records_bytes']} cap={usage_final['cap_bytes']}")
        process_end = request(base, "process")
        checks.check("全程未重启服务进程（PID 不变）", process_end["pid"] == pid_start,
                     f"pid {pid_start} -> {process_end['pid']}")

        sampler.stop()
        latency = sampler.stats()
        checks.check("持续抽查交接查询 P95 与最大值均在 250ms 内",
                     latency["errors"] == 0 and latency["p95_ms"] is not None
                     and latency["p95_ms"] <= LATENCY_LIMIT_MS
                     and (latency["max_ms"] or 0) <= LATENCY_LIMIT_MS
                     and latency["over_250_count"] == 0,
                     f"samples={latency['samples']} p50={latency['p50_ms']} p95={latency['p95_ms']} "
                     f"p99={latency['p99_ms']} max={latency['max_ms']} errors={latency['errors']}")
        checks.check("持续抽查期间容量不变量无越界", latency["over_cap_polls"] == 0
                     and (latency["max_records_bytes_observed"] or 0) <= CAP_BYTES_256K,
                     f"max_bytes={latency['max_records_bytes_observed']}")

        return {
            "pid_start": pid_start, "pid_end": process_end["pid"], "run": process_start["run"],
            "policy_editions": [1, 2], "orders": orders, "queued_reserves": queued_reserves,
            "selected_anomaly": selected_anomaly, "selected_cancel": selected_cancel,
            "window": {"pushed_picks": ANCHOR_INDICES + CANCEL_PICK_INDICES,
                       "recent_job": recent_job, "recent_state": recent_view["state"]},
            "guard": {"job": guard, "final": {"state": guard_final["state"], "checked": guard_final["checked"],
                                              "outcomes": guard_final["outcomes"]}},
            "released_disposable": disposable,
            "latency": latency, "usage_final": usage_final,
            "cleanup_final_removed": final_cleanup["removed"],
        }
    finally:
        sampler.stop()


def run_restart_phase(home, anchor_job, checks):
    with instance(home, read_ms=READ_MS,
                  extra_args=[f"--handover-cap-bytes={CAP_BYTES_256K}", "--handover-ttl-seconds=0"]) as base:
        process = request(base, "process")
        usage = None
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            usage = request(base, "handover/usage")
            if usage["records"] >= 64:
                break
            time.sleep(0.02)
        trace = request(base, f"handover/trace/{anchor_job}")
        file_bytes = (Path(home) / "handover.json").stat().st_size
        cli = subprocess.run([sys.executable, "-m", "anvilgap.handover", "--home", str(home), "usage"],
                             cwd=str(ROOT), capture_output=True, text=True, timeout=15)
        cli_ok = cli.returncode == 0 and json.loads(cli.stdout)["records"] >= 64
        checks.check("同目录重启新进程后台账留存可查（交接班跨进程）",
                     usage["records"] >= 64 and trace["disposition"] == "handover_retained"
                     and trace["live"] is None,
                     f"records={usage['records']} trace={trace['disposition']} pid={process['pid']}")
        checks.check("离线 CLI 可检查实际占用", cli_ok, cli.stdout.strip()[:200] or cli.stderr.strip()[:200])
        checks.check("usage 报告的 file_bytes 与磁盘文件一致", usage["file_bytes"] == file_bytes,
                     f"api={usage['file_bytes']} stat={file_bytes}")
        return {"pid": process["pid"], "records": usage["records"], "file_bytes": file_bytes,
                "anchor_disposition": trace["disposition"], "cli_stdout": json.loads(cli.stdout) if cli_ok else None}


def run_capacity_phase(checks):
    with medium_home() as home:
        with instance(home, read_ms=0,
                      extra_args=["--handover-cap-bytes", "4096", "--handover-ttl-seconds", "0"]) as base:
            sampler = LatencySampler(base, [])
            sampler.start()
            plan = [CHALK, FLINT] * 4 + ["copper"] * 6 + [CHALK] * 3 + [FLINT] * 3  # 24 单混合
            steps = []
            for number, medium in enumerate(plan, 1):
                job_id = request(base, "sweeps", {"medium": medium}, 202)["job"]
                terminal = wait_terminal(base, job_id, 40)
                usage = request(base, "handover/usage")
                steps.append({"n": number, "medium": medium, "job": job_id,
                               "state": terminal["state"], "records": usage["records"],
                               "records_bytes": usage["records_bytes"],
                               "evicted": usage["counters"].get("evicted_capacity", 0)})
                if usage["records_bytes"] > usage["cap_bytes"]:
                    raise AssertionError(f"容量不变量被破坏：{usage['records_bytes']} > {usage['cap_bytes']}")
            usage = request(base, "handover/usage")
            audit = request(base, "handover/audit?limit=200")["entries"]
            evictions = [entry for entry in audit if entry.get("reason") == "capacity_evicted"]
            example = evictions[0] if evictions else None
            first_job = steps[0]["job"]
            # 再来一批突发写入，抽查器持续轮询容量；36 单后首单也已离开 24 单内存窗口。
            burst = []
            for number in range(12):
                medium = [CHALK, FLINT, "copper"][number % 3]
                job_id = request(base, "sweeps", {"medium": medium}, 202)["job"]
                wait_terminal(base, job_id, 40)
                burst.append(job_id)
            usage = request(base, "handover/usage")
            trace_first = request(base, f"handover/trace/{first_job}")
            roster_first = request(base, f"sweeps/{first_job}", expected=404)
            sampler.stop()
            latency = sampler.stats()
            checks.check("4 KiB 小上限下 36 单持续写入，records_bytes 始终不超过配置",
                         usage["records_bytes"] <= 4096 and latency["over_cap_polls"] == 0,
                         f"final_bytes={usage['records_bytes']} cap={usage['cap_bytes']} polls_over={latency['over_cap_polls']}")
            checks.check("容量占满时产生可核对的 capacity_evicted 审计原因",
                         usage["counters"].get("evicted_capacity", 0) > 0 and bool(evictions)
                         and all(entry.get("bytes", 0) > 0 and entry.get("job") for entry in evictions),
                         f"evictions={usage['counters'].get('evicted_capacity')} example="
                         f"{json.dumps(example, ensure_ascii=False) if example else None}")
            checks.check("被容量淘汰且挤出内存窗口的早期单可经 trace 查到淘汰原因",
                         trace_first["disposition"] == "capacity_evicted"
                         and trace_first["handover_state"] == "capacity_evicted"
                         and trace_first["decisions"][-1]["reason"] == "capacity_evicted"
                         and roster_first["error"] == "unknown_sweep",
                         f"first={first_job[:8]} disposition={trace_first['disposition']} "
                         f"handover_state={trace_first['handover_state']} roster={roster_first['error']}")
            checks.check("容量演练期间交接查询仍在 250ms 内",
                         latency["errors"] == 0 and (latency["max_ms"] or 0) <= LATENCY_LIMIT_MS,
                         f"p95={latency['p95_ms']} max={latency['max_ms']} samples={latency['samples']}")
            return {"home": str(home), "cap_bytes": 4096, "plan": plan, "steps": steps, "burst": burst,
                    "usage_final": usage, "eviction_count": usage["counters"].get("evicted_capacity", 0),
                    "eviction_example": example, "first_trace": trace_first["disposition"],
                    "latency": latency}


def run_expiry_phase(checks):
    with medium_home() as home:
        with instance(home, read_ms=0,
                      extra_args=["--handover-cap-bytes", str(CAP_BYTES_256K),
                                  "--handover-ttl-seconds", "2"]) as base:
            jobs = []
            for medium in (CHALK, FLINT, CHALK):
                job_id = request(base, "sweeps", {"medium": medium}, 202)["job"]
                wait_terminal(base, job_id, 40)
                jobs.append(job_id)
            usage = request(base, "handover/usage")
            traces_before = [request(base, f"handover/trace/{job}")["disposition"] for job in jobs]
            time.sleep(2.6)
            cleanup = request(base, "handover/cleanup", {})
            expired = [item for item in cleanup["removed"] if item["reason"] == "ttl_expired"]
            traces_after = [request(base, f"handover/trace/{job}") for job in jobs]
            roster_states = [request(base, f"sweeps/{job}")["state"] for job in jobs]
            new_job = request(base, "sweeps", {"medium": CHALK}, 202)["job"]
            wait_terminal(base, new_job, 40)
            second_cleanup = request(base, "handover/cleanup", {})
            new_trace = request(base, f"handover/trace/{new_job}")
            checks.check("TTL 2 秒到期后清理给出 ttl_expired 原因并移除 3 条台账记录",
                         len(expired) == 3
                         and all(t["handover_state"] == "ttl_expired"
                                 and t["decisions"][-1]["reason"] == "ttl_expired"
                                 for t in traces_after),
                         f"before={traces_before} expired={len(expired)} "
                         f"handover_state={[t['handover_state'] for t in traces_after]}")
            checks.check("到期只清理交接台账，内存在册窗口中的同批作业仍可查（两层独立）",
                         all(state in ("complete", "cancelled", "failed") for state in roster_states)
                         and all(t["disposition"] == "live_roster" for t in traces_after),
                         f"roster_states={roster_states} dispositions={[t['disposition'] for t in traces_after]}")
            checks.check("到期后新作业不受影响，再次清理无到期误删",
                         new_trace["disposition"] == "handover_retained"
                         and not [item for item in second_cleanup["removed"] if item["reason"] == "ttl_expired"],
                         f"new={new_job[:8]} disposition={new_trace['disposition']}")
            return {"home": str(home), "ttl_seconds": 2, "jobs": jobs, "expired": expired,
                    "traces_after": [{"job": t["job"], "disposition": t["disposition"],
                                      "handover_state": t["handover_state"], "reason": t["reason"]}
                                     for t in traces_after],
                    "roster_states": roster_states,
                    "new_job": new_job, "usage_after": request(base, "handover/usage")}


def write_markdown_report(report):
    lines = [
        "# 砧隙交接班留存 · 60 单对照演练报告",
        "",
        f"- 生成时间：{report['generated_at']}",
        f"- 环境：{report['environment']['platform']} / Python {report['environment']['python']} / {report['environment']['cpu_count']} 核",
        f"- 配置：{report['config']['total_orders']} 单（奇数 chalk 白垩、偶数 flint 燧石），"
        f"读组 {report['config']['slice_blocks']} 块，read-ms={report['config']['read_ms']}，"
        f"台账上限 {report['config']['cap_bytes'] // 1024} KiB，查询 SLA {report['config']['latency_limit_ms']:.0f} ms",
        f"- 总体结论：**{'全部通过' if report['overall_ok'] else '存在失败'}**"
        f"（{sum(1 for c in report['checks'] if c['ok'])}/{len(report['checks'])} 项检查）",
        "",
        "## 选中单凭原编号复核",
        "",
        "| 序号 | 介质 | 原编号 | 异常/边界 | 复核 |",
        "| --- | --- | --- | --- | --- |",
    ]
    main = report.get("main", {})
    for item in main.get("selected_anomaly", []):
        lines.append(f"| #{item['index']} | {item['medium']} | `{item['job']}` | 块 {item['block']} {item['outcome']}（{item['observed_bytes']} B） | "
                     f"{'一致' if item['recheck_match'] else '不一致'} |")
    for item in main.get("selected_cancel", []):
        lines.append(f"| #{item['index']} | {item['medium']} | `{item['job']}` | 取消边界 checked={item['checked']}，"
                     f"末组块 {item['boundary_group_blocks']} | {'一致' if item['recheck_match'] else '不一致'} |")
    lat = main.get("latency", {})
    if lat:
        lines += [
            "",
            "## 持续抽查查询延迟（handover 只读接口）",
            "",
            f"样本 {lat['samples']} 次，错误 {lat['errors']}；"
            f"p50={lat['p50_ms']} ms，p95={lat['p95_ms']} ms，p99={lat['p99_ms']} ms，max={lat['max_ms']} ms；"
            f"超过 250 ms：{lat['over_250_count']} 次；容量轮询越界 {lat['over_cap_polls']} 次。",
            "",
            f"主实例终态台账占用 {main['usage_final']['records_bytes']} / {main['usage_final']['cap_bytes']} 字节；"
            f"PID {main['pid_start']}→{main['pid_end']}（未重启）；守卫铜盘作业 "
            f"{main['guard']['job'][:8]} 清理后 {main['guard']['final']['state']} "
            f"{main['guard']['final']['checked']} 块全吻合。",
        ]
    restart = report.get("restart")
    if restart:
        lines += ["", "## 跨进程重启留存", "",
                  f"同目录新进程 PID {restart['pid']} 载入 {restart['records']} 条记录，"
                  f"磁盘文件 {restart['file_bytes']} B，选中单去向 {restart['anchor_disposition']}；离线 CLI 可用。"]
    cap = report.get("capacity_drill")
    if cap:
        ex = cap.get("eviction_example") or {}
        lines += ["", "## 容量占满演练（4 KiB 上限，36 单）", "",
                  f"容量淘汰 {cap['eviction_count']} 次，终态 {cap['usage_final']['records_bytes']}/4096 字节；"
                  f"首单 trace={cap['first_trace']}。",
                  f"示例淘汰审计：seq={ex.get('seq')} job=`{ex.get('job')}` reason={ex.get('reason')} "
                  f"bytes={ex.get('bytes')} trigger={ex.get('trigger')}。"]
    exp = report.get("expiry_drill")
    if exp:
        lines += ["", "## 到期演练（TTL 2 秒）", "",
                  f"清理移除 {len(exp['expired'])} 条 ttl_expired 记录；"
                  f"台账层去向 {[t['handover_state'] for t in exp['traces_after']]}；"
                  f"同批作业内存窗口状态 {exp['roster_states']}（两层独立）；新作业保留正常。"]
    lines += ["", "## 全部检查项", "", "| 检查 | 结果 | 详情 |", "| --- | --- | --- |"]
    for check in report["checks"]:
        detail = (check.get("detail") or "").replace("|", "\\|")
        if len(detail) > 220:
            detail = detail[:217] + "…"
        lines.append(f"| {check['name']} | {'PASS' if check['ok'] else 'FAIL'} | {detail} |")
    if report.get("fatal"):
        lines += ["", f"## 致命错误", "", f"```", report["fatal"], report.get("traceback", ""), "```"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=REPORT_PATH, help="JSON 报告输出路径")
    args = parser.parse_args()
    checks = Checks()
    report = {
        "title": "砧隙交接班留存 60 单对照演练",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "environment": {"python": sys.version.split()[0], "platform": platform.platform(),
                        "machine": platform.machine(), "cpu_count": os.cpu_count()},
        "config": {"total_orders": TOTAL_ORDERS, "slice_blocks": SLICE_BLOCKS, "read_ms": READ_MS,
                   "cap_bytes": CAP_BYTES_256K, "latency_limit_ms": LATENCY_LIMIT_MS,
                   "running_cancel_indices": sorted(RUNNING_CANCEL),
                   "queued_cancel_indices": QUEUED_CANCEL_INDICES,
                   "anchor_indices": ANCHOR_INDICES, "cancel_pick_indices": CANCEL_PICK_INDICES},
        "checks": checks.items,
    }
    fatal = None
    try:
        with medium_home() as home_main:
            report["main_home"] = str(home_main)
            with instance(home_main, read_ms=READ_MS,
                          extra_args=[f"--handover-cap-bytes={CAP_BYTES_256K}",
                                      "--handover-ttl-seconds=0"]) as base:
                report["main"] = run_main_phase(base, checks)
            report["restart"] = run_restart_phase(home_main, report["main"]["selected_anomaly"][0]["job"], checks)
        report["capacity_drill"] = run_capacity_phase(checks)
        report["expiry_drill"] = run_expiry_phase(checks)
    except Exception as exc:  # 保留现场信息并以失败退出
        import traceback
        fatal = f"{type(exc).__name__}: {exc}"
        report["fatal"] = fatal
        report["traceback"] = traceback.format_exc()
        print(f"[FATAL] {fatal}", flush=True)
        print(traceback.format_exc(), flush=True)

    report["checks"] = checks.items
    report["overall_ok"] = checks.ok and fatal is None
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown_path = args.report.with_suffix(".md")
    markdown_path.write_text(write_markdown_report(report), encoding="utf-8")
    print("\n===== 演练摘要 =====")
    print(f"检查项 {len(checks.items)}，通过 {sum(1 for c in checks.items if c['ok'])}，"
          f"结论：{'全部通过' if report['overall_ok'] else '存在失败'}")
    if "main" in report:
        lat = report["main"]["latency"]
        print(f"交接查询延迟(ms) p50={lat['p50_ms']} p95={lat['p95_ms']} p99={lat['p99_ms']} max={lat['max_ms']} "
              f"samples={lat['samples']} 超250ms={lat['over_250_count']}")
        print(f"台账终态占用 {report['main']['usage_final']['records_bytes']} / "
              f"{report['main']['usage_final']['cap_bytes']} 字节；"
              f"PID {report['main']['pid_start']} -> {report['main']['pid_end']}")
    if "capacity_drill" in report:
        cap = report["capacity_drill"]
        print(f"容量演练：淘汰 {cap['eviction_count']} 次，终态 "
              f"{cap['usage_final']['records_bytes']}/4096 字节")
    if "expiry_drill" in report:
        exp = report["expiry_drill"]
        print(f"到期演练：TTL 移除 {len(exp['expired'])} 单，trace  disposition="
              f"{[t['disposition'] for t in exp['traces_after']]}")
    print(f"报告已写入 {args.report}")
    print(f"交接摘要已写入 {markdown_path}")
    return 0 if report["overall_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
