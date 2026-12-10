"""交接班留存台账。

把会被全扫内存窗口（最近 24 个终态）挤掉的作业，按可核对的原因沉淀到
有界的交接记录里。台账只保存复核所需的紧凑证据，总量受配置字节上限约束；
所有留存、到期、容量淘汰、手动释放都写入追加式审计，维护者可凭原编号
查清每一单“为什么仍可查 / 为什么已经到期”。

安全边界：
- 本模块只管理 ``handover.json`` 中的交接记录，从不回收 ``SweepDesk``
  在册作业，也不修改任何已发出的块裁决；
- 块结论的复核是只读的（``recheck`` 重新走同一套读语义）；
- 落盘由独立写线程合并执行，查询路径不等待磁盘 I/O。
"""

import argparse
import copy
import json
import threading
import time
from collections import Counter, deque
from pathlib import Path

from .atomicfile import store_bytes
from .problems import Problem, integer
from .sweepjobs import TERMINAL

FORMAT = "anvilgap-handover/1"
DEFAULT_CAP_BYTES = 256 * 1024  # 配置的 256 KiB
MIN_CAP_BYTES = 1024
MAX_CAP_BYTES = 64 * 1024 * 1024
DEFAULT_TTL_SECONDS = 0  # 0 表示不按墙钟到期
MAX_TTL_SECONDS = 30 * 86400
AUDIT_LIMIT = 300
EVIDENCE_LIMIT = 8

# 交接类别与容量压力下的保留优先级（数值越大越晚被淘汰）。
KLASS_ROUTINE = "routine"
KLASS_BOUNDARY = "cancel_boundary"
KLASS_ANOMALY = "anomaly"
KLASSES = (KLASS_ROUTINE, KLASS_BOUNDARY, KLASS_ANOMALY)
KLASS_PRIORITY = {KLASS_ROUTINE: 0, KLASS_BOUNDARY: 1, KLASS_ANOMALY: 2}

RETAIN_ANOMALY = "retain_anomaly"
RETAIN_BOUNDARY = "retain_cancel_boundary"
RETAIN_TERMINAL = "retain_terminal"

REASON_LABELS = {
    RETAIN_ANOMALY: "含异常块证据，按追踪异常优先留存",
    RETAIN_BOUNDARY: "取消边界作业，留存已接手读组的边界证据",
    RETAIN_TERMINAL: "普通终态作业，归档留存",
    "job_still_running": "作业仍在运行，在册且不得回收",
    "terminal_window": "终态作业仍在最近 24 单内存窗口内",
    "handover_retained": "交接台账在管",
    "ttl_expired": "超过配置到期时间，清理时按到期原因移除",
    "capacity_evicted": "达到容量上限，按优先级与最久未留顺序淘汰",
    "capacity_compacted": "单条记录超过剩余容量，压缩证据后留存",
    "manual_release": "值班人员手动释放该交接记录",
    "never_seen": "该编号从未出现在本进程或台账中",
}


def now_ms():
    return int(time.time() * 1000)


def compact_verdict(result):
    """把逐块裁决压缩为复核证据所需的最小字段集。"""
    return {
        "block": result["block"],
        "outcome": result["outcome"],
        "expected_bytes": result["expected_bytes"],
        "observed_bytes": result["observed_bytes"],
        "expected": result.get("expected"),
        "observed": result.get("observed"),
        "edition": result.get("edition"),
    }


def build_record(job):
    """从已终态的 SweepJob 构造紧凑交接记录（不触碰磁盘与锁）。"""
    pub = job.public()
    outcomes = pub["outcomes"]
    anomaly_blocks = sum(outcomes.get(name, 0) for name in ("mismatch", "short", "unreadable"))
    findings = [compact_verdict(item) for item in pub["findings"][:EVIDENCE_LIMIT]]
    # 覆盖率里的 findings 有 48 条上限；类别以分类计数为准。
    has_anomaly = anomaly_blocks > 0 or bool(findings)
    cancelled = pub["state"] == "cancelled" and pub["checked"] < pub["total"]

    if has_anomaly:
        klass, retain_reason = KLASS_ANOMALY, RETAIN_ANOMALY
    elif cancelled:
        klass, retain_reason = KLASS_BOUNDARY, RETAIN_BOUNDARY
    else:
        klass, retain_reason = KLASS_ROUTINE, RETAIN_TERMINAL

    boundary = None
    if pub["state"] == "cancelled":
        last_group = [compact_verdict(item) for item in getattr(job, "last_group", [])]
        boundary = {
            "checked": pub["checked"],
            "total": pub["total"],
            "first_edition": pub["first_edition"],
            "last_edition": pub["last_edition"],
            "outcomes": dict(outcomes),
            "last_group": last_group,
        }

    return {
        "job": pub["job"],
        "medium": pub["medium"],
        "seal": pub["seal"],
        "state": pub["state"],
        "klass": klass,
        "retain_reason": retain_reason,
        "total": pub["total"],
        "checked": pub["checked"],
        "outcomes": dict(outcomes),
        "anomaly_blocks": anomaly_blocks,
        "findings": findings,
        "omitted_findings": pub["omitted_findings"],
        "first_edition": pub["first_edition"],
        "last_edition": pub["last_edition"],
        "boundary": boundary,
        "compacted": False,
        "retained_ms": now_ms(),
        "expires_ms": None,
    }


class HandoverDesk:
    def __init__(self, home, events, cap_bytes=DEFAULT_CAP_BYTES, ttl_seconds=DEFAULT_TTL_SECONDS):
        self.home = Path(home)
        self.path = self.home / "handover.json"
        self.events = events
        self.cap_bytes = integer(cap_bytes, MIN_CAP_BYTES, MAX_CAP_BYTES, "交接台账容量")
        self.ttl_seconds = integer(ttl_seconds, 0, MAX_TTL_SECONDS, "交接记录到期秒数")
        self.cond = threading.Condition(threading.RLock())
        self.records = {}
        self.audit = deque(maxlen=AUDIT_LIMIT)
        self.seq = 0
        self.persisted_seq = 0
        self.counters = Counter()
        self.persist_error = None
        self.load_error = None
        self.last_file_bytes = None
        self.sweeps = None  # 由 VerifyService 装配，仅用于 trace 对照在册状态
        self._dirty = False
        self._stopping = False
        self._load()
        self.writer = threading.Thread(target=self._flush_loop, name="anvilgap-handover-write", daemon=True)
        self.writer.start()

    # ------------------------------------------------------------------ 载入
    def _load(self):
        if not self.path.exists():
            return
        try:
            raw = self.path.read_bytes()
            if len(raw) > MAX_CAP_BYTES + (1 << 20):
                raise ValueError("交接台账文件超过可载入上限。")
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict) or data.get("format") != FORMAT:
                raise ValueError("交接台账格式标识不符。")
            loaded = {}
            for item in data.get("records", []):
                if not isinstance(item, dict) or not isinstance(item.get("job"), str):
                    raise ValueError("交接记录条目无效。")
                if item.get("klass") not in KLASSES or not isinstance(item.get("retained_ms"), int):
                    raise ValueError("交接记录类别或时间字段无效。")
                loaded[item["job"]] = item
            entries = data.get("audit", [])
            if not isinstance(entries, list):
                raise ValueError("交接审计无效。")
            self.records = loaded
            for entry in entries[-AUDIT_LIMIT:]:
                if isinstance(entry, dict) and isinstance(entry.get("seq"), int):
                    self.audit.append(entry)
            seq = data.get("seq", 0)
            self.seq = seq if type(seq) is int and seq >= 0 else 0
            self.persisted_seq = self.seq
            counters = data.get("counters", {})
            if isinstance(counters, dict):
                self.counters = Counter({k: int(v) for k, v in counters.items() if isinstance(v, (int, float))})
            self.last_file_bytes = self.path.stat().st_size
        except (OSError, ValueError, UnicodeError, json.JSONDecodeError) as exc:
            self.load_error = f"{type(exc).__name__}: {exc}"
            quarantine = self.path.with_name(f"handover.json.corrupt-{now_ms()}")
            try:
                self.path.rename(quarantine)
                detail = str(quarantine)
            except OSError:
                detail = "无法隔离损坏文件"
            self.events.add("handover_ledger_recovered", error=self.load_error, quarantine=detail)
            with self.cond:
                self._audit_locked("recover", None, reason="ledger_recovered", detail={"error": self.load_error, "quarantine": detail})

    # ------------------------------------------------------------------ 审计
    def _audit_locked(self, action, job, *, reason, **detail):
        self.seq += 1
        entry = {"seq": self.seq, "at_ms": now_ms(), "action": action, "job": job,
                 "reason": reason, **detail}
        self.audit.append(entry)
        return entry

    def _mark_dirty_locked(self):
        self._dirty = True
        self.cond.notify_all()

    # ------------------------------------------------------------- 字节计量
    def _record_size_locked(self, record):
        return len(json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    def _records_bytes_locked(self):
        return len(json.dumps(list(self.records.values()), ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8"))

    def _usage_locked(self):
        by_class = {name: {"count": 0, "bytes": 0} for name in KLASSES}
        oldest = newest = None
        for record in self.records.values():
            bucket = by_class[record["klass"]]
            bucket["count"] += 1
            bucket["bytes"] += self._record_size_locked(record)
            retained = record["retained_ms"]
            oldest = retained if oldest is None else min(oldest, retained)
            newest = retained if newest is None else max(newest, retained)
        records_bytes = self._records_bytes_locked()
        ratio = records_bytes / self.cap_bytes if self.cap_bytes else 0.0
        pressure = "full" if records_bytes >= self.cap_bytes else ("tight" if ratio >= 0.8 else "ok")
        return {
            "format": FORMAT,
            "path": str(self.path),
            "cap_bytes": self.cap_bytes,
            "records_bytes": records_bytes,
            "free_bytes": max(0, self.cap_bytes - records_bytes),
            "fill_ratio": round(ratio, 4),
            "pressure": pressure,
            "records": len(self.records),
            "by_class": by_class,
            "audit_entries": len(self.audit),
            "audit_limit": AUDIT_LIMIT,
            "ttl_seconds": self.ttl_seconds,
            "counters": dict(self.counters),
            "oldest_retained_ms": oldest,
            "newest_retained_ms": newest,
            "seq": self.seq,
            "persisted_seq": self.persisted_seq,
            "persist_ok": self.persist_error is None,
            "persist_error": self.persist_error,
            "load_error": self.load_error,
            "file_bytes": self.last_file_bytes,
        }

    def usage(self):
        with self.cond:
            usage = self._usage_locked()
        if self.path.exists():
            try:
                usage["file_bytes"] = self.path.stat().st_size
            except OSError:
                pass
        return usage

    # ------------------------------------------------------------- 留存/淘汰
    def archive(self, job):
        """SweepDesk 在作业进入终态后调用；只做内存提交，落盘异步合并。"""
        if getattr(job, "state", None) not in TERMINAL:
            return None
        record = build_record(job)
        if self.ttl_seconds > 0:
            record["expires_ms"] = record["retained_ms"] + self.ttl_seconds * 1000
        removed = []
        with self.cond:
            if job.number in self.records:
                return self.records[job.number]
            self.records[job.number] = record
            self.counters["retained"] += 1
            self._audit_locked("retain", job.number, medium=record["medium"], klass=record["klass"],
                               reason=record["retain_reason"], bytes=self._record_size_locked(record))
            removed = self._enforce_locked(trigger="admit")
            self._mark_dirty_locked()
            snapshot = self._usage_locked()
        self.events.add("handover_retained", job=job.number, medium=record["medium"],
                        klass=record["klass"], reason=record["retain_reason"],
                        records=len(self.records), records_bytes=snapshot["records_bytes"])
        for item in removed:
            self.events.add("handover_record_removed", job=item["job"], medium=item.get("medium"),
                            reason=item["reason"], bytes=item["bytes"], trigger=item.get("trigger"))
        return record

    def _expire_locked(self, trigger):
        if self.ttl_seconds <= 0 and all(r.get("expires_ms") is None for r in self.records.values()):
            return []
        now = now_ms()
        removed = []
        for number in list(self.records):
            record = self.records[number]
            expires = record.get("expires_ms")
            if expires is not None and expires <= now:
                self._remove_locked(number, "ttl_expired", trigger, removed)
        return removed

    def _evict_for_capacity_locked(self, trigger):
        removed = []
        while self._records_bytes_locked() > self.cap_bytes and self.records:
            candidate = min(self.records.values(),
                            key=lambda r: (KLASS_PRIORITY[r["klass"]], r["retained_ms"], r["job"]))
            size = self._record_size_locked(candidate)
            if size > self.cap_bytes and len(self.records) == 1:
                # 单条记录本身超出容量：先压缩证据，保证容量不变量成立。
                if not candidate.get("compacted"):
                    candidate["findings"] = [
                        {"block": item["block"], "outcome": item["outcome"],
                         "observed_bytes": item["observed_bytes"], "edition": item.get("edition")}
                        for item in candidate["findings"]
                    ]
                    if candidate.get("boundary"):
                        candidate["boundary"]["last_group"] = [
                            {"block": item["block"], "outcome": item["outcome"],
                             "observed_bytes": item["observed_bytes"]}
                            for item in candidate["boundary"]["last_group"]
                        ]
                    candidate["compacted"] = True
                    self._audit_locked("compact", candidate["job"], medium=candidate["medium"],
                                       reason="capacity_compacted", bytes=size)
                    self.counters["compacted"] += 1
                    continue
                # 压缩后仍超限（配置极小），只能移除该记录并留下原因。
            self._remove_locked(candidate["job"], "capacity_evicted", trigger, removed)
        return removed

    def _remove_locked(self, number, reason, trigger, removed):
        record = self.records.pop(number)
        size = self._record_size_locked(record)
        self.counters["evicted_capacity" if reason == "capacity_evicted"
                      else "expired_ttl" if reason == "ttl_expired" else "released"] += 1
        self._audit_locked("evict" if reason in ("capacity_evicted", "ttl_expired") else "release",
                           number, medium=record["medium"], klass=record["klass"], reason=reason,
                           bytes=size, trigger=trigger)
        removed.append({"job": number, "medium": record["medium"], "klass": record["klass"],
                        "reason": reason, "bytes": size, "at_ms": now_ms()})

    def _enforce_locked(self, trigger):
        removed = self._expire_locked(trigger)
        removed.extend(self._evict_for_capacity_locked(trigger))
        return removed

    # ------------------------------------------------------------- 操作入口
    def cleanup(self):
        with self.cond:
            before = self._usage_locked()
            removed = self._enforce_locked(trigger="cleanup")
            self._audit_locked("cleanup", None, reason="manual_cleanup",
                               removed=len(removed), before_bytes=before["records_bytes"],
                               after_bytes=self._records_bytes_locked())
            self._mark_dirty_locked()
            after = self._usage_locked()
        flushed = self.flush_now()
        self.events.add("handover_cleanup", removed=len(removed), records_bytes=after["records_bytes"],
                        flushed=flushed)
        return {"removed": removed, "usage_before": before, "usage_after": after, "flushed": flushed}

    def configure(self, cap_bytes, ttl_seconds):
        cap = integer(cap_bytes, MIN_CAP_BYTES, MAX_CAP_BYTES, "交接台账容量")
        ttl = integer(ttl_seconds, 0, MAX_TTL_SECONDS, "交接记录到期秒数")
        with self.cond:
            old_cap, old_ttl = self.cap_bytes, self.ttl_seconds
            self.cap_bytes, self.ttl_seconds = cap, ttl
            for record in self.records.values():
                record["expires_ms"] = record["retained_ms"] + ttl * 1000 if ttl > 0 else None
            removed = self._enforce_locked(trigger="configure")
            self._audit_locked("configure", None, reason="config_changed",
                               cap_bytes=cap, ttl_seconds=ttl, old_cap_bytes=old_cap, old_ttl_seconds=old_ttl,
                               removed=len(removed))
            self._mark_dirty_locked()
            usage = self._usage_locked()
        self.flush_now()
        return {"config": {"cap_bytes": cap, "ttl_seconds": ttl}, "removed": removed, "usage": usage}

    def release(self, job):
        with self.cond:
            if job not in self.records:
                raise Problem(404, "handover_record_missing",
                              "交接台账中没有该编号；请用 handover/trace 查询其到期或淘汰原因。", job=job)
            removed = []
            self._remove_locked(job, "manual_release", "operator", removed)
            self._mark_dirty_locked()
            usage = self._usage_locked()
        self.flush_now()
        self.events.add("handover_record_released", job=job, reason="manual_release")
        return {"released": job, "reason": "manual_release", "usage": usage}

    def record_detail(self, job):
        with self.cond:
            record = self.records.get(job)
            if record is None:
                raise Problem(404, "handover_record_absent",
                              "该单已不在交接台账，可能已到期或被容量清理；请查 handover/trace。", job=job)
            return copy.deepcopy(record)

    def list_records(self, medium, klass, limit):
        now = now_ms()
        with self.cond:
            items = list(self.records.values())
            records_bytes = self._records_bytes_locked()
            cap_bytes = self.cap_bytes
            if medium:
                items = [r for r in items if r["medium"] == medium]
            if klass:
                items = [r for r in items if r["klass"] == klass]
            items.sort(key=lambda r: (r["retained_ms"], r["job"]), reverse=True)
            page = []
            for record in items[:limit]:
                page.append({
                    "job": record["job"], "medium": record["medium"], "seal": record["seal"],
                    "state": record["state"], "klass": record["klass"],
                    "retain_reason": record["retain_reason"],
                    "reason_text": REASON_LABELS[record["retain_reason"]],
                    "total": record["total"], "checked": record["checked"],
                    "outcomes": dict(record["outcomes"]), "anomaly_blocks": record["anomaly_blocks"],
                    "findings": len(record["findings"]), "has_boundary": record["boundary"] is not None,
                    "compacted": record["compacted"],
                    "retained_ms": record["retained_ms"], "expires_ms": record["expires_ms"],
                    "age_ms": now - record["retained_ms"],
                    "expires_in_ms": (record["expires_ms"] - now) if record["expires_ms"] else None,
                    "bytes": self._record_size_locked(record),
                })
        return {"records": page, "total": len(items), "cap_bytes": cap_bytes,
                "records_bytes": records_bytes, "limit": limit}

    def audit_page(self, after, limit):
        with self.cond:
            oldest = self.audit[0]["seq"] if self.audit else self.seq + 1
            if after is not None:
                integer(after, 0, self.seq, "审计游标")
            cursor = self.seq - limit if after is None else after
            entries = [dict(entry) for entry in self.audit if entry["seq"] > cursor][:limit]
            return {"oldest": oldest, "head": self.seq,
                    "next": entries[-1]["seq"] if entries else self.seq, "entries": entries}

    # ------------------------------------------------------------- 编号溯源
    def trace(self, job, sweeps=None):
        """按原编号说明每一单当前为什么仍可查或已经到期。

        两层留存相互独立：``SweepDesk`` 的最近 24 个终态内存窗口（GET
        sweeps/{job}）与本台账的有界持久记录。返回值同时给出两层状态，
        ``disposition`` 表示此刻最直接的可查询去向。
        """
        live = None
        if sweeps is not None:
            live = sweeps.roster_view(job)
        with self.cond:
            record = self.records.get(job)
            decisions = [dict(entry) for entry in self.audit if entry.get("job") == job][-20:]
            now = now_ms()
            if record is not None:
                handover_state = "retained"
                handover_reason = record["retain_reason"]
            elif decisions:
                last_reason = decisions[-1].get("reason", "unknown")
                handover_state = last_reason if last_reason in REASON_LABELS else "removed"
                handover_reason = last_reason
            else:
                handover_state = "never_archived"
                handover_reason = "never_seen"

            query_paths = []
            if live is not None:
                query_paths.append("sweeps_roster")
            if record is not None:
                query_paths.append("handover_ledger")

            if record is not None:
                disposition, reason = "handover_retained", record["retain_reason"]
            elif live is not None and live["state"] not in TERMINAL:
                disposition, reason = "live_running", "job_still_running"
            elif live is not None:
                disposition, reason = "live_roster", "terminal_window"
            elif handover_state in REASON_LABELS:
                disposition, reason = handover_state, handover_reason
            else:
                disposition, reason = "unknown", "never_seen"
            return {
                "job": job, "now_ms": now,
                "disposition": disposition, "reason": reason,
                "reason_text": REASON_LABELS.get(reason, reason),
                "handover_state": handover_state,
                "handover_reason": handover_reason,
                "handover_reason_text": REASON_LABELS.get(handover_reason, handover_reason),
                "query_paths": query_paths,
                "live": live,
                "record": copy.deepcopy(record) if record is not None else None,
                "decisions": decisions,
            }

    # ------------------------------------------------------------- 只读复核
    def recheck(self, job, proofs):
        with self.cond:
            record = self.records.get(job)
            if record is None:
                raise Problem(404, "handover_record_absent",
                              "该单已不在交接台账，无法凭原编号复核留存证据。", job=job)
            # 取出隔离快照，复核期间台账清理/压缩不得影响比对。
            stored = {
                "medium": record["medium"], "state": record["state"], "checked": record["checked"],
                "findings": [dict(item) for item in record["findings"]],
                "boundary": None,
            }
            if record.get("boundary"):
                boundary = record["boundary"]
                stored["boundary"] = {
                    "checked": boundary["checked"], "total": boundary["total"],
                    "outcomes": dict(boundary["outcomes"]),
                    "last_group": [dict(item) for item in boundary.get("last_group", [])],
                }
        evidence = []
        unchanged = True
        for item in stored["findings"]:
            fresh = proofs.read(stored["medium"], item["block"], 1)["blocks"][0]
            match = (fresh["outcome"] == item["outcome"]
                     and fresh["observed_bytes"] == item["observed_bytes"]
                     and (not item.get("observed") or fresh["observed"] == item["observed"]))
            unchanged = unchanged and match
            evidence.append({
                "scope": "finding", "block": item["block"],
                "stored_outcome": item["outcome"], "live_outcome": fresh["outcome"],
                "stored_observed_bytes": item["observed_bytes"],
                "live_observed_bytes": fresh["observed_bytes"],
                "stored_observed": item.get("observed"), "live_observed": fresh["observed"],
                "match": match,
            })
        boundary_checks = []
        boundary = stored.get("boundary")
        boundary_ok = True
        if boundary is not None:
            counted = sum(boundary["outcomes"].values())
            boundary_ok = (stored["state"] == "cancelled"
                           and boundary["checked"] == stored["checked"]
                           and counted == boundary["checked"]
                           and 0 <= boundary["checked"] <= boundary["total"])
            for item in boundary.get("last_group", []):
                fresh = proofs.read(stored["medium"], item["block"], 1)["blocks"][0]
                match = (fresh["outcome"] == item["outcome"]
                         and fresh["observed_bytes"] == item["observed_bytes"]
                         and (item.get("observed") is None or fresh["observed"] == item["observed"]))
                unchanged = unchanged and match and boundary_ok
                boundary_checks.append({
                    "scope": "boundary_group", "block": item["block"],
                    "stored_outcome": item["outcome"], "live_outcome": fresh["outcome"],
                    "stored_observed_bytes": item["observed_bytes"],
                    "live_observed_bytes": fresh["observed_bytes"], "match": match,
                })
        return {
            "job": job, "medium": stored["medium"], "checked_at_ms": now_ms(),
            "evidence": evidence, "boundary_blocks": boundary_checks,
            "boundary_invariant": boundary_ok,
            "conclusion_unchanged": bool(unchanged and boundary_ok),
        }

    # ------------------------------------------------------------- 持久化
    def _document_locked(self):
        return {
            "format": FORMAT,
            "cap_bytes": self.cap_bytes,
            "ttl_seconds": self.ttl_seconds,
            "seq": self.seq,
            "counters": dict(self.counters),
            "records": list(self.records.values()),
            "audit": list(self.audit),
        }

    def _encode_locked(self):
        """在锁内生成一致快照的字节，避免落盘期间台账被并发修改。"""
        doc = self._document_locked()
        payload = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return payload, doc["seq"]

    def _write_payload(self, payload, seq):
        try:
            store_bytes(self.path, payload)
            with self.cond:
                self.persist_error = None
                self.persisted_seq = seq
                self.last_file_bytes = self.path.stat().st_size
        except OSError as exc:
            with self.cond:
                self.persist_error = f"{type(exc).__name__}: {exc}"
                self.counters["persist_failed"] += 1
            self.events.add("handover_persist_failed", path=str(self.path), error=self.persist_error)

    def _flush_loop(self):
        while True:
            with self.cond:
                while not self._dirty:
                    if self._stopping:
                        return
                    self.cond.wait(timeout=0.5)
                self._dirty = False
                payload, seq = self._encode_locked()
            self._write_payload(payload, seq)
            with self.cond:
                if self._stopping:
                    return

    def flush_now(self, timeout=8.0):
        deadline = time.monotonic() + timeout
        with self.cond:
            self._dirty = True
            self.cond.notify_all()
            while self.persisted_seq < self.seq and time.monotonic() < deadline:
                self.cond.wait(timeout=0.1)
            return self.persisted_seq >= self.seq and self.persist_error is None

    def close(self):
        with self.cond:
            self._stopping = True
            self._dirty = True
            self.cond.notify_all()
        self.writer.join(timeout=10)
        if self.writer.is_alive():
            # 写线程卡住时最后兜底同步写一次一致快照。
            try:
                with self.cond:
                    payload, seq = self._encode_locked()
                self._write_payload(payload, seq)
            except OSError:
                pass


def cli(argv=None):
    parser = argparse.ArgumentParser(description="离线查看砧隙交接班台账实际占用与单号去向")
    parser.add_argument("--home", type=Path, required=True, help="服务数据目录（含 handover.json）")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("usage", help="打印容量与占用")
    trace = sub.add_parser("trace", help="按原编号查去向")
    trace.add_argument("job")
    audit = sub.add_parser("audit", help="打印最近处理原因")
    audit.add_argument("--limit", type=int, default=30)
    args = parser.parse_args(argv)
    path = args.home / "handover.json"
    if not path.exists():
        print(json.dumps({"available": False, "path": str(path),
                          "message": "台账尚未生成；服务完成任一全扫终态后即会写入。"}, ensure_ascii=False, indent=2))
        return 0
    data = json.loads(path.read_text(encoding="utf-8"))
    if args.command == "usage":
        records = data.get("records", [])
        encoded = json.dumps(records, ensure_ascii=False, separators=(",", ":")).encode()
        print(json.dumps({"available": True, "path": str(path), "file_bytes": path.stat().st_size,
                          "cap_bytes": data.get("cap_bytes"), "records_bytes": len(encoded),
                          "records": len(records), "ttl_seconds": data.get("ttl_seconds"),
                          "seq": data.get("seq"), "counters": data.get("counters", {})},
                         ensure_ascii=False, indent=2))
    elif args.command == "trace":
        record = next((r for r in data.get("records", []) if r.get("job") == args.job), None)
        decisions = [e for e in data.get("audit", []) if e.get("job") == args.job]
        print(json.dumps({"job": args.job, "in_ledger": record is not None, "record": record,
                          "decisions": decisions[-20:]}, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(data.get("audit", [])[-args.limit:], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
