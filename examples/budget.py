"""对照带到期预算的即时核验：空闲、部分判明、等通道直到到期，并演练热发布穿越与到期后继续服务。"""

import argparse
import json
from threading import Thread
from time import monotonic, sleep

from access import eventually, install, request, wait_job
from instance import instance, medium_home


FIRST, COUNT, BUDGET = 10, 4, 50
READ_MS = 6
PROOF_BODY = {"medium": "chalk", "first": FIRST, "count": COUNT}


def verdict_line(receipt):
    blocks = {item["block"]: item["outcome"] for item in receipt["blocks"]}
    return [blocks.get(number, "未判定") for number in range(FIRST, FIRST + COUNT)]


def timed_proof(base, **extra):
    began = monotonic()
    receipt = request(base, "proofs", {**PROOF_BODY, **extra})
    receipt["client_ms"] = round((monotonic() - began) * 1000, 3)
    return receipt


def summarize(label, receipt):
    decided = [item["block"] for item in receipt["blocks"]]
    print(json.dumps({
        "对照": label,
        "receipt": receipt["receipt"][:8],
        "client_ms": receipt["client_ms"],
        "server_duration_ms": receipt["duration_ms"],
        "wait_ms": receipt["wait_ms"],
        "budget_ms": receipt["budget_ms"],
        "timed_out": receipt["timed_out"],
        "逐块裁决(块10-13)": verdict_line(receipt),
        "已判明块": decided,
        "未判明范围": receipt["pending"],
        "异常块": [item["block"] for item in receipt["blocks"] if item["outcome"] == "mismatch"],
    }, ensure_ascii=False), flush=True)


def idle_case(base):
    """空闲通道：50 毫秒预算足够读完四块（4×6 毫秒），第 11 块必须判为摘要不符。"""
    receipt = timed_proof(base, budget_ms=BUDGET)
    summarize("空闲通道+预算", receipt)
    assert receipt["timed_out"] is False and len(receipt["blocks"]) == 4
    assert receipt["client_ms"] < 85, f"带预算请求应在 85 毫秒内返回，实际 {receipt['client_ms']} 毫秒"
    verdicts = verdict_line(receipt)
    assert verdicts == ["matched", "mismatch", "matched", "matched"], verdicts
    assert receipt["pending"] == {"first": None, "count": 0}
    return receipt


def with_sweep(base, operation, slice_blocks=None):
    """在同通道全扫占用下运行一次对照，结束后无论成败都取消作业。

    slice_blocks 缩小后台读组，让等待中的前台请求在预算内拿到确定的读取窗口；
    缺省的 16 块读组（约 96 毫秒）则用于验证预算耗尽时连第一块都判不了。
    """
    base_edition = request(base, "policy")["active"]["number"]
    installed = None
    if slice_blocks is not None:
        installed = install(base, base_edition, slice_blocks, 0)["number"]
    queued = request(base, "sweeps", {"medium": "copper"}, 202)
    try:
        eventually(lambda: request(base, "pulse"),
                   lambda pulse: pulse["rails"]["kiln"]["active"] == "sweep")
        return operation(queued["job"])
    finally:
        request(base, f"sweeps/{queued['job']}/cancel", {})
        wait_job(base, queued["job"], "cancelled", "complete")
        if installed is not None:
            request(base, "policy/restore", {"base": installed, "origin": base_edition}, 201)


def partial_case(base):
    """只读得到部分：全扫以 8 块（48 毫秒）读组占线，请求落在新读组中段。

    请求先等约 24 毫秒拿到通道，50 毫秒预算内只剩约 24 毫秒读取窗口：第 10、11、12
    块逐块判明（第 11 块确实判为摘要不符），第 13 块未判定，回执交付连续前缀加未判明范围。
    """
    receipt = None

    def attempt(_):
        nonlocal receipt
        sleep(0.024)
        receipt = timed_proof(base, budget_ms=BUDGET)
        return 1 <= len(receipt["blocks"]) <= 3

    for _ in range(8):
        if with_sweep(base, attempt, slice_blocks=8):
            break
    assert receipt is not None and 1 <= len(receipt["blocks"]) <= 3, "重试窗口内未复现部分判明工况。"
    summarize("部分判明+预算", receipt)
    assert receipt["timed_out"] is True
    decided = [item["block"] for item in receipt["blocks"]]
    assert 1 <= len(decided) <= 3, decided
    assert decided == list(range(FIRST, FIRST + len(decided))), "已交付的必须是连续前缀"
    assert receipt["pending"]["first"] == FIRST + len(decided)
    assert receipt["pending"]["count"] == COUNT - len(decided)
    verdicts = verdict_line(receipt)
    assert verdicts[1] == "mismatch", "第 11 块应已确实判为摘要不符"
    assert "未判定" in verdicts, "到期时必须留下未判明范围"
    assert receipt["client_ms"] < 85, f"带预算请求应在 85 毫秒内返回，实际 {receipt['client_ms']} 毫秒"
    return receipt


def wait_case(base):
    """等通道直到到期：全扫的 16 块读组还要约 96 毫秒，50 毫秒预算内连第一块都判不了。"""
    def attempt(job):
        nonlocal receipt
        receipt = timed_proof(base, budget_ms=BUDGET)
        held["job"] = job
        return receipt["blocks"] == []

    receipt, held = None, {}
    for _ in range(8):
        if with_sweep(base, attempt):
            break
    assert receipt is not None and receipt["blocks"] == [], "重试窗口内未复现等通道到期工况。"
    summarize("等通道直到到期+预算", receipt)
    assert receipt["timed_out"] is True
    assert receipt["blocks"] == [], "通道未释放前不得产出任何块结论"
    assert receipt["pending"] == {"first": FIRST, "count": COUNT}, "连第一块都还没有判定"
    assert receipt["wait_ms"] >= BUDGET
    assert receipt["client_ms"] < 85, f"带预算请求应在 85 毫秒内返回，实际 {receipt['client_ms']} 毫秒"
    return receipt, held["job"]


def unbounded_case(base):
    """不带预算的同一请求在通道争用下仍等待并返回完整四块结果。"""
    receipt = {}

    def attempt(_):
        receipt.update(timed_proof(base))
        return len(receipt["blocks"]) == COUNT

    assert with_sweep(base, attempt)
    summarize("等通道无预算", receipt)
    assert receipt["budget_ms"] is None
    assert receipt["timed_out"] is False and len(receipt["blocks"]) == 4
    assert verdict_line(receipt) == ["matched", "mismatch", "matched", "matched"]
    assert receipt["duration_ms"] >= BUDGET, "无预算调用应一直等到完整结果"
    return receipt


def hot_publish_case(base):
    """一笔带预算请求在等待通道期间跨过方案热发布：回执只能包含本请求自己读到的块结论。"""
    holder = {}

    def attempt(job):
        initial = request(base, "policy")["active"]["number"]
        worker = Thread(target=lambda: holder.update(receipt=timed_proof(base, budget_ms=BUDGET)))
        worker.start()
        sleep(0.012)
        edition = install(base, initial, 3, 5)["number"]
        worker.join(timeout=5)
        assert not worker.is_alive(), "到期预算请求没有按时退出"
        holder.update(initial=initial, edition=edition, job=job)
        return holder["receipt"]["timed_out"] is True

    assert with_sweep(base, attempt)
    receipt, initial, edition = holder["receipt"], holder["initial"], holder["edition"]
    summarize("等待中跨热发布+预算", receipt)
    assert receipt["edition"] == initial, "回执归属受理时的代次，不得被热发布改写"
    assert edition > initial
    assert all(item["block"] in range(FIRST, FIRST + COUNT) for item in receipt["blocks"])
    assert len({item["block"] for item in receipt["blocks"]}) == len(receipt["blocks"]), "块结论不得串单"
    assert receipt["timed_out"] is True
    return receipt, holder["job"], initial, edition


def continuation_case(base, held_job, edition):
    """到期退出后同一进程的全扫和后续抽查都要继续，且后续回执不借用此前任何请求的结论。"""
    report = wait_job(base, held_job, "cancelled", "complete")
    followup = timed_proof(base, first=11, count=1, budget_ms=BUDGET)
    summarize("到期后同进程抽查", followup)
    assert followup["timed_out"] is False and len(followup["blocks"]) == 1
    assert followup["blocks"][0]["block"] == 11 and followup["blocks"][0]["outcome"] == "mismatch"
    assert report["state"] in ("cancelled", "complete") and report["checked"] > 0
    assert followup["edition"] == edition, "新请求应采纳热发布后的代次"
    assert followup["receipt"] != report["job"]
    full = timed_proof(base, first=10, count=4)
    assert len(full["blocks"]) == 4 and verdict_line(full) == ["matched", "mismatch", "matched", "matched"]
    return followup, full


def invalid_case(base):
    bad_budget = request(base, "proofs", {**PROOF_BODY, "budget_ms": 0}, 422)
    bad_field = request(base, "proofs", {**PROOF_BODY, "budget_ms": 50, "extra": 1}, 422)
    print(json.dumps({"参数校验": [bad_budget["error"], bad_field["error"]]}, ensure_ascii=False), flush=True)


def run(base):
    invalid_case(base)
    idle_case(base)
    partial_case(base)
    _, held_job = wait_case(base)
    unbounded_case(base)
    _, held_job, initial, edition = hot_publish_case(base)
    continuation_case(base, held_job, edition)
    pulse = request(base, "pulse")
    print(json.dumps({
        "收尾": "同一进程继续服务",
        "run": pulse["run"],
        "proof_samples": pulse["proof_latency"]["samples"],
        "totals": pulse["totals"],
        "from_edition": initial, "to_edition": edition,
    }, ensure_ascii=False), flush=True)


def main():
    global BUDGET
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--read-ms", type=int, default=READ_MS, choices=(4, 6, 8))
    parser.add_argument("--budget-ms", type=int, default=BUDGET)
    args = parser.parse_args()
    BUDGET = args.budget_ms
    with medium_home() as home, instance(home, read_ms=args.read_ms) as base:
        run(base)


if __name__ == "__main__":
    main()
