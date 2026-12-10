"""按介质与块订阅处置结论的端到端复演与断言。

覆盖值守台要求的全部证据链：

1. 白垩盘第 11 块 130 次重复抽读：首次异常、129 次重复见证、负载下新订阅
   到收到当前结论的 300 毫秒边界；
2. 白垩盘一次全扫：同一坏块由全扫读组再次见证，覆盖与订阅状态同源；
3. 燧石盘末块（第 191 块）短读：首次短读、SSE 订阅者掉线后短读仍成功；
4. 铜纹盘第 7 块从未核验：订阅快照始终为“尚无结论”；
5. 游标跨过 256 条事件保留窗口：收到 watch_gap 证据缺口，重新取当前状态后
   从 head 继续；
6. 接回后的订阅快照与同一进程即时核验回执逐字段一致；
7. 一次性演示卷上替换正确参考字节后，只有在该块被实际读回且摘要吻合时才
   报告恢复。

用法：

    python3 examples/subscribe.py
    python3 examples/subscribe.py --read-ms 0

退出码 0 表示全部断言通过；任何一条不满足都会抛出断言错误并以非零退出。
"""

import argparse
import hashlib
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock, Thread
from urllib.error import HTTPError

from access import eventually, request, wait_job
from instance import instance, medium_home

BAD = ("chalk", 11)
TAIL = ("flint", 191)
FRESH = ("copper", 7)
LOAD_READS = 130
SLO_MS = 300.0


def emit(stage, **payload):
    print(json.dumps({"stage": stage, **payload}, ensure_ascii=False), flush=True)


def check(condition, label, evidence=None):
    if not condition:
        raise AssertionError(f"订阅验证失败：{label}；证据={json.dumps(evidence, ensure_ascii=False, default=str)[:800]}")
    return evidence if evidence is not None else True


def percentile(values, fraction):
    ordered = sorted(values)
    if not ordered:
        return None
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * fraction))], 3)


class FeedCollector(Thread):
    """持续用游标长轮询一个订阅，按到达顺序收集块观察。"""

    def __init__(self, base, sid):
        super().__init__(name="subscribe-collector", daemon=True)
        self.base, self.sid = base, sid
        self.stop_event = Event()
        self._lock = Lock()
        self.items = []
        self.errors = []
        self.cursor = None

    def run(self):
        while not self.stop_event.is_set():
            try:
                page = request(
                    self.base,
                    f"subscriptions/{self.sid}/events?wait=1000&limit=100",
                )
            except Exception as exc:  # 收集器自身故障要能被主流程看到
                self.errors.append(repr(exc))
                return
            with self._lock:
                self.items.extend(page["events"])
                self.cursor = page["next"]

    def snapshot_items(self):
        with self._lock:
            return list(self.items)

    def stop(self):
        self.stop_event.set()
        self.join(timeout=6)


def read_sse_frame(response):
    """从 text/event-stream 响应中读取一个完整帧。"""
    event = None
    data_lines = []
    while True:
        line = response.readline()
        if not line:
            raise RuntimeError("SSE 连接在收到完整帧前关闭。")
        text = line.decode("utf-8").rstrip("\r\n")
        if text == "":
            if event is not None:
                return event, json.loads("\n".join(data_lines))
            event, data_lines = None, []
        elif text.startswith("event:"):
            event = text[6:].strip()
        elif text.startswith("data:"):
            data_lines.append(text[5:].lstrip())
        elif text.startswith(":"):
            continue


def open_sse(base, sid):
    return urllib.request.urlopen(
        f"{base}/anvil/v1/subscriptions/{sid}/stream", timeout=10
    )


def timed_subscription(base, watches):
    began = time.perf_counter()
    created = request(base, "subscriptions", {"watches": [
        {"medium": medium, "block": block} for medium, block in watches
    ]}, expected=201)
    elapsed_ms = (time.perf_counter() - began) * 1000
    return elapsed_ms, created


def verify_main_desk(base, read_ms):
    report = {"read_ms": read_ms}
    catalog = request(base, "media")
    geometry = {item["name"]: item for item in catalog["media"]}
    check(geometry["chalk"]["blocks"] == 144 and geometry["flint"]["blocks"] == 192,
          "演示目录几何应为 chalk=144、flint=192", geometry)
    run = catalog["run"]

    # --- 订阅三个锚点块：此刻全部尚无结论 -----------------------------------
    elapsed0, sub0 = timed_subscription(base, [BAD, TAIL, FRESH])
    sid0 = sub0["subscription"]
    initial = sub0["snapshot"]
    check(all(initial[f"{m}:{b}"]["conclusion"] == "unverified"
              for m, b in (BAD, TAIL, FRESH)),
          "新订阅的三个块都应是尚无结论", initial)
    emit("subscribe-initial", subscription=sid0, cursor=sub0["cursor"],
         conclusions={k: v["conclusion"] for k, v in initial.items()},
         create_ms=round(elapsed0, 3))

    collector = FeedCollector(base, sid0)
    collector.start()
    try:
        # --- 130 次白垩 11 块重复抽读 --------------------------------------
        def one_read(_index):
            began = time.perf_counter()
            receipt = request(base, "proofs",
                              {"medium": BAD[0], "first": BAD[1], "count": 1})
            block = receipt["blocks"][0]
            return {
                "receipt": receipt["receipt"], "run": receipt["run"],
                "outcome": block["outcome"], "observed_bytes": block["observed_bytes"],
                "ms": (time.perf_counter() - began) * 1000,
            }

        with ThreadPoolExecutor(max_workers=8, thread_name_prefix="repeat-read") as pool:
            futures = [pool.submit(one_read, index) for index in range(LOAD_READS)]
            deadline = time.monotonic() + 10
            while sum(future.done() for future in futures) < 24 and time.monotonic() < deadline:
                time.sleep(0.01)
            # 负载持续期间发起三个全新订阅，计时到收到当前结论为止。
            timings = []
            timed_snapshots = []
            for _ in range(3):
                ms, created = timed_subscription(base, [BAD])
                timings.append(round(ms, 3))
                timed_snapshots.append(created["snapshot"][f"{BAD[0]}:{BAD[1]}"])
            load = [future.result() for future in futures]

        check(len(load) == LOAD_READS, "应完成 130 次抽读", len(load))
        check(all(item["outcome"] == "mismatch" for item in load),
              "130 次抽读都应裁决为摘要不符", {i: item["outcome"] for i, item in enumerate(load) if item["outcome"] != "mismatch"})
        check(all(item["observed_bytes"] == 65536 for item in load),
              "白垩 11 块应为完整 64KiB 读取", {})
        check(all(item["run"] == run for item in load), "130 次回执属于同一进程", run)
        slowest = max(timings)
        check(slowest <= SLO_MS, "负载下新订阅收到当前结论须在 300ms 内",
              {"timings_ms": timings, "limit_ms": SLO_MS})
        check(all(snap["conclusion"] == "anomaly_mismatch" and snap["witnesses"] >= 24
                  for snap in timed_snapshots),
              "负载中新订阅快照必须直接给出当前异常结论",
              [{"conclusion": s["conclusion"], "witnesses": s["witnesses"]} for s in timed_snapshots])
        report["timing"] = {
            "subscription_ms_during_load": timings, "limit_ms": SLO_MS,
            "max_ms": slowest, "slo_met": slowest <= SLO_MS,
            "load_client_p50_ms": percentile([item["ms"] for item in load], 0.50),
            "load_client_p95_ms": percentile([item["ms"] for item in load], 0.95),
            "load_client_max_ms": round(max(item["ms"] for item in load), 3),
        }
        emit("repeat-load", reads=LOAD_READS, **report["timing"])

        bad_items = lambda: [item for item in collector.snapshot_items()
                             if item["key"] == f"{BAD[0]}:{BAD[1]}"]
        eventually(bad_items, lambda items: len(items) >= LOAD_READS, seconds=20)
        if collector.errors:
            raise AssertionError(f"订阅收集器报错：{collector.errors}")
        stream_bad = bad_items()[:LOAD_READS]
        transitions = [item["transition"] for item in stream_bad]
        check(transitions[0] == "first_anomaly", "第一条白垩 11 观察必须是首次异常",
              transitions[:3])
        check(all(t == "repeat" for t in transitions[1:]),
              "其后 129 条必须是重复见证（结论不变）",
              set(transitions[1:]))
        check([item["witness"] for item in stream_bad] == list(range(1, LOAD_READS + 1)),
              "见证序号应从 1 连续到 130", [item["witness"] for item in stream_bad[:5]])
        check([item["changed"] for item in stream_bad] == [True] + [False] * (LOAD_READS - 1),
              "只有首次异常改变处置结论")
        receipt_ids = {item["receipt"] for item in load}
        check(all(item["ref"] in receipt_ids and item["outcome"] == "mismatch"
                  for item in stream_bad),
              "订阅观察必须能关联到 130 张核验回执")
        report["first_anomaly"] = {
            "block": 11, "first_transition": transitions[0],
            "first_ref": stream_bad[0]["ref"], "first_sequence": stream_bad[0]["sequence"],
            "repeat_witnesses": LOAD_READS - 1,
        }
        emit("first-anomaly-and-repeats",
             first=report["first_anomaly"],
             transition_kinds=sorted(set(transitions)),
             collected_bad=len(bad_items()))

        # --- 接回一致性：再来一张回执，订阅状态必须与回执逐字段一致 ----------
        reconcile = request(base, "proofs", {"medium": BAD[0], "first": BAD[1], "count": 1})
        check(reconcile["blocks"][0]["outcome"] == "mismatch", "对账回执仍为不符")
        eventually(bad_items, lambda items: len(items) >= LOAD_READS + 1, seconds=10)
        detail0 = request(base, f"subscriptions/{sid0}")
        snap_bad = detail0["snapshot"][f"{BAD[0]}:{BAD[1]}"]
        check(snap_bad["witnesses"] == LOAD_READS + 1, "对账后白垩 11 见证数为 131",
              snap_bad["witnesses"])
        check(snap_bad["last"]["ref"] == reconcile["receipt"],
              "接回后的订阅末证必须等于同一进程最新核验回执",
              {"snapshot_ref": snap_bad["last"]["ref"], "receipt": reconcile["receipt"]})
        check(snap_bad["last"]["outcome"] == reconcile["blocks"][0]["outcome"]
              and snap_bad["last"]["observed"] == reconcile["blocks"][0]["observed"],
              "订阅状态裁决与回执逐块裁决一致")
        check(detail0["run"] == reconcile["run"] == run, "快照与回执属于同一进程")
        report["reconnect_consistency_proof"] = {
            "receipt": reconcile["receipt"], "run": reconcile["run"],
            "snapshot_ref": snap_bad["last"]["ref"], "matched": True,
        }
        emit("reconnect-consistency-proof", **report["reconnect_consistency_proof"])

        # --- 一次白垩全扫：扫描写入同一结论的另一来源证据 -------------------
        job = request(base, "sweeps", {"medium": BAD[0]}, expected=202)
        done = wait_job(base, job["job"], "complete", "failed")
        check(done["state"] == "complete", "白垩全扫应完成", done["state"])
        check(done["checked"] == 144 and done["outcomes"]["mismatch"] == 1,
              "全扫覆盖 144 块且仅 1 个摘要不符",
              {"checked": done["checked"], "outcomes": done["outcomes"]})
        check(done["findings"][0]["block"] == 11, "全扫异常位置为第 11 块",
              done["findings"][0])

        def sweep_bad_items():
            return [item for item in collector.snapshot_items()
                    if item["key"] == f"{BAD[0]}:{BAD[1]}" and item["source"] == "sweep"]
        eventually(sweep_bad_items, lambda items: len(items) >= 1, seconds=15)
        sweep_items = sweep_bad_items()
        check(len(sweep_items) == 1, "白垩 11 在全扫中只经第一个读组出现一次",
              len(sweep_items))
        sweep_item = sweep_items[0]
        check(sweep_item["ref"] == job["job"] and sweep_item["outcome"] == "mismatch"
              and sweep_item["transition"] == "repeat" and sweep_item["witness"] == 132,
              "全扫观察应关联作业号并作为第 132 次重复见证",
              {"item": {k: sweep_item[k] for k in ("ref", "transition", "witness", "source")}})
        detail0 = request(base, f"subscriptions/{sid0}")
        snap_bad = detail0["snapshot"][f"{BAD[0]}:{BAD[1]}"]
        check(snap_bad["witnesses"] == 132 and snap_bad["last"]["source"] == "sweep"
              and snap_bad["last"]["ref"] == job["job"],
              "订阅当前末证应来自全扫作业",
              {"witnesses": snap_bad["witnesses"], "last": snap_bad["last"]})
        report["full_sweep"] = {
            "job": job["job"], "state": done["state"], "checked": done["checked"],
            "finding_block": done["findings"][0]["block"],
            "feed_source": sweep_item["source"], "feed_witness": sweep_item["witness"],
        }
        emit("full-sweep-witness", **report["full_sweep"])

        # --- 燧石末块短读 + SSE 订阅者掉线不影响短读 ------------------------
        sse_sub = request(base, "subscriptions", {"watches": [
            {"medium": TAIL[0], "block": TAIL[1]}]}, expected=201)
        sse_resp = open_sse(base, sse_sub["subscription"])
        try:
            event, frame = read_sse_frame(sse_resp)
            check(event == "snapshot"
                  and frame["snapshot"][f"{TAIL[0]}:{TAIL[1]}"]["conclusion"] == "unverified",
                  "SSE 首帧应为当前快照且末块尚无结论", event)
            tail_first = request(base, "proofs",
                                 {"medium": TAIL[0], "first": TAIL[1], "count": 1})
            tb = tail_first["blocks"][0]
            check(tb["outcome"] == "short" and tb["observed_bytes"] == 7680
                  and tb["expected_bytes"] == 8192,
                  "燧石末块应短读 7680/8192", tb)
            event, frame = read_sse_frame(sse_resp)
            check(event == "block_observation" and frame["outcome"] == "short"
                  and frame["transition"] == "first_anomaly"
                  and frame["observed_bytes"] == 7680,
                  "SSE 应推送首次短读异常", {"event": event, "frame": frame})
        finally:
            sse_resp.close()  # 模拟订阅者直接掉线

        tail_after_drop = []
        for index in range(5):
            receipt = request(base, "proofs",
                               {"medium": TAIL[0], "first": TAIL[1], "count": 1})
            block = receipt["blocks"][0]
            check(block["outcome"] == "short" and block["observed_bytes"] == 7680,
                  f"订阅者掉线后的第 {index + 1} 次正常短读仍须成功回执", block)
            tail_after_drop.append(receipt)

        def tail_items():
            return [item for item in collector.snapshot_items()
                    if item["key"] == f"{TAIL[0]}:{TAIL[1]}"]
        eventually(tail_items, lambda items: len(items) >= 6, seconds=10)
        check(not collector.errors, f"收集器无错误：{collector.errors}")

        reconnect_tail = request(base, "subscriptions", {"watches": [
            {"medium": TAIL[0], "block": TAIL[1]}]}, expected=201)
        snap_tail = reconnect_tail["snapshot"][f"{TAIL[0]}:{TAIL[1]}"]
        last_tail = tail_after_drop[-1]
        check(snap_tail["witnesses"] == 6 and snap_tail["conclusion"] == "anomaly_short",
              "接回后燧石末块状态应为短读且共 6 次见证", snap_tail)
        check(snap_tail["last"]["ref"] == last_tail["receipt"]
              and snap_tail["last"]["outcome"] == last_tail["blocks"][0]["outcome"],
              "接回状态与掉线期间最后一张短读回执一致",
              {"snapshot_ref": snap_tail["last"]["ref"], "receipt": last_tail["receipt"]})
        check(reconnect_tail["run"] == last_tail["run"] == tail_first["run"] == run,
              "掉线前后与接回均在同一进程")
        report["tail_short"] = {
            "block": TAIL[1], "expected_bytes": 8192, "observed_bytes": 7680,
            "first_receipt": tail_first["receipt"],
            "reads_after_drop": len(tail_after_drop), "witnesses": snap_tail["witnesses"],
            "reconnect_ref": snap_tail["last"]["ref"],
        }
        emit("tail-short-and-drop", **report["tail_short"])

        # --- 从未核验的块始终尚无结论 --------------------------------------
        fresh_page = request(base, "dispositions?keys=copper:7")
        fresh = fresh_page["snapshot"][f"{FRESH[0]}:{FRESH[1]}"]
        check(fresh["conclusion"] == "unverified" and fresh["witnesses"] == 0
              and fresh["last"] is None,
              "铜纹盘第 7 块从未核验，必须保持尚无结论", fresh)
        detail0 = request(base, f"subscriptions/{sid0}")
        check(detail0["snapshot"][f"{FRESH[0]}:{FRESH[1]}"]["conclusion"] == "unverified",
              "订阅快照中的未核验块不得被其他盘流量误伤")
        report["never_verified"] = {"key": f"{FRESH[0]}:{FRESH[1]}",
                                    "conclusion": fresh["conclusion"]}
        emit("never-verified", **report["never_verified"])

        # --- 证据缺口：游标跨过 256 条保留窗口后重新同步并继续 -------------
        lag = request(base, "subscriptions", {"watches": [
            {"medium": m, "block": b} for m, b in (BAD, TAIL, FRESH)]}, expected=201)
        lag_id = lag["subscription"]
        gap = request(base, f"subscriptions/{lag_id}/events?after=1&limit=100", expected=409)
        check(gap["error"] == "watch_gap", "越过保留窗口应返回 watch_gap", gap.get("error"))
        check(gap["oldest"] > 1 and gap["head"] >= gap["oldest"],
              "缺口响应须带最早保留号与当前 head",
              {"oldest": gap["oldest"], "head": gap["head"]})
        check(gap["snapshot"][f"{BAD[0]}:{BAD[1]}"]["witnesses"] == 132,
              "缺口响应携带的当前快照应是 132 次白垩 11 见证",
              gap["snapshot"].get(f"{BAD[0]}:{BAD[1]}"))
        check(gap["snapshot"][f"{TAIL[0]}:{TAIL[1]}"]["witnesses"] == 6,
              "缺口快照应包含燧石短读 6 次见证")
        check(gap["snapshot"][f"{FRESH[0]}:{FRESH[1]}"]["conclusion"] == "unverified",
              "缺口快照应保留未核验结论")
        emit("evidence-gap", code=gap["error"], oldest=gap["oldest"], head=gap["head"],
             snapshot_witnesses={k: v["witnesses"] for k, v in gap["snapshot"].items()})

        current = request(base, "dispositions?keys=chalk:11,flint:191,copper:7")
        check(current["snapshot"][f"{BAD[0]}:{BAD[1]}"]["witnesses"] == 132,
              "重新取当前已知状态应得到 132 次见证")
        head = gap["head"]
        resumed = request(base, f"subscriptions/{lag_id}/events?after={head}&limit=100")
        check(resumed["events"] == [] and resumed["next"] == head,
              "从当前 head 续读应先得到空页", {"next": resumed["next"], "head": head})

        continuation = request(base, "proofs",
                               {"medium": BAD[0], "first": BAD[1], "count": 1})
        continuation_page = request(
            base, f"subscriptions/{lag_id}/events?after={head}&limit=100")
        check(len(continuation_page["events"]) == 1, "续读后新观察应恰好一页一条",
              len(continuation_page["events"]))
        continued = continuation_page["events"][0]
        check(continued["ref"] == continuation["receipt"]
              and continued["witness"] == 133 and continued["transition"] == "repeat",
              "缺口重同步后的流必须能继续投递新见证",
              {"item": {k: continued.get(k) for k in ("ref", "witness", "transition")}})

        stale_run = request(base, f"subscriptions/{lag_id}/events?run=old-process&after=0",
                            expected=409)
        check(stale_run["error"] == "watch_run_changed", "旧进程游标应要求重新订阅",
              stale_run.get("error"))

        final_bad = request(base, "subscriptions", {"watches": [
            {"medium": BAD[0], "block": BAD[1]}]}, expected=201)
        snap_final = final_bad["snapshot"][f"{BAD[0]}:{BAD[1]}"]
        check(snap_final["witnesses"] == 133
              and snap_final["last"]["ref"] == continuation["receipt"]
              and snap_final["last"]["outcome"] == continuation["blocks"][0]["outcome"],
              "持续新观察后，接回订阅的异常状态与同进程回执一致",
              {"snapshot": snap_final["last"], "receipt": continuation["receipt"]})
        check(final_bad["run"] == continuation["run"] == run, "最终对账仍在同一进程")
        report["gap_recovery"] = {
            "code": gap["error"], "oldest": gap["oldest"], "head": gap["head"],
            "resumed_with_head": head, "continuation_receipt": continuation["receipt"],
            "final_witnesses": snap_final["witnesses"], "run_changed_code": stale_run["error"],
        }
        emit("gap-resync-continue", **report["gap_recovery"])
        return report
    finally:
        collector.stop()


def verify_recovery_volume(base, home):
    """一次性演示卷：改对参考字节后，必须凭真实读回才报告恢复。"""
    face = home / "chalk.face"
    sub = timed_subscription(base, [BAD])[1]
    sid = sub["subscription"]
    cursor = sub["cursor"]
    check(sub["snapshot"][f"{BAD[0]}:{BAD[1]}"]["conclusion"] == "unverified",
          "一次性卷上订阅初始为尚无结论")

    first_bad = request(base, "proofs", {"medium": BAD[0], "first": BAD[1], "count": 1})
    first_verdict = first_bad["blocks"][0]
    check(first_verdict["outcome"] == "mismatch", "一次性卷首次抽读应为不符", first_verdict)
    page = request(base, f"subscriptions/{sid}/events?after={cursor}&limit=10")
    check(len(page["events"]) == 1 and page["events"][0]["transition"] == "first_anomaly",
          "一次性卷应先收到首次异常")
    cursor = page["next"]

    # 按 seed.py 的确定性配方重建第 11 块的正确参考字节（未翻转首字节）。
    correct = hashlib.shake_256(b"anvilgap/face/v1/chalk/11").digest(65536)
    check(hashlib.sha256(correct).hexdigest() == first_verdict["expected"],
          "重建的正确字节必须等于封存摘要", first_verdict["expected"])
    offset = BAD[1] * 65536
    with face.open("r+b") as volume:
        volume.seek(offset)
        volume.write(correct)
        volume.flush()

    # 仅替换字节、没有任何核验读回：观察约 0.6 秒，不得出现恢复结论。
    early_recovery = []
    deadline = time.monotonic() + 0.6
    while time.monotonic() < deadline:
        wait_page = request(
            base, f"subscriptions/{sid}/events?after={cursor}&limit=10&wait=150")
        cursor = wait_page["next"]
        early_recovery.extend(
            item for item in wait_page["events"]
            if item["transition"] == "recovered" or item["outcome"] == "matched")
    state_after_patch = request(base, "dispositions?keys=chalk:11")["snapshot"][
        f"{BAD[0]}:{BAD[1]}"]
    check(not early_recovery, "替换参考字节本身不得触发恢复报告",
          [item.get("transition") for item in early_recovery])
    check(state_after_patch["conclusion"] == "anomaly_mismatch"
          and state_after_patch["witnesses"] == 1,
          "字节替换后未读回，结论必须仍是异常且见证数不增加", state_after_patch)
    emit("volume-patched-no-recovery",
         patched_offset=offset,
         conclusion=state_after_patch["conclusion"],
         witnesses=state_after_patch["witnesses"])

    # 真正发起一次核验并读到吻合字节后，才允许报告恢复。
    recovered_receipt = request(base, "proofs",
                               {"medium": BAD[0], "first": BAD[1], "count": 1})
    recovered_verdict = recovered_receipt["blocks"][0]
    check(recovered_verdict["outcome"] == "matched"
          and recovered_verdict["observed"] == recovered_verdict["expected"],
          "修复后读回应摘要吻合", recovered_verdict)
    recovery_page = request(base, f"subscriptions/{sid}/events?after={cursor}&limit=10")
    check(len(recovery_page["events"]) == 1, "恢复应只产生一条结论变更事件",
          len(recovery_page["events"]))
    recovery_item = recovery_page["events"][0]
    check(recovery_item["transition"] == "recovered" and recovery_item["changed"] is True
          and recovery_item["conclusion"] == "ok",
          "订阅事件必须把本次读回判定为恢复", recovery_item)
    check(recovery_item["observed"] == recovered_verdict["observed"]
          and recovery_item["ref"] == recovered_receipt["receipt"],
          "恢复事件必须携带确实读回的摘要与回执证据",
          {"event_ref": recovery_item["ref"], "receipt": recovered_receipt["receipt"]})
    snap = recovery_page["snapshot"][f"{BAD[0]}:{BAD[1]}"]
    check(snap["conclusion"] == "ok" and snap["recovered"] is True
          and snap["anomaly_seen"] is True and snap["last"]["ref"] == recovered_receipt["receipt"],
          "恢复后的当前状态须标记 recovered 并保留异常史证据", snap)
    result = {
        "volume": str(home), "patched_block": BAD[1], "patch_offset": offset,
        "first_bad_receipt": first_bad["receipt"],
        "recovery_receipt": recovered_receipt["receipt"],
        "recovery_sequence": recovery_item["sequence"],
        "observed_digest": recovered_verdict["observed"],
        "reported_only_after_readback": True,
    }
    emit("recovery-after-readback", **result)
    return result


def run_verification(read_ms=6):
    """启动两台隔离生产入口并跑完全部订阅断言，返回证据报告。"""
    overall = {"ok": False}
    with medium_home() as home_main, instance(home_main, read_ms=read_ms) as base_main:
        main_report = verify_main_desk(base_main, read_ms)
    with medium_home() as home_recovery, instance(home_recovery, read_ms=0) as base_recovery:
        recovery_report = verify_recovery_volume(base_recovery, home_recovery)

    overall = {
        "ok": True,
        "command": "python3 examples/subscribe.py",
        "load_reads": LOAD_READS,
        "slo_limit_ms": SLO_MS,
        "main_desk": main_report,
        "one_shot_recovery_volume": recovery_report,
    }
    print(json.dumps({"stage": "subscribe-report", **overall}, ensure_ascii=False, indent=2),
          flush=True)
    print("订阅验证全部通过：首次异常 / 130 次重复见证 / 全扫同源 / 末块短读 / "
          "尚无结论 / 缺口重同步 / 掉线容错 / 读回后恢复 / 300ms 边界。", flush=True)
    return overall


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--read-ms", type=int, default=6, choices=range(0, 21),
                        help="主复核台每块演练等待毫秒（默认 6，与 README 演示一致）")
    args = parser.parse_args()
    run_verification(args.read_ms)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, RuntimeError, HTTPError, OSError) as exc:
        print(f"订阅验证未通过：{exc}", file=sys.stderr, flush=True)
        sys.exit(1)
