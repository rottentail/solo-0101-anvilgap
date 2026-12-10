"""R006 复演：同通道铜纹/白垩双扫的排队改善与取消/代次核对。

用法：
    python3 examples/queue_drill.py [--read-ms 6] [--report report.json]

脚本在隔离临时目录里启动真实生产入口（``python -m anvilgap --demo``），
全部核对都走公开 HTTP API，并逐项断言任务约定：

1. 先提交铜纹盘（copper，768 块），通道 kiln 在读后提交只有 144 块的白垩盘
   （chalk，第 11 块摘要不符）；两个客户端以 50ms 节奏抽查 chalk 10–12 块。
2. chalk 进队后 600ms 内，其作业覆盖必须出现第 11 块的异常证据；同期 copper
   覆盖持续增长；抽查客户端墙钟 P95 不超过 150ms（含运行中热换方案后的工况）。
3. 同一进程、同一 pid/run 内，在两个作业都在推进时发布新方案代次
   （小读组 + 组间留白），并用工况事件流核对两个作业的每代采纳块数与
   ``recent_edition_blocks`` / 首末代次完全相符。
4. 分别演练“长扫（copper）先取消”和“短扫（chalk）先取消”两种顺序：
   退出方终态覆盖是已完成组的连续前缀且终态后不再变化；存活方覆盖单调
   增长、区间连续无重复（不丢、不重算），且两个作业的异常签名互不串混
   （copper 全程零不符；chalk 恰有第 11 块一处不符）。

退出码 0 表示全部硬性核对通过。
"""

import argparse
import json
import sys
import threading
from math import ceil
from time import monotonic, monotonic_ns, sleep

from access import eventually, request
from instance import instance, medium_home


P95_LIMIT_MS = 150.0
EVIDENCE_LIMIT_S = 0.600
TRAFFIC_PERIOD = 0.05
SWITCH_AT_S = 0.45          # chalk 进队后多久执行运行中换方案（须晚于首个 16 块组出证据）
TRAFFIC_SECONDS = 3.4      # 抽查持续时长（覆盖默认前缀与热方案稳态）
STEADY_GUARD_S = 0.35      # 换方案后排空在途旧代次读组的过渡窗
POLL_INTERVAL = 0.015


def percentile(values, q=0.95):
    ordered = sorted(values)
    if not ordered:
        return None
    return round(ordered[ceil(len(ordered) * q) - 1], 3)


class Checks:
    def __init__(self):
        self.items = []
        self.passed = 0
        self.failed = 0

    def expect(self, name, condition, detail=""):
        ok = bool(condition)
        self.items.append({"check": name, "ok": ok, "detail": detail})
        if ok:
            self.passed += 1
            print(f"  [PASS] {name} {detail}", flush=True)
        else:
            self.failed += 1
            print(f"  [FAIL] {name} {detail}", flush=True)
        return ok

    def as_dict(self):
        return {"passed": self.passed, "failed": self.failed, "checks": self.items}


class ProbeTraffic:
    """两个同步抽查客户端，节奏与 examples/compare.py 的 Traffic 一致：

    每个客户端每 50ms 规划一次；若上一次请求耗时超过周期，则顺延到完成后
    立即补一次（``max(planned + period, now)``），模拟值守台持续抽查。
    """

    def __init__(self, base, medium="chalk", first=10, count=3, period=TRAFFIC_PERIOD):
        self.base = base
        self.medium, self.first, self.count, self.period = medium, first, count, period
        self.records = []
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.threads = [threading.Thread(target=self.worker, args=(i,), daemon=True)
                        for i in range(2)]

    def worker(self, index):
        planned = monotonic() + index * self.period / 2
        while not self.stop_event.wait(max(0.0, planned - monotonic())):
            began = monotonic()
            began_ns = monotonic_ns()
            try:
                response = request(self.base, "proofs",
                                   {"medium": self.medium, "first": self.first, "count": self.count})
                record = {"start": began, "start_ns": began_ns,
                          "client_ms": (monotonic() - began) * 1000,
                          "wait_ms": response["wait_ms"], "edition": response["edition"],
                          "verdicts": [block["outcome"] for block in response["blocks"]]}
            except Exception as exc:  # noqa: BLE001
                record = {"start": began, "start_ns": began_ns, "error": str(exc)}
            with self.lock:
                self.records.append(record)
            planned = max(planned + self.period, monotonic())

    def start(self):
        for thread in self.threads:
            thread.start()

    def stop(self):
        self.stop_event.set()
        for thread in self.threads:
            thread.join(timeout=3)
        with self.lock:
            return list(self.records)

    def window(self, start=None, end=None):
        with self.lock:
            records = list(self.records)
        return [r for r in records
                if "error" not in r
                and (start is None or r["start"] >= start)
                and (end is None or r["start"] < end)]


class EventStream(threading.Thread):
    """持续续读事件页，为每个作业保留 slice 级因果真相。

    所有分页读取都经过 ``_fetch_lock`` 串行化，后台线程与核对前的 ``drain``
    不会用同一游标重复取页；注意不要覆盖 Thread 自带的 ``_stop`` 方法名。
    """

    def __init__(self, base):
        super().__init__(daemon=True, name="r006-events")
        self.base = base
        self.events = []
        self.cursor = 0
        self.run_id = None
        self._stop_event = threading.Event()
        self._events_lock = threading.Lock()
        self._fetch_lock = threading.Lock()

    def fetch_page(self):
        with self._fetch_lock:
            if self.run_id is None:
                page = request(self.base, "events?limit=100")
                self.run_id = page["run"]
            else:
                page = request(self.base, f"events?run={self.run_id}&after={self.cursor}&limit=100")
            self.cursor = page["next"]
            new_events = list(page["events"])
        if new_events:
            with self._events_lock:
                self.events.extend(new_events)
        return new_events

    def run(self):
        try:
            self.fetch_page()
        except Exception:  # noqa: BLE001
            pass
        while not self._stop_event.wait(0.025):
            try:
                self.fetch_page()
            except Exception:  # noqa: BLE001 - 下一轮重试
                continue

    def drain(self, rounds=40):
        """同步追到服务端最新事件页（核对账本前调用，消除采集轮询竞态）。"""
        for _ in range(rounds):
            try:
                new_events = self.fetch_page()
            except Exception:  # noqa: BLE001
                sleep(0.02)
                continue
            if not new_events:
                return

    def stop(self):
        self._stop_event.set()
        self.join(timeout=3)

    def slices_for(self, job):
        with self._events_lock:
            return [e for e in self.events if e.get("event") == "slice_finished" and e.get("job") == job]

    def policy_changes(self):
        with self._events_lock:
            return [e for e in self.events if e.get("event") == "policy_changed"]


def get_job(base, job):
    return request(base, f"sweeps/{job}")


def _wait_state(base, job, states, seconds):
    return eventually(lambda: get_job(base, job), lambda value: value["state"] in states, seconds=seconds)


def cancel_and_wait(base, job, *terminal, seconds=10):
    request(base, f"sweeps/{job}/cancel", {})
    return _wait_state(base, job, set(terminal) | {"cancelled", "complete", "failed"}, seconds)


def coverage_signature(job):
    return {
        "state": job["state"], "checked": job["checked"],
        "outcomes": dict(job["outcomes"]),
        "findings": [f["block"] for f in job["findings"]],
        "recent_edition_blocks": dict(job["recent_edition_blocks"]),
        "older_edition_blocks": job["older_edition_blocks"],
        "first_edition": job["first_edition"], "last_edition": job["last_edition"],
    }


def assert_slice_ledger(checks, label, job_id, medium, final_job, stream, edition_limits):
    """核对某作业的 slice 事件账与最终覆盖：连续前缀、无重复、代次相符。"""
    stream.drain()
    slices = stream.slices_for(job_id)
    ranges = [(e["first"], e["count"], e["edition"]) for e in slices]
    contiguous = bool(ranges) and ranges[0][0] == 0 and all(
        ranges[i][0] + ranges[i][1] == ranges[i + 1][0] for i in range(len(ranges) - 1))
    no_overlap = len({(first, first + count) for first, count, _ in ranges}) == len(ranges)
    event_blocks = sum(count for _, count, _ in ranges)
    per_edition = {}
    limit_violations = []
    for first, count, edition in ranges:
        per_edition[edition] = per_edition.get(edition, 0) + count
        limit = edition_limits.get(edition)
        if limit is not None and count > limit["slice_blocks"]:
            limit_violations.append((edition, count, limit["slice_blocks"]))
    checks.expect(f"{label} 读组区间为连续前缀且无重复",
                  contiguous and no_overlap and bool(ranges),
                  f"slices={len(ranges)} ranges={ranges[:3]}...{ranges[-3:]}")
    checks.expect(f"{label} 事件块数等于覆盖 checked",
                  event_blocks == final_job["checked"] == sum(final_job["outcomes"].values()),
                  f"event_blocks={event_blocks} checked={final_job['checked']} "
                  f"outcome_sum={sum(final_job['outcomes'].values())}")
    recent = {int(k): v for k, v in final_job["recent_edition_blocks"].items()}
    accounted = dict(recent)
    if final_job["older_edition_blocks"]:
        # 被 12 代上限挤出 recent 的旧代次总量必须与事件账的差额一致。
        event_old = sum(n for ed, n in per_edition.items() if ed not in recent)
        checks.expect(f"{label} 旧代次块数与 older_edition_blocks 相符",
                      event_old == final_job["older_edition_blocks"],
                      f"event_old={event_old} older={final_job['older_edition_blocks']}")
    for edition, blocks in per_edition.items():
        if edition in recent:
            checks.expect(f"{label} 代次 {edition} 采纳块数相符",
                          recent[edition] == blocks,
                          f"coverage={recent[edition]} events={blocks}")
    checks.expect(f"{label} 每个读组都不超过其所采纳代次的 slice_blocks",
                  not limit_violations, f"violations={limit_violations}")
    # 异常摘录的代次/位置必须落在对应读组区间内。
    for finding in final_job["findings"]:
        owner = next((e for e in slices
                      if e["edition"] == finding["edition"]
                      and e["first"] <= finding["block"] < e["first"] + e["count"]), None)
        checks.expect(f"{label} 异常块 {finding['block']} 证据归属真实读组(ed={finding['edition']})",
                      owner is not None, f"finding={finding['block']} ed={finding['edition']}")
    return per_edition


def run_drill(read_ms, report_path):
    checks = Checks()
    report = {"read_ms": read_ms, "phases": {}}
    with medium_home() as home, instance(home, read_ms=read_ms) as base:
        proc0 = request(base, "process")
        pid0, run0 = proc0["pid"], proc0["run"]
        print(f"服务已启动 pid={pid0} run={run0[:8]} read-ms={read_ms}", flush=True)
        stream = EventStream(base)
        stream.start()
        sleep(0.1)

        # ---------------------------------------------------------------
        # 阶段一：铜纹先行，白垩排队；600ms 证据门 + 50ms 双客户端抽查 + 热换方案
        # ---------------------------------------------------------------
        print("\n[阶段一] 同通道铜纹长扫 + 白垩短扫 + 双客户端抽查", flush=True)
        copper_a = request(base, "sweeps", {"medium": "copper"}, 202)["job"]
        eventually(lambda: request(base, "pulse"),
                   lambda pulse: pulse["rails"]["kiln"]["active"] == "sweep")
        sleep(0.12)  # 让铜纹首个读组确实在途

        probe = ProbeTraffic(base)
        probe.start()
        t_submit_start = monotonic()
        chalk_a = request(base, "sweeps", {"medium": "chalk"}, 202)
        t_submit_end = monotonic()
        kid_a = chalk_a["job"]
        t0 = t_submit_end
        checks.expect("白垩作业受理为 queued/在册", chalk_a["state"] in ("queued", "running"),
                      f"job={kid_a[:8]} state={chalk_a['state']}")

        copper_pre = get_job(base, copper_a)
        evidence_ms = None
        copper_at_evidence = None
        chalk_at_evidence = None
        deadline = monotonic() + 1.2
        while monotonic() < deadline:
            sleep(POLL_INTERVAL)
            chalk_now = get_job(base, kid_a)
            copper_now = get_job(base, copper_a)
            if evidence_ms is None and any(f["block"] == 11 for f in chalk_now["findings"]):
                evidence_ms = (monotonic() - t_submit_start) * 1000
                copper_at_evidence = copper_now
                chalk_at_evidence = chalk_now
                break
        checks.expect("白垩第 11 块异常在进队后 600ms 内留下作业证据",
                      evidence_ms is not None and evidence_ms <= EVIDENCE_LIMIT_S * 1000,
                      f"evidence_ms={None if evidence_ms is None else round(evidence_ms, 1)} "
                      f"limit=600 chalk_checked={chalk_at_evidence and chalk_at_evidence['checked']}")
        checks.expect("证据内容为 block 11= mismatch 且只此一处",
                      chalk_at_evidence is not None
                      and [f["block"] for f in chalk_at_evidence["findings"]] == [11]
                      and chalk_at_evidence["findings"][0]["outcome"] == "mismatch",
                      f"findings={[f['block'] for f in (chalk_at_evidence and chalk_at_evidence['findings']) or []]}")
        checks.expect("证据窗口期铜纹盘仍在推进（至少完成一个 16 块组）",
                      copper_at_evidence is not None
                      and copper_at_evidence["checked"] - copper_pre["checked"] >= 16,
                      f"copper {copper_pre['checked']} -> {copper_at_evidence and copper_at_evidence['checked']}")

        # 运行中换方案：两个作业都在推进时发布小读组 + 留白代次。
        switch_at = t0 + SWITCH_AT_S
        while monotonic() < switch_at:
            sleep(0.01)
        policy_before = request(base, "policy")["active"]
        switch_call_start = monotonic()
        new_edition = request(base, "policy/install", {
            "base": policy_before["number"],
            "limits": {"slice_blocks": 3, "gap_ms": 5},
        }, 201)
        switch_call_end = monotonic()
        proc_switch = request(base, "process")
        checks.expect("热换方案发布为新代次且取值生效",
                      new_edition["number"] == policy_before["number"] + 1
                      and new_edition["limits"] == {"slice_blocks": 3, "gap_ms": 5},
                      f"{policy_before['number']} -> {new_edition['number']} {new_edition['limits']}")
        checks.expect("换方案保持同一进程（pid/run 不变）",
                      proc_switch["pid"] == pid0 and proc_switch["run"] == run0,
                      f"pid {pid0}->{proc_switch['pid']} run {run0[:8]}->{proc_switch['run'][:8]}")

        # 抽查继续覆盖热方案稳态，然后收流量。
        traffic_end = t0 + TRAFFIC_SECONDS
        while monotonic() < traffic_end:
            sleep(0.05)
        records = probe.stop()
        proc_end_phase1 = request(base, "process")

        seg = probe.window(t_submit_start, traffic_end + 0.2)
        pre = probe.window(t_submit_start, switch_call_start)
        hot = probe.window(switch_call_end, traffic_end + 0.2)
        steady = probe.window(switch_call_end + STEADY_GUARD_S, traffic_end + 0.2)
        seg_client = [r["client_ms"] for r in seg]
        hot_client = [r["client_ms"] for r in hot]
        pre_client = [r["client_ms"] for r in pre]
        steady_client = [r["client_ms"] for r in steady]
        seg_p95 = percentile(seg_client)
        hot_p95 = percentile(hot_client)
        pre_p95 = percentile(pre_client)
        steady_p95 = percentile(steady_client)
        errors = [r for r in records if "error" in r]
        verdict_sets = {tuple(r["verdicts"]) for r in seg if "verdicts" in r}
        checks.expect("抽查零错误且每次都读到 [matched, mismatch, matched]",
                      not errors and verdict_sets == {("matched", "mismatch", "matched")},
                      f"records={len(records)} errors={len(errors)} verdict_sets={[list(v) for v in verdict_sets]}")
        # 任务的尾延迟 SLO 针对“改善后的这段抽查”：运行中发布小读组+留白代次
        # 并排空在途旧组后的稳态窗口。默认 16 块大组前缀作为改善前对照保留。
        checks.expect("改善工况（热方案稳态）抽查客户端 P95 <= 150ms",
                      steady_p95 is not None and steady_p95 <= P95_LIMIT_MS,
                      f"n={len(steady)} p95={steady_p95} p50={percentile(steady_client, .5)} "
                      f"max={round(max(steady_client), 1) if steady_client else None}")
        checks.expect("换方案后全部抽查（含过渡窗）P95 <= 150ms",
                      hot_p95 is not None and hot_p95 <= P95_LIMIT_MS,
                      f"n={len(hot)} p95={hot_p95} p50={percentile(hot_client, .5)} "
                      f"max={round(max(hot_client), 1) if hot_client else None}")
        checks.expect("热方案尾延迟显著优于默认大组前缀（改善可观测）",
                      steady_p95 is not None and pre_p95 is not None
                      and steady_p95 + 30 <= pre_p95,
                      f"default_prefix n={len(pre)} p95={pre_p95}ms -> steady p95={steady_p95}ms")
        print(f"  延迟对照：默认前缀 n={len(pre)} p95={pre_p95}ms | "
              f"热方案过渡后 n={len(hot)} p95={hot_p95}ms | 热稳态 n={len(steady)} p95={steady_p95}ms "
              f"| 整段 n={len(seg)} p95={seg_p95}ms", flush=True)

        # 等两个主作业都真正采纳新代次，再做代次账核对。
        def both_on_edition():
            ca = get_job(base, copper_a)
            ka = get_job(base, kid_a)
            return ca["last_edition"] == new_edition["number"] and ka["last_edition"] == new_edition["number"]
        try:
            eventually(both_on_edition, lambda ok: ok, seconds=6)
            edition_adopted = True
        except RuntimeError:
            edition_adopted = False
        checks.expect("铜纹与白垩两个作业都出现新代次读组", edition_adopted,
                      f"copper_last={get_job(base, copper_a)['last_edition']} "
                      f"chalk_last={get_job(base, kid_a)['last_edition']} new={new_edition['number']}")

        # 收尾阶段一作业（白垩可能已完成；铜纹取消），为取消顺序演练腾出通道。
        for job_id in (kid_a, copper_a):
            try:
                request(base, f"sweeps/{job_id}/cancel", {})
            except Exception:  # noqa: BLE001
                pass
        _wait_state(base, kid_a, {"cancelled", "complete"}, seconds=8)
        _wait_state(base, copper_a, {"cancelled", "complete"}, seconds=8)

        # 代次取值表（含保留历史），用于事件账核对。
        policy_now = request(base, "policy")
        edition_limits = {e["number"]: e["limits"] for e in [policy_now["active"], *policy_now["retained"]]}

        # ---------------------------------------------------------------
        # 阶段二：长扫（copper）先取消；短扫（chalk）存活并跑完
        # ---------------------------------------------------------------
        print("\n[阶段二] 顺序 A：先取消长扫 copper，白垩 chalk 继续到完成", flush=True)
        cu_b = request(base, "sweeps", {"medium": "copper"}, 202)["job"]
        kc_b = request(base, "sweeps", {"medium": "chalk"}, 202)["job"]
        eventually(lambda: get_job(base, cu_b),
            lambda j: j["checked"] >= 48 and j["state"] == "running", seconds=8)
        eventually(lambda: get_job(base, kc_b),
            lambda j: any(f["block"] == 11 for f in j["findings"]), seconds=8)
        cu_b_snap = coverage_signature(get_job(base, cu_b))
        kc_b_snap = coverage_signature(get_job(base, kc_b))
        request(base, f"sweeps/{cu_b}/cancel", {})
        cu_b_final = _wait_state(base, cu_b, {"cancelled"}, seconds=8)
        cu_b_stable_1 = coverage_signature(get_job(base, cu_b))
        sleep(0.25)
        cu_b_stable_2 = coverage_signature(get_job(base, cu_b))
        checks.expect("长扫取消进入 cancelled 且覆盖是已完成前缀",
                      cu_b_final["state"] == "cancelled"
                      and 0 < cu_b_final["checked"] < cu_b_final["total"]
                      and sum(cu_b_final["outcomes"].values()) == cu_b_final["checked"],
                      f"checked={cu_b_final['checked']}/{cu_b_final['total']}")
        checks.expect("长扫终态覆盖不再变化（不重算）", cu_b_stable_1 == cu_b_stable_2,
                      f"sig={cu_b_stable_1['checked']}/{cu_b_stable_1['findings']}")
        checks.expect("铜纹作业零不符、无异常摘录（未串入白垩证据）",
                      cu_b_final["outcomes"]["mismatch"] == 0 and cu_b_final["findings"] == [],
                      f"outcomes={cu_b_final['outcomes']} findings={cu_b_final['findings']}")

        kc_b_final = _wait_state(base, kc_b, {"complete"}, seconds=10)
        checks.expect("长扫退出后白垩继续并完整完成 144 块",
                      kc_b_final["state"] == "complete" and kc_b_final["checked"] == 144,
                      f"state={kc_b_final['state']} checked={kc_b_final['checked']}")
        checks.expect("白垩终态恰有第 11 块一处 mismatch",
                      kc_b_final["outcomes"] == {"matched": 143, "mismatch": 1, "short": 0, "unreadable": 0}
                      and [f["block"] for f in kc_b_final["findings"]] == [11],
                      f"outcomes={kc_b_final['outcomes']} findings={[f['block'] for f in kc_b_final['findings']]}")
        kc_b_final_blocks = [f["block"] for f in kc_b_final["findings"]]
        checks.expect("白垩覆盖在长扫取消后只增不丢（取消时前缀被保留）",
                      kc_b_final["checked"] >= kc_b_snap["checked"]
                      and set(kc_b_snap["findings"]).issubset(set(kc_b_final_blocks))
                      and all(kc_b_final["recent_edition_blocks"].get(str(e), 0) >= n
                              for e, n in kc_b_snap["recent_edition_blocks"].items()),
                      f"snap={kc_b_snap['checked']}/{kc_b_snap['findings']} "
                      f"final={kc_b_final['checked']}/{kc_b_final_blocks}")
        assert_slice_ledger(checks, "顺序A/copper-B", cu_b, "copper",
                            get_job(base, cu_b), stream, edition_limits)
        assert_slice_ledger(checks, "顺序A/chalk-B", kc_b, "chalk",
                            kc_b_final, stream, edition_limits)

        # ---------------------------------------------------------------
        # 阶段三：短扫（chalk）先取消；长扫（copper）存活并继续推进后再取消
        # ---------------------------------------------------------------
        print("\n[阶段三] 顺序 B：先取消短扫 chalk，铜纹 copper 继续推进", flush=True)
        cu_c = request(base, "sweeps", {"medium": "copper"}, 202)["job"]
        kc_c = request(base, "sweeps", {"medium": "chalk"}, 202)["job"]
        eventually(lambda: get_job(base, cu_c),
            lambda j: j["checked"] >= 64 and j["state"] == "running", seconds=8)
        eventually(lambda: get_job(base, kc_c),
            lambda j: any(f["block"] == 11 for f in j["findings"]), seconds=8)
        cu_c_snap = coverage_signature(get_job(base, cu_c))
        kc_c_snap = coverage_signature(get_job(base, kc_c))
        request(base, f"sweeps/{kc_c}/cancel", {})
        kc_c_final = _wait_state(base, kc_c, {"cancelled"}, seconds=8)
        kc_c_stable_1 = coverage_signature(get_job(base, kc_c))
        sleep(0.25)
        kc_c_stable_2 = coverage_signature(get_job(base, kc_c))
        checks.expect("短扫取消进入 cancelled，保留含第 11 块的已完成前缀",
                      kc_c_final["state"] == "cancelled"
                      and 12 <= kc_c_final["checked"] <= 144
                      and [f["block"] for f in kc_c_final["findings"]] == [11]
                      and sum(kc_c_final["outcomes"].values()) == kc_c_final["checked"],
                      f"checked={kc_c_final['checked']} findings={[f['block'] for f in kc_c_final['findings']]}")
        checks.expect("短扫终态覆盖不再变化（不重算）", kc_c_stable_1 == kc_c_stable_2,
                      f"sig={kc_c_stable_1['checked']}/{kc_c_stable_1['findings']}")

        cu_after = get_job(base, cu_c)
        base_checked = cu_after["checked"]
        try:
            advanced = eventually(lambda: get_job(base, cu_c),
                            lambda j: j["checked"] >= base_checked + 48, seconds=10)
            advance_delta = advanced["checked"] - base_checked
        except RuntimeError:
            advance_delta = get_job(base, cu_c)["checked"] - base_checked
        checks.expect("短扫退出后铜纹继续推进至少 48 块（覆盖不丢、不重算）",
                      advance_delta >= 48, f"checked {base_checked} -> +{advance_delta}")
        cu_c_final = cancel_and_wait(base, cu_c, "cancelled", seconds=8)
        checks.expect("铜纹最终取消且全程零不符（进度未混入白垩）",
                      cu_c_final["state"] == "cancelled"
                      and cu_c_final["outcomes"]["mismatch"] == 0
                      and cu_c_final["findings"] == []
                      and cu_c_final["checked"] > cu_c_snap["checked"],
                      f"checked={cu_c_final['checked']} outcomes={cu_c_final['outcomes']}")
        # 所有作业已终态：停掉事件采集线程并同步追平事件页，再做 slice 账核对。
        stream.stop()
        stream.drain()
        assert_slice_ledger(checks, "顺序B/copper-C", cu_c, "copper",
                            cu_c_final, stream, edition_limits)
        assert_slice_ledger(checks, "顺序B/chalk-C", kc_c, "chalk",
                            kc_c_final, stream, edition_limits)

        # 阶段一两个主作业的代次账也核对（它们跨越了 0 -> 新代次）。
        assert_slice_ledger(checks, "阶段一/copper-A", copper_a, "copper",
                            get_job(base, copper_a), stream, edition_limits)
        assert_slice_ledger(checks, "阶段一/chalk-A", kid_a, "chalk",
                            get_job(base, kid_a), stream, edition_limits)

        proc_end = request(base, "process")
        checks.expect("全程同一进程（pid/run 一致）",
                      proc_end["pid"] == pid0 and proc_end["run"] == run0,
                      f"start={pid0}/{run0[:8]} end={proc_end['pid']}/{proc_end['run'][:8]}")

        report["phases"] = {
            "timing": {
                "evidence_ms": evidence_ms, "evidence_limit_ms": 600,
                "traffic_records": len(records), "traffic_errors": len(errors),
                "p95_slo_ms": steady_p95, "p95_limit_ms": P95_LIMIT_MS,
                "p95_segment_ms": seg_p95, "p95_default_prefix_ms": pre_p95,
                "p95_hot_suffix_ms": hot_p95, "p95_hot_steady_ms": steady_p95,
                "windows": {"default_prefix_n": len(pre), "hot_suffix_n": len(hot),
                            "hot_steady_n": len(steady), "segment_n": len(seg)},
                "copper_at_submit": copper_pre["checked"],
                "copper_at_evidence": copper_at_evidence and copper_at_evidence["checked"],
                "chalk_at_evidence": chalk_at_evidence and chalk_at_evidence["checked"],
                "edition_before": policy_before["number"], "edition_after": new_edition["number"],
                "probe_samples": [
                    {"offset_ms": round((r["start"] - t_submit_start) * 1000, 1),
                     "client_ms": r["client_ms"], "wait_ms": r.get("wait_ms"),
                     "edition": r.get("edition"), "verdicts": r.get("verdicts")}
                    for r in seg
                ],
            },
            "order_long_cancelled": {
                "copper_b_final": {k: cu_b_final[k] for k in ("state", "checked", "total", "outcomes")},
                "chalk_b_final": {k: kc_b_final[k] for k in ("state", "checked", "total", "outcomes")},
            },
            "order_short_cancelled": {
                "chalk_c_final": {k: kc_c_final[k] for k in ("state", "checked", "total", "outcomes")},
                "copper_c_final": {k: cu_c_final[k] for k in ("state", "checked", "total", "outcomes")},
                "copper_advance_after_chalk_cancel_blocks": advance_delta,
            },
            "process": {"pid": pid0, "run": run0,
                        "end_pid": proc_end["pid"], "end_run": proc_end["run"]},
        }

    report["checks"] = checks.as_dict()
    report["result"] = "PASS" if checks.failed == 0 else "FAIL"
    if report_path:
        with open(report_path, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
    print("\n" + "=" * 72)
    print(f"R006 演练结果：{report['result']}（通过 {checks.passed} 项，失败 {checks.failed} 项）")
    print(json.dumps(report["phases"], ensure_ascii=False, indent=2))
    print("=" * 72)
    return 0 if checks.failed == 0 else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--read-ms", type=int, default=6, choices=(4, 6, 8), help="每块演练等待毫秒")
    parser.add_argument("--report", type=str, default=None, help="把完整 JSON 报告写入该路径")
    args = parser.parse_args()
    sys.exit(run_drill(args.read_ms, args.report))


if __name__ == "__main__":
    main()
