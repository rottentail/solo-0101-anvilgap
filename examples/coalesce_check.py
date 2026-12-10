"""r005 同块并发合并读组的端到端实测与逐条回执核对。

按值守工单的顺序走完整条证据链，所有断言都针对真实 HTTP 服务、真实
``.face`` 盘面与 ``--read-ms`` 注入的每块等待：

A. 前后对照：每块延迟 6 毫秒的演示盘上，12 路同一刻同查白垩盘第 11 块；
   旧方案（``--no-coalesce``，每请求独立读组）与新方案（单飞合并）各跑一轮，
   比较墙钟、客户端耗时与“介质读块次数”（服务端块读取计数脉冲差）。
B. 合并轮逐条核对 12 份回执：各自回执号、块号、裁决（第 11 块必须看到真实
   摘要不符）、所用方案/读组、耗时；介质读块降到 6 次以内（实测 1 次）。
C. 错开重读：上一轮全部完成后再发串行请求，每发一次介质都再读一块，
   且拿到新的读组号，证明合并只覆盖在途请求、不跨轮缓存。
D. 混合 10/11/12 块各 4 路共 12 路，一轮请求与一次热发布并发；逐条核对
   块号/裁决/方案/耗时，并用事件 ``at_ns`` 证明政策变更落在这一轮的
   受理—完成窗口内，随后的新请求归于新代次。
E. 取消等待的一路（客户端短超时放弃）不得拖累其余 11 路；同通道 chalk
   全扫与即时核验并行推进，完成后保留 144 块覆盖与第 11 块异常证据。
F. 一次性临时盘上直接改写第 11 块内容：修复成封存配方字节后，新一轮 12 路
   必须全部看到“吻合”和新摘要；再改成全零必须看到新的不符摘要，
   证明新请求不会拿到前一轮的旧盘面结果。

退出码非 0 表示有核对未通过。可 ``--save-report`` 留存 JSON 证据。
"""

import argparse
import hashlib
import json
import math
import threading
import time
from collections import Counter
from pathlib import Path
from urllib.request import Request, urlopen

from access import request
from instance import instance, medium_home

READ_MS = 6
SAME_BLOCK = 11
BLOCK_BYTES = 65536
CHALK_RECIPE_PREFIX = b"anvilgap/face/v1/chalk/"
MIXED_SPECS = [10, 11, 12] * 4
EXPECTED_OUTCOME = {10: "matched", 11: "mismatch", 12: "matched"}
SCHEME_CN = {"coalesced": "同块合并读组", "solo": "单请求读组", "dedicated": "独立读组(未合并)"}
OUTCOME_CN = {"matched": "吻合", "mismatch": "摘要不符", "short": "短读", "unreadable": "读取失败"}


def percentile(values, q):
    ordered = sorted(values)
    if not ordered:
        return None
    index = min(len(ordered) - 1, math.ceil(len(ordered) * q) - 1)
    return round(ordered[index], 3)


def recipe_digests():
    """按 anvilgap/seed.py 的确定性配方复算 chalk 相关块的盘面/封存摘要。"""
    pristine_11 = hashlib.shake_256(CHALK_RECIPE_PREFIX + str(SAME_BLOCK).encode()).digest(BLOCK_BYTES)
    corrupted_11 = bytes([pristine_11[0] ^ 1]) + pristine_11[1:]
    seal_digests = {}
    for block in (10, 11, 12):
        reference = hashlib.shake_256(CHALK_RECIPE_PREFIX + str(block).encode()).digest(BLOCK_BYTES)
        seal_digests[block] = hashlib.sha256(reference).hexdigest()
    return {
        "pristine_bytes": pristine_11,
        "pristine_digest": hashlib.sha256(pristine_11).hexdigest(),
        "corrupt_digest": hashlib.sha256(corrupted_11).hexdigest(),
        "seal_digests": seal_digests,
    }


class Checklist:
    def __init__(self):
        self.checks = []
        self.sections = {}

    def check(self, name, ok, detail=None):
        ok = bool(ok)
        self.checks.append({"check": name, "ok": ok,
                            "detail": None if detail is None else str(detail)})
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail is not None else ""))
        return ok

    def add_section(self, name, payload):
        self.sections[name] = payload

    def passed(self):
        return all(item["ok"] for item in self.checks)


def media_pulls(base):
    return request(base, "pulse")["media"]["block_pulls"]


def post_with_timeout(base, block, timeout):
    payload = json.dumps({"medium": "chalk", "first": block, "count": 1}).encode()
    req = Request(f"{base}/anvil/v1/proofs", data=payload,
                  headers={"Content-Type": "application/json"})
    began = time.monotonic()
    with urlopen(req, timeout=timeout) as response:
        body = response.read()
    return (time.monotonic() - began) * 1000, json.loads(body)


def start_wave(base, specs, cancel_at=None, cancel_timeout=0.005):
    """全部客户端在屏障后同一刻发出；返回线程与按索引对齐的结果。"""
    n = len(specs)
    barrier = threading.Barrier(n)
    outcomes = [None] * n

    def worker(index):
        block = specs[index]
        barrier.wait()
        if index == cancel_at:
            try:
                client_ms, receipt = post_with_timeout(base, block, cancel_timeout)
                outcomes[index] = {"state": "ok", "client_ms": client_ms, "receipt": receipt}
            except Exception as exc:  # 主动放弃的一路：超时/断连都是预期
                outcomes[index] = {"state": "canceled",
                                  "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
            return
        began = time.monotonic()
        try:
            receipt = request(base, "proofs", {"medium": "chalk", "first": block, "count": 1})
            outcomes[index] = {"state": "ok",
                               "client_ms": (time.monotonic() - began) * 1000,
                               "receipt": receipt}
        except Exception as exc:
            outcomes[index] = {"state": "error", "error": repr(exc)}

    threads = [threading.Thread(target=worker, args=(i,), name=f"client-{i}", daemon=True)
               for i in range(n)]
    for thread in threads:
        thread.start()
    return threads, outcomes


def join_wave(threads, timeout=30):
    for thread in threads:
        thread.join(timeout)
    return all(not thread.is_alive() for thread in threads)


def receipt_row(index, spec_block, item):
    receipt = item["receipt"]
    block = receipt["blocks"][0]
    return {
        "index": index, "requested_block": spec_block,
        "receipt": receipt["receipt"], "block": block["block"],
        "outcome": block["outcome"], "outcome_cn": OUTCOME_CN.get(block["outcome"], block["outcome"]),
        "expected": block["expected"], "observed": block["observed"],
        "scheme": receipt["read_scheme"], "scheme_cn": SCHEME_CN.get(receipt["read_scheme"], receipt["read_scheme"]),
        "scheme_alias": receipt.get("scheme"),
        "read_group": receipt["read_group"], "group_requests": receipt["group_requests"],
        "group_block_reads": receipt["group_block_reads"], "edition": receipt["edition"],
        "duration_ms": receipt["duration_ms"], "wait_ms": receipt["wait_ms"],
        "client_ms": round(item["client_ms"], 3),
    }


def ok_rows(specs, outcomes):
    return [receipt_row(i, specs[i], item) for i, item in enumerate(outcomes)
            if item and item["state"] == "ok"]


def print_rows(rows):
    for row in rows:
        print(
            f"  回执[{row['index']:02d}] {row['receipt'][:12]} "
            f"请求块={row['requested_block']} 回执块={row['block']} "
            f"裁决={row['outcome_cn']}({row['outcome']}) "
            f"方案={row['scheme_cn']}({row['scheme']}) "
            f"读组={row['read_group']} 组内={row['group_requests']}路 "
            f"本组读块={row['group_block_reads']} 代次={row['edition']} "
            f"服务耗时={row['duration_ms']}ms 等待={row['wait_ms']}ms "
            f"客户端墙钟={row['client_ms']}ms"
        )


def wave_summary(rows):
    durations = [row["duration_ms"] for row in rows]
    client = [row["client_ms"] for row in rows]
    return {
        "receipts": len(rows),
        "client_ms": {"p50": percentile(client, 0.5), "p95": percentile(client, 0.95),
                      "max": round(max(client), 3) if client else None},
        "server_duration_ms": {"min": round(min(durations), 3) if durations else None,
                               "p50": percentile(durations, 0.5),
                               "p95": percentile(durations, 0.95),
                               "max": round(max(durations), 3) if durations else None},
        "outcomes": dict(Counter(row["outcome"] for row in rows)),
        "schemes": dict(Counter(row["scheme"] for row in rows)),
        "groups": sorted({row["read_group"] for row in rows}),
        "unique_receipts": len({row["receipt"] for row in rows}),
    }


def section_ab(report, read_ms, clients, digests):
    print("\n== A. 前后对照：12 路同查 chalk 第 11 块（read-ms=%s） ==" % read_ms)
    comparison = {}
    for label, coalesce in (("before_dedicated", False), ("after_coalesced", True)):
        print(f"-- A.{label} 启动实例（coalesce={coalesce}）--")
        with medium_home() as home, instance(home, read_ms=read_ms, coalesce=coalesce) as base:
            before_pulls = media_pulls(base)
            began = time.monotonic()
            threads, outcomes = start_wave(base, [SAME_BLOCK] * clients)
            joined = join_wave(threads)
            wall_ms = round((time.monotonic() - began) * 1000, 3)
            after_pulls = media_pulls(base)
            pulse = request(base, "pulse")
        rows = ok_rows([SAME_BLOCK] * clients, outcomes)
        summary = wave_summary(rows)
        pulls_delta = after_pulls - before_pulls
        comparison[label] = {
            "coalesce_enabled": coalesce, "threads_joined": joined, "wall_ms": wall_ms,
            "media_block_reads_delta": pulls_delta, "pulse_totals": pulse["totals"],
            "summary": summary, "rows": rows,
        }
        print(f"  {label}: 墙钟 {wall_ms}ms，介质读块 {pulls_delta} 次，"
              f"回执 {len(rows)}/{clients}，裁决分布 {summary['outcomes']}，"
              f"方案 {summary['schemes']}，读组数 {len(summary['groups'])}")
        report.check(f"A.{label} 全部线程收束", joined)
        report.check(f"A.{label} 收到 {clients} 份回执", len(rows) == clients, f"{len(rows)}/{clients}")
        report.check(f"A.{label} 回执号互不相同", summary["unique_receipts"] == clients)
        report.check(f"A.{label} 每路都看到第 11 块真实摘要不符",
                     all(r["block"] == 11 and r["outcome"] == "mismatch"
                         and r["observed"] == digests["corrupt_digest"]
                         and r["expected"] == digests["pristine_digest"] for r in rows))
        if coalesce:
            report.check("A.after 介质读块 ≤ 6 次", pulls_delta <= 6, f"实测 {pulls_delta} 次")
            report.check("A.after 同块 12 路合并为 1 次块读取", pulls_delta == 1, f"实测 {pulls_delta} 次")
            report.check("A.after 12 份回执共用同一读组且组内 12 路",
                         len(summary["groups"]) == 1
                         and all(r["group_requests"] == clients and r["group_block_reads"] == 1
                                 and r["scheme"] == "coalesced" for r in rows),
                         f"groups={summary['groups']}")
        else:
            report.check("A.before 旧方案每请求各读一块（对照基线 = 12 次）",
                         pulls_delta == clients and len(summary["groups"]) == clients
                         and all(r["scheme"] == "dedicated" for r in rows),
                         f"pulls={pulls_delta}, groups={len(summary['groups'])}")
    before, after = comparison["before_dedicated"], comparison["after_coalesced"]
    speedup = round(before["wall_ms"] / after["wall_ms"], 2) if after["wall_ms"] else None
    comparison["verdict"] = {
        "wall_before_ms": before["wall_ms"], "wall_after_ms": after["wall_ms"], "wall_speedup_x": speedup,
        "reads_before": before["media_block_reads_delta"], "reads_after": after["media_block_reads_delta"],
        "slowest_receipt_before_ms": before["summary"]["server_duration_ms"]["max"],
        "slowest_receipt_after_ms": after["summary"]["server_duration_ms"]["max"],
        "gate_p95_client_before_ms": before["summary"]["client_ms"]["p95"],
        "gate_p95_client_after_ms": after["summary"]["client_ms"]["p95"],
    }
    print(f"  对照结论: 墙钟 {before['wall_ms']}ms → {after['wall_ms']}ms（{speedup}x）；"
          f"介质读块 {before['media_block_reads_delta']} → {after['media_block_reads_delta']}；"
          f"最慢回执 {before['summary']['server_duration_ms']['max']}ms → "
          f"{after['summary']['server_duration_ms']['max']}ms")
    report.add_section("A_before_after", comparison)
    return comparison["verdict"]


def section_same_and_staggered(report, read_ms, clients, digests):
    print("\n== B. 合并轮 12 份回执逐条核对（块号/结果/方案/耗时） ==")
    print("\n== C. 错开到上一轮完成之后：串行三请求应各自再读一次 ==")
    with medium_home() as home, instance(home, read_ms=read_ms, coalesce=True) as base:
        before_pulls = media_pulls(base)
        threads, outcomes = start_wave(base, [SAME_BLOCK] * clients)
        join_wave(threads)
        after_pulls = media_pulls(base)
        rows = ok_rows([SAME_BLOCK] * clients, outcomes)
        print_rows(rows)
        summary = wave_summary(rows)
        pulls = after_pulls - before_pulls
        wave_group = rows[0]["read_group"] if rows else None

        report.check("B 12 份回执齐全且回执号唯一",
                     len(rows) == clients and summary["unique_receipts"] == clients)
        report.check("B 每条回执块号都是 11", all(r["block"] == 11 for r in rows))
        report.check("B 每条裁决都是摘要不符且观测摘要等于盘面损坏字节摘要",
                     all(r["outcome"] == "mismatch" and r["observed"] == digests["corrupt_digest"]
                         for r in rows))
        report.check("B 每条回执都带正耗时",
                     all(isinstance(r["duration_ms"], (int, float)) and r["duration_ms"] > 0 for r in rows))
        report.check("B 全部标记同块合并方案", all(r["scheme"] == "coalesced" for r in rows))
        report.check("B 回执 scheme 别名与 read_scheme 一致（所用方案可直接核对）",
                     all(r["scheme_alias"] == r["scheme"] for r in rows))
        report.check("B 读块次数 ≤ 6", pulls <= 6, f"pulse 块读取差 = {pulls}")
        report.add_section("B_same_block_receipts",
                           {"media_block_reads_delta": pulls, "summary": summary, "rows": rows})

        deltas, groups, schemes = [], [], []
        for step in range(3):
            step_before = media_pulls(base)
            receipt = request(base, "proofs", {"medium": "chalk", "first": SAME_BLOCK, "count": 1})
            step_after = media_pulls(base)
            deltas.append(step_after - step_before)
            groups.append(receipt["read_group"])
            schemes.append(receipt["read_scheme"])
            print(f"  错开请求#{step + 1}: 读块增量={step_after - step_before} 读组={receipt['read_group']} "
                  f"方案={receipt['read_scheme']} 裁决={receipt['blocks'][0]['outcome']} "
                  f"耗时={receipt['duration_ms']}ms")
        report.check("C 每轮完成后的新请求都重新读一块", deltas == [1, 1, 1], f"增量={deltas}")
        report.check("C 三个错开请求各开新读组且不同于合并轮",
                     len(set(groups)) == 3 and all(group != wave_group for group in groups),
                     f"wave={wave_group}, staggered={groups}")
        report.check("C 错开请求不再共享旧飞行（单飞 solo）",
                     all(scheme == "solo" for scheme in schemes), str(schemes))
        report.add_section("C_staggered_reread",
                           {"pull_deltas": deltas, "groups": groups, "schemes": schemes})


def section_mixed_hot(report, read_ms, digests):
    print("\n== D. 混合查 10/11/12（各 4 路）一轮跨过热发布 ==")
    with medium_home() as home, instance(home, read_ms=read_ms, coalesce=True) as base:
        policy_before = request(base, "policy")["active"]["number"]
        event_cursor = request(base, "events")
        pulls_before = media_pulls(base)

        threads, outcomes = start_wave(base, MIXED_SPECS)
        # 等合并飞行在服务端登记（Leader 正要进门控读盘），随即发布新代次
        trigger = {"observed": [], "waited_ms": None}
        began = time.monotonic()
        installed = None
        while time.monotonic() - began < 3:
            coalesce_view = request(base, "coalesce")
            if coalesce_view["active_flights"] >= 1:
                trigger["observed"] = [f"{flight['medium']}:{flight['blocks']}"
                                       for flight in coalesce_view["active"]]
                trigger["waited_ms"] = round((time.monotonic() - began) * 1000, 3)
                installed = request(base, "policy/install",
                                    {"base": policy_before,
                                     "limits": {"slice_blocks": 8, "gap_ms": 0}}, 201)
                break
            time.sleep(0.002)
        joined = join_wave(threads)
        time.sleep(0.05)  # 等事件落页
        pulls_after = media_pulls(base)
        policy_after = request(base, "policy")["active"]["number"]
        events_page = request(base,
                              f"events?run={event_cursor['run']}&after={event_cursor['next']}&limit=100")
        later = request(base, "proofs", {"medium": "chalk", "first": 11, "count": 1})

        rows = ok_rows(MIXED_SPECS, outcomes)
        print_rows(rows)
        summary = wave_summary(rows)
        pulls = pulls_after - pulls_before

        new_events = events_page["events"]
        started_at = {e["receipt"]: e["at_ns"] for e in new_events if e["event"] == "proof_started"}
        finished_at = {e["receipt"]: e["at_ns"] for e in new_events if e["event"] == "proof_finished"}
        policy_events = [e for e in new_events if e["event"] == "policy_changed"]
        wave_receipts = [row["receipt"] for row in rows]
        lo = min(started_at[r] for r in wave_receipts if r in started_at)
        hi = max(finished_at[r] for r in wave_receipts if r in finished_at)
        crossing = [{
            "sequence": event["sequence"], "edition": event["number"], "at_ns": event["at_ns"],
            "within_wave_window": lo <= event["at_ns"] <= hi,
            "offset_ms_from_first_start": round((event["at_ns"] - lo) / 1e6, 3),
            "wave_span_ms": round((hi - lo) / 1e6, 3),
        } for event in policy_events]
        edition_dist = dict(Counter(row["edition"] for row in rows))
        group_by_block = {}
        for row in rows:
            group_by_block.setdefault(row["block"], set()).add(row["read_group"])

        print(f"  热发布: base={policy_before} → new={installed['number'] if installed else None}，"
              f"策略当前代次={policy_after}；触发时在途飞行={trigger['observed']}（轮询等待 {trigger['waited_ms']}ms）")
        print(f"  回执代次分布（按受理时刻）: {edition_dist}")
        print(f"  事件交叉证据: {json.dumps(crossing, ensure_ascii=False)}")
        print(f"  块→读组: " + ", ".join(
            f"块{b}: {sorted(g)[0][-6:]}（{len(g)} 个组）" for b, g in sorted(group_by_block.items())))
        print(f"  混合轮介质读块增量={pulls}（3 个不同块各读一次）；轮后新请求代次={later['edition']} "
              f"方案={later['read_scheme']} 读块={later['group_block_reads']}")

        report.check("D 12 路全部拿到独立回执",
                     joined and len(rows) == 12 and summary["unique_receipts"] == 12, f"rows={len(rows)}")
        for block in (10, 11, 12):
            block_rows = [row for row in rows if row["requested_block"] == block]
            expected_outcome = EXPECTED_OUTCOME[block]
            # 第 11 块在演示盘上被确定性翻转过一个字节：观测摘要是损坏摘要，
            # 回执里的 expected 才是封存（原始配方）摘要；10/12 块与封存一致。
            observed_digest = digests["corrupt_digest"] if block == 11 else digests["seal_digests"][block]
            digest_ok = all(row["observed"] == observed_digest
                            and row["expected"] == digests["seal_digests"][block]
                            for row in block_rows)
            report.check(f"D 块 {block} 的 4 份回执块号/裁决/摘要正确（{OUTCOME_CN[expected_outcome]}）",
                         len(block_rows) == 4
                         and all(row["block"] == block and row["outcome"] == expected_outcome
                                 for row in block_rows) and digest_ok,
                         f"outcomes={[row['outcome'] for row in block_rows]}")
        report.check("D 每份回执都报告合并方案与正耗时",
                     all(row["scheme"] == "coalesced" and row["duration_ms"] > 0 for row in rows))
        report.check("D 同块 4 路共用一个读组、组内 4 路、本组只读 1 块",
                     all(len(group_by_block[b]) == 1 for b in group_by_block)
                     and all(row["group_requests"] == 4 and row["group_block_reads"] == 1 for row in rows))
        report.check("D 三个块各自一个合并读组（共 3 组）", len(summary["groups"]) == 3, str(summary["groups"]))
        report.check("D 混合轮介质读块 ≤ 6 且实测为 3", pulls == 3, f"pulls={pulls}")
        report.check("D 热发布成功安装为新代次且当前生效",
                     installed is not None and installed["number"] == policy_before + 1
                     and policy_after == policy_before + 1)
        report.check("D policy_changed 事件落在本轮受理—完成窗口内（真正跨过热发布）",
                     bool(crossing) and all(item["within_wave_window"] for item in crossing),
                     json.dumps(crossing, ensure_ascii=False))
        report.check("D 轮后新请求使用新代次并重新读盘",
                     later["edition"] == policy_before + 1 and later["group_block_reads"] == 1
                     and later["blocks"][0]["outcome"] == "mismatch")
        report.add_section("D_mixed_hot_cross", {
            "policy_before": policy_before, "policy_after": policy_after, "install": installed,
            "trigger": trigger, "edition_distribution": edition_dist, "crossing": crossing,
            "media_block_reads_delta": pulls,
            "group_by_block": {str(block): sorted(groups) for block, groups in group_by_block.items()},
            "post_wave_receipt": {"edition": later["edition"], "scheme": later["read_scheme"],
                                  "read_group": later["read_group"],
                                  "outcome": later["blocks"][0]["outcome"]},
            "summary": summary, "rows": rows,
        })


def section_cancel_sweep(report, read_ms):
    print("\n== E. 取消等待的一路 + 同通道全扫并行与覆盖证据 ==")
    with medium_home() as home, instance(home, read_ms=read_ms, coalesce=True) as base:
        # 保持默认方案（后台读组 16 块）：第一个扫片约 96ms，足以让 12 路
        # 合并核验的读组在同一 kiln 通道门控后排队，形成确定的并行争用。
        job = request(base, "sweeps", {"medium": "chalk"}, 202)["job"]
        deadline = time.monotonic() + 5
        rail_active = None
        while time.monotonic() < deadline:
            pulse = request(base, "pulse")
            if pulse["rails"]["kiln"]["active"] == "sweep":
                rail_active = pulse["rails"]["kiln"]
                break
            time.sleep(0.002)
        report.check("E 全扫先在 kiln 通道取得读组并推进", rail_active is not None, str(rail_active))

        progress = []
        monitoring = threading.Event()
        mon_started = time.monotonic()

        def monitor():
            while not monitoring.wait(0.005):
                try:
                    detail = request(base, f"sweeps/{job}")
                    progress.append({"t_ms": round((time.monotonic() - mon_started) * 1000, 1),
                                     "checked": detail["checked"], "state": detail["state"]})
                except Exception:
                    pass

        monitor_thread = threading.Thread(target=monitor, daemon=True)
        monitor_thread.start()

        wave_began = time.monotonic()
        threads, outcomes = start_wave(base, [SAME_BLOCK] * 12, cancel_at=0, cancel_timeout=0.005)

        # 事件驱动地等待全扫第一个 16 块读片发布覆盖：该发布发生在排队中的
        # 合并核验读组拿到通道之前，因此此刻 12 路波次仍在途，是“并行推进”
        # 的确定性证据，不依赖采样撞边界。
        first_advance = None
        advance_deadline = time.monotonic() + 10
        while time.monotonic() < advance_deadline:
            detail = request(base, f"sweeps/{job}")
            if detail["checked"] >= 16:
                first_advance = {"checked": detail["checked"], "state": detail["state"],
                                "at_ms": round((time.monotonic() - wave_began) * 1000, 1)}
                break
            time.sleep(0.005)

        joined = join_wave(threads)
        wave_window_ms = round((time.monotonic() - wave_began) * 1000, 1)
        monitoring.set()
        monitor_thread.join(timeout=2)
        time.sleep(0.05)
        coalesce_view = request(base, "coalesce")

        rows = ok_rows([SAME_BLOCK] * 12, outcomes)
        canceled = [item for item in outcomes if item and item["state"] == "canceled"]
        errored = [item for item in outcomes if item and item["state"] == "error"]
        print_rows(rows)
        print(f"  被取消的一路: {json.dumps(canceled, ensure_ascii=False)}")

        deadline = time.monotonic() + 60
        final_job = None
        while time.monotonic() < deadline:
            final_job = request(base, f"sweeps/{job}")
            if final_job["state"] in ("complete", "failed", "cancelled"):
                break
            time.sleep(0.05)
        print(f"  全扫终态: {final_job['state']} checked={final_job['checked']}/{final_job['total']} "
              f"outcomes={final_job['outcomes']} "
              f"findings={[(f['block'], f['outcome']) for f in final_job['findings']]}")
        print(f"  波次窗口 {wave_window_ms}ms；事件驱动首次覆盖推进: {json.dumps(first_advance, ensure_ascii=False)}")
        print(f"  监控采样点 {len(progress)} 个，覆盖序列={[p['checked'] for p in progress]}")

        coverage_monotonic = all(progress[i]["checked"] <= progress[i + 1]["checked"]
                                 for i in range(len(progress) - 1))

        flight_record = next((flight for flight in coalesce_view["recent"]
                               if flight["medium"] == "chalk" and flight["blocks"] == [SAME_BLOCK]), None)
        report.check("E 波次线程全部收束", joined)
        report.check("E 指定的一路确实放弃且未收到回执", len(canceled) == 1 and not errored,
                     json.dumps(canceled, ensure_ascii=False))
        report.check("E 其余 11 路全部拿到独立回执",
                     len(rows) == 11 and len({row["receipt"] for row in rows}) == 11, f"ok={len(rows)}")
        report.check("E 其余 11 路都看到第 11 块摘要不符",
                     all(row["outcome"] == "mismatch" and row["block"] == 11 for row in rows))
        report.check("E 11 路与被取消一路在服务端同属一个 12 路共享读组、只读 1 块",
                     len({row["read_group"] for row in rows}) == 1
                     and all(row["group_requests"] == 12 and row["group_block_reads"] == 1 for row in rows)
                     and flight_record is not None and flight_record["requests"] == 12
                     and flight_record["block_reads"] == 1,
                     f"flight={flight_record}")
        report.check("E 合并核验读组在 kiln 门控后排队等待同通道全扫读片（同通道争用但不互堵）",
                     flight_record is not None and flight_record["rail_wait_ms"] >= 30,
                     f"leader rail_wait_ms={flight_record and flight_record['rail_wait_ms']}")
        report.check("E 波次尚未收束时已观测到全扫首片 16 块覆盖发布（全扫并行推进）",
                     first_advance is not None and first_advance["checked"] >= 16,
                     json.dumps(first_advance, ensure_ascii=False))
        report.check("E 监控采样的覆盖计数单调不减", coverage_monotonic,
                     f"series={[p['checked'] for p in progress]}")
        report.check("E 全扫并行推进并完整覆盖 144 块",
                     final_job["state"] == "complete" and final_job["checked"] == 144
                     and final_job["total"] == 144 and sum(final_job["outcomes"].values()) == 144,
                     f"state={final_job['state']} checked={final_job['checked']}")
        report.check("E 全扫保留自己的第 11 块异常覆盖证据",
                     final_job["outcomes"]["mismatch"] == 1
                     and any(finding["block"] == 11 and finding["outcome"] == "mismatch"
                             for finding in final_job["findings"]),
                     json.dumps(final_job["findings"][:3], ensure_ascii=False))
        report.add_section("E_cancel_and_sweep", {
            "canceled": canceled, "ok_rows": rows,
            "wave_window_ms": wave_window_ms, "first_advance": first_advance,
            "progress_samples": progress, "coverage_monotonic": coverage_monotonic,
            "sweep_final": {key: final_job[key] for key in
                            ("job", "state", "checked", "total", "outcomes", "findings",
                             "first_edition", "last_edition", "recent_edition_blocks")},
            "flight_record": flight_record,
        })


def section_oneshot_mutation(report, read_ms, digests):
    print("\n== F. 一次性盘改写第 11 块内容：新请求不得拿到旧轮盘面结果 ==")
    with medium_home() as home, instance(home, read_ms=read_ms, coalesce=True) as base:
        face = Path(home) / "chalk.face"
        seal_record = json.loads((Path(home) / "seals.json").read_text(encoding="utf-8"))
        seal_digest_11 = next(medium for medium in seal_record["media"]
                              if medium["name"] == "chalk")["digests"][SAME_BLOCK]
        report.check("F 一次性盘封存摘要与演示配方一致", seal_digest_11 == digests["pristine_digest"])

        def wave12():
            before = media_pulls(base)
            threads, outcomes = start_wave(base, [SAME_BLOCK] * 12)
            join_wave(threads)
            after = media_pulls(base)
            rows = ok_rows([SAME_BLOCK] * 12, outcomes)
            return rows, after - before

        rows_r1, pulls_r1 = wave12()
        obs_r1 = rows_r1[0]["observed"]
        group_r1 = rows_r1[0]["read_group"]
        print(f"  改写前第 1 轮: {len(rows_r1)} 回执 全不符={all(r['outcome'] == 'mismatch' for r in rows_r1)} "
              f"读块={pulls_r1} 观测摘要={str(obs_r1)[:16]}… 读组={group_r1}")
        report.check("F 改写前一轮 12 路均看到损坏摘要且只读 1 块",
                     len(rows_r1) == 12 and pulls_r1 == 1
                     and all(r["observed"] == digests["corrupt_digest"] for r in rows_r1))

        # 改动一：把第 11 块写成封存清单对应的原始配方字节（修复盘面）
        with open(face, "r+b") as stream:
            stream.seek(SAME_BLOCK * BLOCK_BYTES)
            stream.write(digests["pristine_bytes"])
            stream.flush()
            import os
            os.fsync(stream.fileno())
        on_disk = face.read_bytes()[SAME_BLOCK * BLOCK_BYTES:(SAME_BLOCK + 1) * BLOCK_BYTES]
        report.check("F 盘上第 11 块已改为封存配方字节（独立读盘核对）",
                     hashlib.sha256(on_disk).hexdigest() == seal_digest_11)

        rows_r2, pulls_r2 = wave12()
        obs_r2 = rows_r2[0]["observed"]
        group_r2 = rows_r2[0]["read_group"]
        print(f"  修复后第 2 轮: {len(rows_r2)} 回执 全吻合={all(r['outcome'] == 'matched' for r in rows_r2)} "
              f"读块={pulls_r2} 观测摘要={str(obs_r2)[:16]}… 读组={group_r2}")
        report.check("F 修复后新一轮 12 路全部吻合且观测摘要等于封存摘要",
                     len(rows_r2) == 12 and pulls_r2 == 1
                     and all(r["outcome"] == "matched" and r["observed"] == seal_digest_11
                             for r in rows_r2))
        report.check("F 第 2 轮没有复用第 1 轮的旧结果（摘要与读组都已更新）",
                     obs_r2 != obs_r1 and group_r2 != group_r1)

        # 改动二：再把同一块写成全零，验证任意内容变更都被随后的新请求看到
        with open(face, "r+b") as stream:
            stream.seek(SAME_BLOCK * BLOCK_BYTES)
            stream.write(b"\x00" * BLOCK_BYTES)
            stream.flush()
            import os
            os.fsync(stream.fileno())
        before = media_pulls(base)
        receipt_r3 = request(base, "proofs", {"medium": "chalk", "first": SAME_BLOCK, "count": 1})
        after = media_pulls(base)
        block_r3 = receipt_r3["blocks"][0]
        zero_digest = hashlib.sha256(b"\x00" * BLOCK_BYTES).hexdigest()
        print(f"  清零后第 3 次请求: 裁决={OUTCOME_CN[block_r3['outcome']]} "
              f"观测摘要={str(block_r3['observed'])[:16]}… 读块增量={after - before} "
              f"方案={receipt_r3['read_scheme']}")
        report.check("F 再次改块后新请求读到全新内容（全零摘要不符），且重新读盘",
                     block_r3["outcome"] == "mismatch" and block_r3["observed"] == zero_digest
                     and block_r3["observed"] != obs_r2 and after - before == 1)
        report.add_section("F_oneshot_mutation", {
            "round1": {"rows": rows_r1, "media_block_reads": pulls_r1, "observed": obs_r1, "group": group_r1},
            "round2_repaired": {"rows": rows_r2, "media_block_reads": pulls_r2,
                                "observed": obs_r2, "group": group_r2},
            "round3_zeroed": {"outcome": block_r3["outcome"], "observed": block_r3["observed"],
                              "media_block_reads": after - before,
                              "scheme": receipt_r3["read_scheme"], "group": receipt_r3["read_group"]},
        })


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--read-ms", type=int, default=READ_MS, choices=range(0, 21),
                        help="每块演练等待毫秒（工单要求 6）")
    parser.add_argument("--save-report", type=Path, default=None, help="把完整 JSON 证据写入该路径")
    args = parser.parse_args()

    digests = recipe_digests()
    report = Checklist()
    print(f"砧隙 r005 同块合并实测 · read-ms={args.read_ms} · 客户端=12 · "
          f"时间={time.strftime('%Y-%m-%d %H:%M:%S')}")

    comparison = section_ab(report, args.read_ms, 12, digests)
    section_same_and_staggered(report, args.read_ms, 12, digests)
    section_mixed_hot(report, args.read_ms, digests)
    section_cancel_sweep(report, args.read_ms)
    section_oneshot_mutation(report, args.read_ms, digests)

    result = {
        "task": "r005-same-block-coalesce",
        "read_ms": args.read_ms,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "all_passed": report.passed(),
        "checks_passed": sum(1 for item in report.checks if item["ok"]),
        "checks_total": len(report.checks),
        "comparison": comparison,
        "sections": report.sections,
        "checks": report.checks,
    }
    print("\n== 汇总 ==")
    print(json.dumps({"comparison": comparison,
                      "checks_passed": result["checks_passed"],
                      "checks_total": result["checks_total"],
                      "all_passed": result["all_passed"]}, ensure_ascii=False, indent=2))
    if args.save_report:
        args.save_report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"完整 JSON 证据已写入 {args.save_report}")
    print("COALESCE_CHECK_RESULT " + json.dumps(
        {"all_passed": result["all_passed"],
         "passed": result["checks_passed"], "total": result["checks_total"]}, ensure_ascii=False))
    raise SystemExit(0 if report.passed() else 1)


if __name__ == "__main__":
    main()
