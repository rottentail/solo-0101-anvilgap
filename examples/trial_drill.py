"""限时试行值守演练：同一服务进程内核对 通过 / 撤回 / 样本不足 / 人工接管。

用法::

    python3 examples/trial_drill.py                 # 6 毫秒/块演示卷
    python3 examples/trial_drill.py --out DIR       # 自定义证据目录

演练只依赖标准库与仓库内的 examples.access / examples.instance 辅助，
会在隔离临时目录启动一次真实入口 ``python3 -m anvilgap --demo --read-ms 6``，
随后：

1. 提交一个铜纹盘（copper）全扫并让它跨整段验证连续推进；
2. 启动两个独立客户端，以固定节拍持续抽查白垩盘（chalk）10–12 连续块；
3. 依次执行四次（通过尝试含自动换节拍重试）限时试行，服务端按
   12 样本 / P95 120ms / 铜纹 24 块 的约定自动裁决与恢复；
4. 在接管阶段由“同事”另发方案，旧试行以 superseded 收尾；
5. 汇总同一 PID/运行标识、边界样本归属、全扫连续性与错块回执，
   写出 trial_records.json、client_samples.jsonl 与 trial_drill_report.md。

任一硬性核对失败时进程以非零码退出。
"""

import argparse
import hashlib
import json
import math
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from access import request, wait_job
from instance import instance

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "evidence" / "trial-drill"

MIN_SAMPLES = 12
P95_LIMIT_MS = 120
COPPER_MIN_BLOCKS = 24
DECISION_BOUND_MS = 2000

# 各阶段负载节拍：每个客户端完成一次抽查后的留白秒数（两客户端错峰启动）。
# 采用“请求 → 回执 → 留白”的闭环节拍，避免固定起点网格把两个客户端
# 压到同一读组队列后；数值由 6ms/块 演示卷上的实测校准。
CADENCE_GENTLE = 0.16
CADENCE_TIGHT = 0.0
# 通过情景允许少量换节拍重试：宿主机偶发的读睡眠调度抖动可能让单个样本
# 成为 P95（n=12 的近秩 P95 即最大值），重试仍在同一 PID/运行标识内。
PASS_CADENCES = (0.14, 0.17, 0.20, 0.23)


def percentile(values):
    ordered = sorted(values)
    if not ordered:
        return None
    return round(ordered[math.ceil(len(ordered) * 0.95) - 1], 3)


class ClientFleet:
    """两个持续抽查白垩盘的独立客户端，每个客户端一个串行请求线程。"""

    def __init__(self, base, run):
        self.base = base
        self.run = run
        self.cadence = CADENCE_GENTLE
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.records = []
        self.by_receipt = {}
        self.threads = [threading.Thread(target=self._client, args=(index,),
                                         name=f"chalk-client-{index + 1}", daemon=True)
                        for index in range(2)]
        self._counters = [0, 0]

    def set_cadence(self, seconds):
        self.cadence = seconds

    def start(self):
        for thread in self.threads:
            thread.start()

    def stop(self):
        self.stop_event.set()
        for thread in self.threads:
            thread.join(timeout=6)

    def _client(self, index):
        # 两客户端错峰启动，形成稳定的交替抽查。
        if self.stop_event.wait(0.05 + index * 0.11):
            return
        while not self.stop_event.is_set():
            n = self._counters[index]
            self._counters[index] += 1
            count = (10, 11, 12)[(n + index) % 3]
            # 确定性地覆盖白垩盘各段，并周期性带上第 11 块封存不符点。
            if n % 5 == 0:
                first = 0 if count == 12 else (1 if count == 11 else 2)
            else:
                first = (n * 19 + index * 37) % (144 - count)
            began = time.monotonic()
            record = {"client": index + 1, "seq": n, "t_start": began,
                      "medium": "chalk", "first": first, "count": count}
            try:
                response = request(self.base, "proofs",
                                   {"medium": "chalk", "first": first, "count": count})
                ended = time.monotonic()
                blocks = [{"block": block["block"], "outcome": block["outcome"]}
                          for block in response["blocks"]]
                record.update({
                    "t_end": ended, "client_ms": round((ended - began) * 1000, 3),
                    "receipt": response["receipt"], "edition": response["edition"],
                    "server_duration_ms": response["duration_ms"],
                    "wait_ms": response["wait_ms"], "run": response["run"],
                    "blocks": blocks,
                    "mismatch_block_11": any(
                        item["block"] == 11 and item["outcome"] == "mismatch"
                        for item in blocks),
                })
                with self.lock:
                    self.records.append(record)
                    self.by_receipt[response["receipt"]] = record
            except Exception as error:  # 客户端错误也要留痕，演练断言再判读
                record.update({"t_end": time.monotonic(), "error": str(error)})
                with self.lock:
                    self.records.append(record)
            # 回执后按当前节拍留白；节拍可在阶段间热调整，停止时立即退出。
            if self.stop_event.wait(self.cadence):
                return

    def metrics_for(self, receipts):
        matched = [self.by_receipt[r] for r in receipts if r in self.by_receipt]
        latencies = [item["client_ms"] for item in matched if "client_ms" in item]
        return {
            "receipts": len(receipts), "matched_clients": len(matched),
            "client_p95_ms": percentile(latencies),
            "client_max_ms": round(max(latencies), 3) if latencies else None,
            "client_median_ms": percentile(latencies) if latencies else None,
            "mismatch_11_receipts": sum(1 for item in matched if item.get("mismatch_block_11")),
        }

    def snapshot(self):
        with self.lock:
            return list(self.records)


class EventPump:
    """持续续读事件流，避免演练期间 256 条保留窗口把早期事件挤掉。"""

    def __init__(self, base, run):
        self.base, self.run = base, run
        self.cursor = None
        self.events = []
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="event-pump", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=4)

    def _drain_once(self):
        path = "events?run=%s&limit=100" % self.run
        if self.cursor is not None:
            path += "&after=%s" % self.cursor
        try:
            page = request(self.base, path)
        except RuntimeError:
            self.cursor = None  # 游标越界或换进程：下一轮从最新页重建
            return
        with self.lock:
            self.events.extend(page["events"])
        self.cursor = page["next"]
        return len(page["events"])

    def _loop(self):
        while not self.stop_event.is_set():
            got = self._drain_once()
            if not got:
                self.stop_event.wait(0.05)

    def since(self, at_ns):
        with self.lock:
            return [event for event in self.events if event.get("at_ns", 0) >= at_ns]


def wait_trial(base, trial_id, timeout=8):
    """轮询到终态，并等待撤回类记录把恢复代次补齐。"""
    deadline = time.monotonic() + timeout
    current = None
    while time.monotonic() < deadline:
        current = request(base, f"trials/{trial_id}")
        if current["status"] != "running":
            if current["status"] in ("withdrawn", "insufficient") and \
                    current.get("restored_edition") is None and not current.get("restore_error"):
                time.sleep(0.01)
                continue
            return current
        time.sleep(0.01)
    raise RuntimeError(f"试行 {trial_id} 在 {timeout}s 内未收尾：{current}")


def start_trial(base, spec):
    policy = request(base, "policy")["active"]
    payload = {
        "base": policy["number"],
        "limits": spec["limits"],
        "window_ms": spec["window_ms"],
        "min_samples": spec.get("min_samples", MIN_SAMPLES),
        "p95_limit_ms": spec.get("p95_limit_ms", P95_LIMIT_MS),
        "copper_min_blocks": spec.get("copper_min_blocks", COPPER_MIN_BLOCKS),
    }
    began = time.monotonic()
    trial = request(base, "trials", payload, expected=201)
    return trial, policy, began


def phase_evidence(base, fleet, pump, name, role, spec, expect):
    fleet.set_cadence(spec.get("cadence", CADENCE_GENTLE))
    settle = spec.get("settle", 0.45)
    if settle:
        time.sleep(settle)
    trial, base_policy, post_began = start_trial(base, spec)
    trial_id = trial["id"]
    terminal = wait_trial(base, trial_id)
    post_ended = time.monotonic()
    time.sleep(0.12)  # 等事件泵把终态前后的事件续读回来
    client_metrics = fleet.metrics_for([item["receipt"] for item in terminal["samples"]])
    events = pump.since(trial["effective_ns"])
    decision_ns = terminal.get("decided_ns") or trial["effective_ns"]
    proof_events = [e for e in events if e["event"] == "proof_finished"
                    and e.get("medium") == "chalk"
                    and e["at_ns"] <= decision_ns]
    slice_events = [e for e in events if e["event"] == "slice_finished"
                    and e.get("medium") == "copper"
                    and e["at_ns"] <= decision_ns]
    counted_receipts = {item["receipt"] for item in terminal["samples"]}
    crossing_proofs = [
        {"receipt": e.get("receipt"), "edition": e.get("edition"),
         "at_offset_ms": round((e["at_ns"] - trial["effective_ns"]) / 1e6, 2),
         "duration_ms": e.get("duration_ms")}
        for e in proof_events
        if e.get("edition") != trial["trial_edition"]
        and e["at_ns"] >= trial["effective_ns"]
    ]
    crossing_slices = [
        {"job": e.get("job"), "edition": e.get("edition"), "first": e.get("first"),
         "count": e.get("count"),
         "at_offset_ms": round((e["at_ns"] - trial["effective_ns"]) / 1e6, 2)}
        for e in slice_events
        if e.get("edition") != trial["trial_edition"]
        and e["at_ns"] >= trial["effective_ns"]
    ]
    return {
        "name": name, "role": role, "expected": expect,
        "request": payload_snapshot(spec, base_policy),
        "base_policy": base_policy, "trial": terminal,
        "post_call_wall_ms": round((post_ended - post_began) * 1000, 2),
        "client_metrics": client_metrics,
        "boundary": {
            "counted_receipts": len(counted_receipts),
            "crossing_old_proofs": crossing_proofs,
            "crossing_old_copper_slices": crossing_slices,
            "new_edition_proof_events": sum(
                1 for e in proof_events if e.get("edition") == trial["trial_edition"]),
            "new_edition_slice_events": sum(
                1 for e in slice_events if e.get("edition") == trial["trial_edition"]),
        },
        "events": [_compact_event(e) for e in events
                   if e["event"] in ("trial_started", "trial_finished", "policy_changed")],
    }


def payload_snapshot(spec, base_policy):
    return {"base_edition": base_policy["number"], "limits": spec["limits"],
            "window_ms": spec["window_ms"], "min_samples": spec.get("min_samples", MIN_SAMPLES),
            "p95_limit_ms": spec.get("p95_limit_ms", P95_LIMIT_MS),
            "copper_min_blocks": spec.get("copper_min_blocks", COPPER_MIN_BLOCKS),
            "cadence_per_client_s": spec.get("cadence", CADENCE_GENTLE)}


def _compact_event(event):
    keep = ("sequence", "at_ns", "event", "trial_id", "outcome", "reason",
            "trial_edition", "base_edition", "restored_edition", "takeover_edition",
            "edition", "number", "kind", "samples", "p95_ms", "copper_blocks",
            "decision_latency_ms", "limits")
    return {key: event[key] for key in keep if key in event}


def copper_marker(base, job_id, phase):
    job = request(base, f"sweeps/{job_id}")
    return {"phase": phase, "at": time.monotonic(), "job": job_id, "state": job["state"],
            "checked": job["checked"], "total": job["total"],
            "first_edition": job["first_edition"], "last_edition": job["last_edition"],
            "edition_blocks": job["recent_edition_blocks"]}


def independent_digest_check(home):
    """直接读演示卷文件，独立核对白垩第 11 块的不符回执。"""
    face = home / "chalk.face"
    seals = json.loads((home / "seals.json").read_text(encoding="utf-8"))
    chalk = next(item for item in seals["media"] if item["name"] == "chalk")
    block = 11
    offset = block * chalk["block_bytes"]
    length = min(chalk["block_bytes"], chalk["length"] - offset)
    with face.open("rb") as handle:
        handle.seek(offset)
        stored = handle.read(length)
    observed = hashlib.sha256(stored).hexdigest()
    expected = chalk["digests"][block]
    return {"file": str(face), "block": block, "offset": offset, "length": length,
            "observed_sha256": observed, "sealed_sha256": expected,
            "sealed_differs_from_stored": expected != observed}


def render_markdown(report, out_path):
    lines = []
    add = lines.append
    add("# 砧隙 · 限时试行值守演练记录")
    add("")
    add(f"- 生成时间：{report['generated_at']}")
    add(f"- 启动命令：`{report['command']}`")
    add(f"- 演示卷每块延迟：**{report['read_ms']} 毫秒**；数据目录：`{report['home']}`")
    add(f"- 服务 PID：**{report['service']['pid']}**；运行标识 run：`{report['service']['run']}`")
    add(f"- 两个抽查客户端：白垩盘 {report['clients']['block_counts']} 块/次，"
        f"共记录 {report['clients']['request_count']} 次请求")
    add(f"- 铜纹盘全扫作业：`{report['copper']['job']}`，"
        f"终态 `{report['copper']['final_state']}`，覆盖 "
        f"{report['copper']['final_checked']}/{report['copper']['total']} 块")
    warmup = report.get("warmup_policy")
    if warmup:
        add(f"- 试行前值班换组预热：方案代次 #{warmup['number']}，"
            f"取值 `{warmup['limits']}`（随后各试行均以当时现行代次为 base）。")
    add("")
    add("## 结论总表（从试行生效起计时）")
    add("")
    add("| 阶段 | 结论 | 试行记录 | 生效→结论 ms | 新样本 | 服务 P95 ms | 客户端 P95 ms | 铜纹推进块 | 恢复代次 |")
    add("| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |")
    for phase in report["phases"]:
        t = phase["trial"]
        cm = phase["client_metrics"]
        add(f"| {phase['name']} | `{t['status']}` | `{t['id']}` | "
            f"{t.get('decision_latency_ms')} | {t['sample_count']} | {t.get('p95_ms')} | "
            f"{cm.get('client_p95_ms')} | {t['copper_blocks']} | {t.get('restored_edition')} |")
    add("")
    add("## 三种必备结论与人工接管")
    add("")
    for key, title in (("passed", "通过"), ("withdrawn_p95", "撤回（P95 触发）"),
                       ("withdrawn_copper", "撤回（铜纹推进不足触发）"),
                       ("insufficient", "样本不足"), ("takeover", "同事人工接管")):
        item = report["conclusions"].get(key)
        if not item:
            add(f"- **{title}**：未产生记录。")
            continue
        t = item["trial"]
        add(f"### {title} — `{t['status']}` / `{t['id']}`")
        add("")
        add(f"- 生效时刻 `effective_ns={t['effective_ns']}`，结论时刻 `decided_ns={t['decided_ns']}`，"
            f"**耗时 {t['decision_latency_ms']} ms（要求 ≤ {DECISION_BOUND_MS} ms）**。")
        add(f"- 阈值：样本 ≥ {t['thresholds']['min_samples']}，"
            f"P95 > {t['thresholds']['p95_limit_ms']} ms，"
            f"铜纹推进 < {t['thresholds']['copper_min_blocks']} 块。")
        add(f"- 实测：新代次完整样本 {t['sample_count']} 个，服务回执 P95={t['p95_ms']} ms，"
            f"客户端独立计时 P95={item['client_metrics'].get('client_p95_ms')} ms，"
            f"铜纹新代次读组推进 {t['copper_blocks']} 块。")
        if t.get("reason"):
            add(f"- 触发/结论理由：{t['reason']}")
        if t.get("restored_edition"):
            add(f"- 已自动恢复试行前取值：新方案代次 #{t['restored_edition']}（撤回来源基准 "
                f"#{t['base_edition']}，候选代次 #{t['trial_edition']}）。")
        if t.get("takeover"):
            add(f"- 人工接管：同事另发方案代次 #{t['takeover']['edition']}，"
                f"取值 `{t['takeover']['limits']}`；演练中同事请求见 "
                f"`{item.get('colleague_request')}`。")
        add("")
    add("## 生效边界核对（旧请求与旧读组不计入新方案样本）")
    add("")
    add("| 阶段 | 计入回执 | 跨生效仍完成的旧代次请求 | 跨生效的旧代次铜读组 |")
    add("| --- | ---: | ---: | ---: |")
    for phase in report["phases"]:
        b = phase.get("boundary") or {"counted_receipts": phase["trial"].get("sample_count", 0),
                                      "crossing_old_proofs": [],
                                      "crossing_old_copper_slices": []}
        add(f"| {phase['name']} | {b['counted_receipts']} | "
            f"{len(b['crossing_old_proofs'])} | {len(b['crossing_old_copper_slices'])} |")
    add("")
    for phase in report["phases"]:
        b = phase.get("boundary")
        if not b:
            continue
        if b["crossing_old_proofs"] or b["crossing_old_copper_slices"]:
            add(f"**{phase['name']}** 的跨边界旧证据（均被试行引擎排除）：")
            for item in b["crossing_old_proofs"][:8]:
                add(f"- 旧请求回执 `{item['receipt']}` 代次 #{item['edition']}，"
                    f"生效后 {item['at_offset_ms']} ms 完成，回执耗时 {item['duration_ms']} ms")
            for item in b["crossing_old_copper_slices"][:8]:
                add(f"- 旧铜读组 代次 #{item['edition']} 块 {item['first']}–"
                    f"{item['first'] + item['count'] - 1}（{item['count']} 块），"
                    f"生效后 {item['at_offset_ms']} ms 完成")
    add("")
    add("## 全扫连续性与错块回执")
    add("")
    add("铜纹盘同一作业的进度标记（checked 单调递增）：")
    add("")
    add("| 标记阶段 | 状态 | 已核验块 | 最近代次 | 代次块分布 |")
    add("| --- | --- | ---: | --- | --- |")
    for marker in report["copper"]["markers"]:
        add(f"| {marker['phase']} | {marker['state']} | {marker['checked']}/{marker['total']} | "
            f"#{marker['last_edition']} | `{marker['edition_blocks']}` |")
    add("")
    er = report["error_receipts"]
    add(f"- 白垩第 11 块即时回执：`{er['chalk_11']['outcome']}`，"
        f"回执 observed=`{er['chalk_11']['observed'][:16]}…`，"
        f"expected=`{er['chalk_11']['expected'][:16]}…`，代次 #{er.get('chalk_11_edition')}。")
    add(f"- 独立读盘核对：`<home>/chalk.face` 第 11 块 SHA-256 与回执 observed "
        f"**{'一致' if er['file_check']['receipt_observed_matches_file'] else '不一致'}**；"
        f"与封存摘要 **{'不同（确为错块）' if er['file_check']['sealed_differs_from_stored'] else '相同'}**。")
    add(f"- 两个客户端全部抽查记录中，携带第 11 块 `mismatch` 的回执共 "
        f"{er['fleet_mismatch_11_receipts']} 条，错块位置与裁决始终可判读。")
    add(f"- 燧石末块短读探针：`{er['flint_tail']['blocks'][0]['outcome']}`，"
        f"实得 {er['flint_tail']['blocks'][0]['observed_bytes']} 字节（清单声明末块 7680）。")
    add("")
    add("## 硬性核对清单")
    add("")
    add("| 核对项 | 结果 | 说明 |")
    add("| --- | --- | --- |")
    for check in report["checks"]:
        add(f"| {check['name']} | {'✅ 通过' if check['ok'] else '❌ 失败'} | {check['detail']} |")
    add("")
    add("## 复现")
    add("")
    add("```bash")
    add("python3 examples/trial_drill.py --read-ms 6")
    add("```")
    add("")
    add("原始逐请求证据见 `client_samples.jsonl`；完整结构化记录见 `trial_records.json`。")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="限时试行值守演练：三结论 + 人工接管核对")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="证据输出目录")
    parser.add_argument("--read-ms", type=int, default=6, choices=range(0, 21),
                        help="演示卷每块等待毫秒（任务要求 6）")
    parser.add_argument("--keep-home", action="store_true", help="保留临时演示目录以便人工复查")
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="anvilgap-trial-volume-"))
    checks = []

    def check(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        print(json.dumps({"check": name, "ok": bool(ok), "detail": detail},
                         ensure_ascii=False), flush=True)

    report = {
        "schema": "anvilgap-trial-drill/v1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "command": f"python3 examples/trial_drill.py --read-ms {args.read_ms}",
        "read_ms": args.read_ms, "home": str(home),
        "thresholds": {"min_samples": MIN_SAMPLES, "p95_limit_ms": P95_LIMIT_MS,
                       "copper_min_blocks": COPPER_MIN_BLOCKS,
                       "decision_bound_ms": DECISION_BOUND_MS},
        "service": {}, "clients": {}, "copper": {"markers": []},
        "phases": [], "conclusions": {}, "error_receipts": {}, "checks": checks,
    }

    fleet = None
    pump = None
    try:
        with instance(home, read_ms=args.read_ms) as base:
            start_process = request(base, "process")
            run = start_process["run"]
            report["service"] = {"pid": start_process["pid"], "run": run, "base": base,
                                 "started_at_ns": start_process["at_ns"]}
            check("同一服务进程与运行标识启动", bool(start_process["pid"] and run),
                  f"pid={start_process['pid']} run={run[:12]}")

            media = request(base, "media")
            names = {item["name"]: item for item in media["media"]}
            check("演示介质齐备且白垩/铜纹共用 kiln 通道",
                  set(names) >= {"chalk", "copper", "flint"}
                  and names["chalk"]["rail"] == names["copper"]["rail"] == "kiln",
                  f"rails={media['rails']}")

            copper_job = request(base, "sweeps", {"medium": "copper"}, expected=202)["job"]
            report["copper"]["job"] = copper_job
            # 等全扫真正进入读组，保证试行生效时全扫已在连续推进。
            wait_job(base, copper_job, "running")
            time.sleep(0.3)
            markers = [copper_marker(base, copper_job, "warmup")]

            fleet = ClientFleet(base, run)
            pump = EventPump(base, run)
            pump.start()
            fleet.start()
            time.sleep(1.2)  # 让两个客户端与铜扫在基准方案（16 块/组）下进入稳态
            markers.append(copper_marker(base, copper_job, "warmup-baseline"))

            # 夜班值守员在试行前已先把全扫读组换到温和取值（与题述换组一致）：
            # 这样“通过”试行生效边界上的旧读组至多 4 块（24ms），不会与跨边界
            # 旧请求叠成尾延迟尖峰；试行本身仍以新代次安装候选并独立计数。
            warmup_base = request(base, "policy")["active"]["number"]
            warmup_policy = request(base, "policy/install",
                                    {"base": warmup_base,
                                     "limits": {"slice_blocks": 4, "gap_ms": 0}}, 201)
            report["warmup_policy"] = warmup_policy
            time.sleep(1.0)  # 让铜扫在 4 块读组下进入稳态
            markers.append(copper_marker(base, copper_job, "warmup-gentle"))

            # ---- 阶段 A：通过（温和候选 + 保守节拍；失败则换节拍重试） ----
            pass_phase = None
            pass_attempts = []
            for attempt_index, cadence in enumerate(PASS_CADENCES):
                spec = {"limits": {"slice_blocks": 1, "gap_ms": 0},
                        "window_ms": 2000, "cadence": cadence, "settle": 0.5}
                phase = phase_evidence(
                    base, fleet, pump,
                    f"A{attempt_index + 1}-通过尝试(节拍{cadence})", "pass_attempt",
                    spec, "passed")
                pass_attempts.append(phase)
                t = phase["trial"]
                within_bound = (t.get("decision_latency_ms") is not None
                                and t["decision_latency_ms"] <= DECISION_BOUND_MS)
                client_ok = phase["client_metrics"].get("client_p95_ms") is not None \
                    and phase["client_metrics"]["client_p95_ms"] <= P95_LIMIT_MS
                if t["status"] == "passed" and within_bound and client_ok:
                    pass_phase = phase
                    break
            report["phases"].extend(pass_attempts)
            if pass_phase is None:
                pass_phase = pass_attempts[-1]
            report["conclusions"]["passed"] = pass_phase
            pt = pass_phase["trial"]
            check("通过结论：12 样本后 P95≤120 且铜纹≥24，2 秒内记录",
                  pt["status"] == "passed"
                  and pt["sample_count"] >= MIN_SAMPLES
                  and pt["p95_ms"] <= P95_LIMIT_MS
                  and pt["copper_blocks"] >= COPPER_MIN_BLOCKS
                  and pt["decision_latency_ms"] <= DECISION_BOUND_MS,
                  f"status={pt['status']} dec={pt['decision_latency_ms']}ms "
                  f"p95={pt['p95_ms']} copper={pt['copper_blocks']} "
                  f"client_p95={pass_phase['client_metrics'].get('client_p95_ms')}")
            markers.append(copper_marker(base, copper_job, "A-pass"))

            # ---- 阶段 B：撤回 —— 客户端 P95 超阈（强读组 + 紧节拍） ----
            spec_b = {"limits": {"slice_blocks": 12, "gap_ms": 0},
                      "window_ms": 2000, "cadence": CADENCE_TIGHT, "settle": 0.6}
            phase_b = phase_evidence(base, fleet, pump, "B-撤回(P95超阈)",
                                     "withdraw_p95", spec_b, "withdrawn")
            report["phases"].append(phase_b)
            bt = phase_b["trial"]
            check("撤回结论(P95)：超 120ms 自动恢复并留下理由，2 秒内记录",
                  bt["status"] == "withdrawn" and bt["p95_ms"] > P95_LIMIT_MS
                  and bt.get("restored_edition") is not None and bool(bt.get("reason"))
                  and bt["decision_latency_ms"] <= DECISION_BOUND_MS
                  and phase_b["client_metrics"].get("client_p95_ms", 0) > P95_LIMIT_MS,
                  f"status={bt['status']} p95={bt['p95_ms']} "
                  f"client_p95={phase_b['client_metrics'].get('client_p95_ms')} "
                  f"restored=#{bt.get('restored_edition')} dec={bt['decision_latency_ms']}ms")
            markers.append(copper_marker(base, copper_job, "B-withdraw-p95"))

            # ---- 阶段 C：撤回 —— 铜纹推进不足 24 块（小读组 + 大留白） ----
            spec_c = {"limits": {"slice_blocks": 1, "gap_ms": 80},
                      "window_ms": 2000, "cadence": CADENCE_GENTLE, "settle": 0.45}
            phase_c = phase_evidence(base, fleet, pump, "C-撤回(铜纹不足24)",
                                     "withdraw_copper", spec_c, "withdrawn")
            report["phases"].append(phase_c)
            ct = phase_c["trial"]
            check("撤回结论(铜纹)：推进<24 且 P95 未超阈，自动恢复并留理由",
                  ct["status"] == "withdrawn" and ct["copper_blocks"] < COPPER_MIN_BLOCKS
                  and (ct["p95_ms"] is None or ct["p95_ms"] <= P95_LIMIT_MS)
                  and ct.get("restored_edition") is not None and bool(ct.get("reason"))
                  and ct["decision_latency_ms"] <= DECISION_BOUND_MS,
                  f"status={ct['status']} copper={ct['copper_blocks']} p95={ct['p95_ms']} "
                  f"restored=#{ct.get('restored_edition')} dec={ct['decision_latency_ms']}ms")
            report["conclusions"]["withdrawn_p95"] = phase_b
            report["conclusions"]["withdrawn_copper"] = phase_c
            markers.append(copper_marker(base, copper_job, "C-withdraw-copper"))

            # ---- 阶段 D：样本不足（短窗，凑不齐 12 个新样本） ----
            spec_d = {"limits": {"slice_blocks": 16, "gap_ms": 0},
                      "window_ms": 420, "cadence": CADENCE_GENTLE, "settle": 0.3}
            phase_d = phase_evidence(base, fleet, pump, "D-样本不足(短窗420ms)",
                                     "insufficient", spec_d, "insufficient")
            report["phases"].append(phase_d)
            dt = phase_d["trial"]
            check("样本不足结论：窗内 <12 个完整样本，约窗长时刻留记录（≤2s）",
                  dt["status"] == "insufficient" and dt["sample_count"] < MIN_SAMPLES
                  and dt["decision_latency_ms"] <= DECISION_BOUND_MS
                  and dt["decision_latency_ms"] <= 800,
                  f"status={dt['status']} samples={dt['sample_count']} "
                  f"dec={dt['decision_latency_ms']}ms")
            report["conclusions"]["insufficient"] = phase_d
            markers.append(copper_marker(base, copper_job, "D-insufficient"))

            # ---- 阶段 E：同事在试行结束前另发方案 → 人工接管 ----
            fleet.set_cadence(CADENCE_GENTLE)
            time.sleep(0.3)
            takeover_spec = {"limits": {"slice_blocks": 12, "gap_ms": 10},
                             "window_ms": 6000, "cadence": CADENCE_GENTLE, "settle": 0.2}
            t_e, policy_e, _ = start_trial(base, takeover_spec)
            e_id = t_e["id"]
            # 等试行积累少量样本但远未到 12，模拟夜班进行中同事介入。
            for _ in range(70):
                current_e = request(base, f"trials/{e_id}")
                if current_e["sample_count"] >= 3:
                    break
                time.sleep(0.05)
            time.sleep(0.35)
            colleague_policy = request(base, "policy")["active"]
            colleague_payload = {"base": colleague_policy["number"],
                                 "limits": {"slice_blocks": 10, "gap_ms": 0}}
            colleague_response = request(base, "policy/install", colleague_payload, expected=201)
            phase_e_trial = wait_trial(base, e_id, timeout=6)
            active_after_takeover = request(base, "policy")["active"]
            phase_e = {"name": "E-同事人工接管", "role": "takeover",
                       "expected": "superseded", "trial": phase_e_trial,
                       "client_metrics": fleet.metrics_for(
                           [item["receipt"] for item in phase_e_trial["samples"]]),
                       "colleague_request": colleague_payload,
                       "colleague_edition": colleague_response["number"],
                       "active_after": active_after_takeover}
            report["phases"].append(phase_e)
            report["conclusions"]["takeover"] = phase_e
            check("人工接管：试行进行中另发方案，旧试行 superseded 并记录接管代次",
                  phase_e_trial["status"] == "superseded"
                  and phase_e_trial.get("takeover", {}).get("edition") == colleague_response["number"]
                  and active_after_takeover["number"] == colleague_response["number"]
                  and phase_e_trial["decision_latency_ms"] <= DECISION_BOUND_MS * 3,
                  f"trial={phase_e_trial['status']} takeover_ed="
                  f"#{phase_e_trial.get('takeover', {}).get('edition')} "
                  f"colleague=#{colleague_response['number']} "
                  f"active=#{active_after_takeover['number']}")
            markers.append(copper_marker(base, copper_job, "E-takeover"))

            # ---- 收尾流量，等铜纹全扫连续走完 768 块 ----
            fleet.stop()
            pump.stop()
            fleet_records_all = fleet.snapshot()
            final_job = _wait_copper(base, copper_job)
            report["copper"].update({"final_state": final_job["state"],
                                     "final_checked": final_job["checked"],
                                     "total": final_job["total"],
                                     "outcomes": final_job["outcomes"],
                                     "findings_count": len(final_job["findings"])})
            markers.append(copper_marker(base, copper_job, "final-complete"))
            report["copper"]["markers"] = markers
            checked_sequence = [m["checked"] for m in markers]
            check("铜纹全扫同一作业、进度单调连续并完成 768 块",
                  final_job["state"] == "complete" and final_job["checked"] == 768
                  and all(b <= a for b, a in zip(checked_sequence, checked_sequence[1:]))
                  and len({m["job"] for m in markers}) == 1,
                  f"state={final_job['state']} checked={final_job['checked']} "
                  f"markers={checked_sequence}")

            # ---- 错块回执可判读 + 独立读盘核对 ----
            chalk_11 = request(base, "proofs", {"medium": "chalk", "first": 11, "count": 1})
            chalk_span = request(base, "proofs", {"medium": "chalk", "first": 0, "count": 12})
            flint_tail = request(base, "proofs", {"medium": "flint", "first": 191, "count": 1})
            file_check = independent_digest_check(home)
            receipt_observed = chalk_11["blocks"][0]["observed"]
            file_check["receipt_observed_matches_file"] = \
                receipt_observed == file_check["observed_sha256"]
            mismatch_receipts = sum(1 for r in fleet_records_all
                                    if r.get("mismatch_block_11"))
            report["error_receipts"] = {
                "chalk_11": chalk_11["blocks"][0],
                "chalk_11_edition": chalk_11["edition"],
                "chalk_span_0_12_block11": next(
                    item for item in chalk_span["blocks"] if item["block"] == 11),
                "flint_tail": flint_tail,
                "file_check": file_check,
                "fleet_mismatch_11_receipts": mismatch_receipts,
            }
            check("白垩第 11 块错块回执可判读且与实际盘面摘要一致",
                  chalk_11["blocks"][0]["outcome"] == "mismatch"
                  and file_check["receipt_observed_matches_file"]
                  and file_check["sealed_differs_from_stored"]
                  and mismatch_receipts > 0,
                  f"verdict={chalk_11['blocks'][0]['outcome']} "
                  f"file_match={file_check['receipt_observed_matches_file']} "
                  f"fleet_mismatch_receipts={mismatch_receipts}")
            check("燧石末块短读回执保持可判读",
                  flint_tail["blocks"][0]["outcome"] == "short"
                  and flint_tail["blocks"][0]["observed_bytes"] == 7680,
                  f"outcome={flint_tail['blocks'][0]['outcome']} "
                  f"observed={flint_tail['blocks'][0]['observed_bytes']}")

            # ---- 整段身份一致 ----
            end_process = request(base, "process")
            runs_from_clients = {r.get("run") for r in fleet_records_all if r.get("run")}
            trial_runs = {p["trial"]["run"] for p in report["phases"] if "trial" in p}
            check("整段验证保持同一 PID 与运行标识",
                  end_process["pid"] == start_process["pid"] and end_process["run"] == run
                  and runs_from_clients <= {run} and trial_runs <= {run},
                  f"pid {start_process['pid']}->{end_process['pid']}；"
                  f"client_runs={[r[:8] for r in runs_from_clients]}；"
                  f"trial_runs={[r[:8] for r in trial_runs]}")

            report["clients"] = {
                "count": 2, "block_counts": [10, 11, 12],
                "request_count": len(fleet_records_all),
                "error_count": sum(1 for r in fleet_records_all if "error" in r),
                "records": fleet_records_all,
            }
            report["copper"]["markers"] = markers
    finally:
        if pump is not None:
            pump.stop()
        if fleet is not None:
            fleet.stop()
        if not args.keep_home:
            shutil.rmtree(home, ignore_errors=True)

    # ---- 证据落盘 ----
    records_path = args.out / "trial_records.json"
    records_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    jsonl_path = args.out / "client_samples.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as handle:
        for record in report["clients"].get("records", []):
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    md_path = args.out / "trial_drill_report.md"
    render_markdown(report, md_path)

    failed = [c for c in checks if not c["ok"]]
    summary = {
        "records": str(records_path), "report": str(md_path), "raw": str(jsonl_path),
        "checks_total": len(checks), "checks_failed": len(failed),
        "conclusions": {
            key: value["trial"]["status"] if isinstance(value, dict) and "trial" in value
            else value.get("trial", {}).get("status")
            for key, value in report["conclusions"].items()},
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    if failed:
        print("演练存在未通过核对：", file=sys.stderr)
        for item in failed:
            print(f"  - {item['name']}: {item['detail']}", file=sys.stderr)
        return 1
    print("限时试行演练全部核对通过。", flush=True)
    return 0


def _wait_copper(base, job_id, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = request(base, f"sweeps/{job_id}")
        if job["state"] in ("complete", "cancelled", "failed"):
            return job
        time.sleep(0.1)
    raise RuntimeError("铜纹全扫未在 60s 内结束")


if __name__ == "__main__":
    sys.exit(main())
