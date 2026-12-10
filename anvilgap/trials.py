"""限时试行：在同一进程内发布候选读组取值，按新代次样本裁决并自动收尾。

裁决规则（值守台约定）：

* 试行生效时把候选 ``limits`` 以新方案代次安装到 :class:`HotDesk`，
  生效时刻之后、且回执/读组携带新代次编号的完成事件才计入试行样本；
  跨过生效时刻的旧请求与旧读组（携带旧代次）一律不计入。
* 窗内完成样本达到 ``min_samples``（默认 12）后，立即计算回执耗时 P95
  与铜纹盘（``scan_medium``）在新代次读组中推进的块数：
  P95 超过 ``p95_limit_ms``（默认 120 毫秒）或推进不足
  ``copper_min_blocks``（默认 24 块）即自动撤回到试行前取值，
  并在记录中留下逐条触发理由。
* 窗长耗尽仍未凑齐样本，结论为 ``insufficient``（样本不足），同样回到
  试行前取值，避免未验证配置继续在线。
* 试行仍在进行时，控制面另发方案（``policy_changed`` 且代次不是试行
  候选代次），旧试行立即以 ``superseded``（人工接管）结束并记录接管代次。

所有终态记录保留在有界历史中，并通过事件流留下 ``trial_started`` /
``trial_finished`` 因果事件。状态翻转在锁内完成，方案恢复等副作用在锁外
执行，避免与事件订阅链路形成锁序环。
"""

from collections import deque
from dataclasses import dataclass, field
from threading import Condition, Lock, Thread
from time import monotonic_ns
from uuid import uuid4

from .clock import distribution
from .limits import Limits
from .problems import Problem, integer

STATUSES = ("running", "passed", "withdrawn", "insufficient", "superseded")
TERMINAL = {"passed", "withdrawn", "insufficient", "superseded"}
HISTORY_SIZE = 24

DEFAULT_MIN_SAMPLES = 12
DEFAULT_P95_LIMIT_MS = 120
DEFAULT_COPPER_MIN_BLOCKS = 24
DEFAULT_WINDOW_MS = 1800


def _limit_number(value, low, high, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Problem(422, "invalid_number", f"{label}须为数字。")
    if not low <= value <= high:
        raise Problem(422, "invalid_number", f"{label}须在 {low} 至 {high} 之间。")
    return round(float(value), 3)


@dataclass
class Trial:
    id: str
    run: str
    base_edition: int
    trial_edition: int
    candidate: dict
    window_ms: int
    min_samples: int
    p95_limit_ms: float
    copper_min_blocks: int
    sample_medium: str
    scan_medium: str
    effective_ns: int
    deadline_ns: int
    status: str = "running"
    samples: list = field(default_factory=list)
    copper_blocks: int = 0
    copper_slices: list = field(default_factory=list)
    p50_ms: float | None = None
    p95_ms: float | None = None
    reasons: list = field(default_factory=list)
    reason: str | None = None
    decided_ns: int | None = None
    decision_latency_ms: float | None = None
    restored_edition: int | None = None
    restore_error: str | None = None
    takeover: dict | None = None

    def public(self):
        return {
            "id": self.id, "run": self.run, "status": self.status,
            "base_edition": self.base_edition, "trial_edition": self.trial_edition,
            "candidate_limits": self.candidate,
            "window_ms": self.window_ms,
            "thresholds": {
                "min_samples": self.min_samples,
                "p95_limit_ms": self.p95_limit_ms,
                "copper_min_blocks": self.copper_min_blocks,
            },
            "sample_medium": self.sample_medium, "scan_medium": self.scan_medium,
            "effective_ns": self.effective_ns, "deadline_ns": self.deadline_ns,
            "decided_ns": self.decided_ns,
            "decision_latency_ms": self.decision_latency_ms,
            "sample_count": len(self.samples),
            "p50_ms": self.p50_ms, "p95_ms": self.p95_ms,
            "copper_blocks": self.copper_blocks,
            "copper_slice_count": len(self.copper_slices),
            "reason": self.reason, "reasons": list(self.reasons),
            "restored_edition": self.restored_edition, "restore_error": self.restore_error,
            "takeover": self.takeover,
            "samples": list(self.samples),
            "copper_slices": list(self.copper_slices),
        }


class TrialDesk:
    def __init__(self, hot, events, catalog):
        self.hot = hot
        self.events = events
        self.catalog = catalog
        self.lock = Lock()
        self.cond = Condition(self.lock)
        self.current: Trial | None = None
        self.history = deque(maxlen=HISTORY_SIZE)
        self.stopping = False
        self.watcher = Thread(target=self._watch, name="anvilgap-trial-watch", daemon=True)
        self.watcher.start()
        events.subscribe(self.handle_event)

    def close(self):
        with self.cond:
            self.stopping = True
            self.cond.notify_all()
        self.watcher.join(timeout=2)

    # ------------------------------------------------------------------ API
    def list(self):
        with self.lock:
            return {
                "run": self.events.run,
                "active": self.current.public() if self.current is not None
                and self.current.status == "running" else None,
                "trials": [trial.public() for trial in reversed(self.history)],
            }

    def detail(self, trial_id):
        with self.lock:
            trial = next((item for item in self.history if item.id == trial_id), None)
        if trial is None:
            raise Problem(404, "trial_unavailable", "该限时试行记录未保留。")
        return trial.public()

    def start(self, data):
        if not isinstance(data, dict):
            raise Problem(422, "invalid_fields", "请求体须为 JSON 对象。")
        allowed = {"base", "limits", "window_ms", "min_samples", "p95_limit_ms",
                  "copper_min_blocks", "sample_medium", "scan_medium"}
        unknown = set(data) - allowed
        if unknown:
            raise Problem(422, "invalid_fields", f"试行请求含未知字段：{sorted(unknown)}。")
        if "base" not in data or "limits" not in data:
            raise Problem(422, "invalid_fields", "启动试行须给出 base 与 limits。")
        base = integer(data["base"], 0, 2**53 - 1, "基准代次")
        candidate = Limits.parse(data["limits"]).public()
        window_ms = integer(data.get("window_ms", DEFAULT_WINDOW_MS), 25, 10000, "试行窗长")
        min_samples = integer(data.get("min_samples", DEFAULT_MIN_SAMPLES), 1, 200, "完整样本数")
        p95_limit = _limit_number(data.get("p95_limit_ms", DEFAULT_P95_LIMIT_MS), 1, 100000,
                                   "P95 阈值")
        copper_min = integer(data.get("copper_min_blocks", DEFAULT_COPPER_MIN_BLOCKS),
                             0, 4096, "铜纹推进阈值")
        sample_medium = data.get("sample_medium", "chalk")
        scan_medium = data.get("scan_medium", "copper")
        if not isinstance(sample_medium, str) or not 1 <= len(sample_medium) <= 64:
            raise Problem(422, "invalid_string", "抽查介质标识须为 1 至 64 个字符。")
        if not isinstance(scan_medium, str) or not 1 <= len(scan_medium) <= 64:
            raise Problem(422, "invalid_string", "全扫介质标识须为 1 至 64 个字符。")
        self.catalog.get(sample_medium)
        self.catalog.get(scan_medium)

        with self.lock:
            if self.current is not None and self.current.status == "running":
                raise Problem(409, "trial_active", "已有一个限时试行在进行，请等待其结论。",
                              trial=self.current.id)
            active_number = self.hot.current().number
            if base != active_number:
                raise Problem(409, "stale_trial_base",
                              "方案基准已变化，请重新查看现行代次后再启动试行。",
                              active=active_number)

        # 候选取值以新代次在线安装；生效时刻取在提交返回之后。
        edition = self.hot.install(base, candidate)
        effective_ns = monotonic_ns()
        trial = Trial(
            id=f"trial-{uuid4().hex[:12]}", run=self.events.run,
            base_edition=base, trial_edition=edition["number"], candidate=candidate,
            window_ms=window_ms, min_samples=min_samples, p95_limit_ms=p95_limit,
            copper_min_blocks=copper_min, sample_medium=sample_medium,
            scan_medium=scan_medium, effective_ns=effective_ns,
            deadline_ns=effective_ns + window_ms * 1_000_000,
        )
        with self.cond:
            if self.current is not None and self.current.status == "running":
                raise Problem(409, "trial_active", "已有一个限时试行在进行。",
                              trial=self.current.id)
            self.current = trial
            self.history.append(trial)
            self.cond.notify_all()
        self.events.add("trial_started", trial_id=trial.id, run=trial.run,
                        base_edition=base, trial_edition=trial.trial_edition,
                        candidate=candidate, window_ms=window_ms,
                        min_samples=min_samples, p95_limit_ms=p95_limit,
                        copper_min_blocks=copper_min,
                        sample_medium=sample_medium, scan_medium=scan_medium,
                        effective_ns=effective_ns, deadline_ns=trial.deadline_ns)
        return trial.public()

    # ------------------------------------------------------------- event sink
    def handle_event(self, event):
        action = None
        with self.lock:
            trial = self.current if self.current is not None \
                and self.current.status == "running" else None
            if trial is None:
                return
            name = event.get("event")
            if name == "proof_finished" and self._is_new_sample(trial, event):
                trial.samples.append({
                    "receipt": event["receipt"], "at_ns": event["at_ns"],
                    "edition": event["edition"], "duration_ms": event["duration_ms"],
                    "wait_ms": event.get("wait_ms"),
                })
                action = self._evaluate_locked(trial)
            elif name == "slice_finished" and event.get("edition") == trial.trial_edition \
                    and event.get("medium") == trial.scan_medium:
                count = int(event.get("count", 0))
                trial.copper_blocks += count
                trial.copper_slices.append({
                    "job": event.get("job"), "first": event.get("first"),
                    "count": count, "at_ns": event["at_ns"],
                })
                action = self._evaluate_locked(trial)
            elif name == "policy_changed" and event.get("number") != trial.trial_edition:
                action = self._takeover_locked(trial, event)
        if action is not None:
            self._complete(action)

    @staticmethod
    def _is_new_sample(trial, event):
        return (event.get("edition") == trial.trial_edition
                and event.get("medium") == trial.sample_medium
                and event["at_ns"] >= trial.effective_ns)

    # ------------------------------------------------------------ decisions
    @staticmethod
    def _metrics(trial):
        stats = distribution([item["duration_ms"] for item in trial.samples])
        trial.p50_ms = stats["p50_ms"]
        trial.p95_ms = stats["p95_ms"]

    def _stamp_decision_locked(self, trial):
        trial.decided_ns = monotonic_ns()
        trial.decision_latency_ms = round(
            (trial.decided_ns - trial.effective_ns) / 1_000_000, 3)
        self._metrics(trial)

    def _evaluate_locked(self, trial):
        """Return a completion action once the sample threshold is reached."""
        if len(trial.samples) < trial.min_samples:
            return None
        self._metrics(trial)
        reasons = []
        if trial.p95_ms is not None and trial.p95_ms > trial.p95_limit_ms:
            reasons.append(f"客户端口径回执 P95 {trial.p95_ms} 毫秒超过阈值 "
                           f"{trial.p95_limit_ms:g} 毫秒"
                           f"（{len(trial.samples)} 个新代次完整样本）")
        if trial.copper_blocks < trial.copper_min_blocks:
            reasons.append(f"铜纹盘新代次读组推进 {trial.copper_blocks} 块，"
                           f"不足 {trial.copper_min_blocks} 块")
        self._stamp_decision_locked(trial)
        if reasons:
            trial.status = "withdrawn"
            trial.reasons = reasons
            trial.reason = "；".join(reasons)
            return ("restore", trial, reasons)
        trial.status = "passed"
        trial.reason = (f"已凑齐 {len(trial.samples)} 个完整样本：P95 {trial.p95_ms} 毫秒"
                        f" ≤ {trial.p95_limit_ms:g} 毫秒，铜纹推进 {trial.copper_blocks}"
                        f" 块 ≥ {trial.copper_min_blocks} 块；候选取值保留为现行方案。")
        return ("event", trial, "passed")

    def _takeover_locked(self, trial, policy_event):
        trial.status = "superseded"
        self._stamp_decision_locked(trial)
        trial.takeover = {
            "kind": "manual_policy_install",
            "source_event": "policy_changed",
            "edition": policy_event.get("number"),
            "limits": policy_event.get("limits"),
            "at_ns": policy_event.get("at_ns"),
            "note": "同事在试行结束前另发方案，旧试行终止；新方案成为现行代次。",
        }
        trial.reason = (f"试行进行中收到另发方案 #{policy_event.get('number')}"
                        f"（{policy_event.get('limits')}），按人工接管结束旧试行。")
        return ("event", trial, "superseded")

    def _complete(self, action):
        kind, trial, payload = action
        if kind == "restore":
            self._do_restore(trial)
            self._emit_finished(trial, outcome="withdrawn", reasons=payload)
        elif kind == "insufficient":
            self._do_restore(trial)
            self._emit_finished(trial, outcome="insufficient")
        else:
            self._emit_finished(trial, outcome=payload)
        with self.cond:
            self.cond.notify_all()

    def _do_restore(self, trial):
        # 先翻状态再恢复：恢复自身产生的 policy_changed 不得被记为人工接管。
        try:
            restored = self.hot.restore(base=trial.trial_edition, origin=trial.base_edition)
            trial.restored_edition = restored["number"]
        except Problem as exc:
            trial.restore_error = f"{exc.status}:{exc.payload.get('error')}"

    def _emit_finished(self, trial, *, outcome, reasons=None):
        details = {
            "trial_id": trial.id, "outcome": outcome,
            "trial_edition": trial.trial_edition,
            "samples": len(trial.samples), "p95_ms": trial.p95_ms,
            "copper_blocks": trial.copper_blocks,
            "decision_latency_ms": trial.decision_latency_ms, "reason": trial.reason,
        }
        if trial.restored_edition is not None:
            details["restored_edition"] = trial.restored_edition
        if trial.restore_error:
            details["restore_error"] = trial.restore_error
        if reasons:
            details["reasons"] = reasons
        if outcome == "superseded" and trial.takeover:
            details["takeover_edition"] = trial.takeover["edition"]
            details["takeover"] = trial.takeover
        self.events.add("trial_finished", **details)

    # ------------------------------------------------------------- watchdog
    def _watch(self):
        while True:
            with self.cond:
                if self.stopping:
                    return
                trial = self.current
                if trial is None or trial.status != "running":
                    self.cond.wait(timeout=0.2)
                    continue
                remaining = (trial.deadline_ns - monotonic_ns()) / 1_000_000_000
                if remaining > 0:
                    # 长窗分段等待以便及时响应收尾通知；末段按剩余时间精确等待。
                    self.cond.wait(timeout=min(max(remaining, 0.001), 1.0))
                    continue
            self._expire(trial.id)

    def _expire(self, trial_id):
        with self.lock:
            trial = next((item for item in self.history if item.id == trial_id), None)
            if trial is None or trial.status != "running":
                return
            if monotonic_ns() < trial.deadline_ns:
                return
            if len(trial.samples) >= trial.min_samples:
                action = self._evaluate_locked(trial)
            else:
                trial.status = "insufficient"
                self._stamp_decision_locked(trial)
                trial.reasons = [
                    f"窗长 {trial.window_ms} 毫秒内仅完成 {len(trial.samples)} 个新代次样本，"
                    f"不足 {trial.min_samples} 个；铜纹推进 {trial.copper_blocks} 块。"]
                trial.reason = trial.reasons[0]
                action = ("insufficient", trial, None)
        if action is not None:
            self._complete(action)
