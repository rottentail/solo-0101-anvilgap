from collections import deque
from threading import Condition, Thread
from time import monotonic_ns

from .problems import Problem
from .sweepjobs import TERMINAL, SweepJob


class SweepDesk:
    """Queue sweep jobs and advance them in atomic slice-sized turns.

    调度模型
    --------
    * ``pending`` 是尚未被调度线程接纳的作业，保留全局到达顺序与 8 项上限。
    * 一个通道轮次（rotation）从队首作业开始；与轮次中作业同通道的后到作业会在
      下一个读组边界被接纳进同一轮次，于是同通道的长短扫按读组粒度交替推进，
      短扫不必等长扫整个跑完就能拿到盘面前缀（例如白垩盘第 11 块）的证据。
    * 不同通道的作业仍沿用基线的全局准入边界：当前轮次清空后才接纳新的通道，
      因此“提交后立即取消排队作业”的契约保持确定。
    * 轮次内采用轮转（round-robin）；每个新接纳作业的第一转插队到队首，让刚
      进队的短作业尽快完成早期前缀。之后按到达顺序公平轮转，长扫不会被饿死。
    * 每一转只执行一个策略读组；读组在通道门控上仍是 FIFO 原子持有。每转采纳
      当时的方案代次，覆盖只追加到该作业自己的 ``Coverage``，取消只影响本作业。
    """

    def __init__(self, groups, hot, events):
        self.groups, self.hot, self.events = groups, hot, events
        self.changed = Condition()
        self.pending = deque()
        self.active = {}          # job number -> SweepJob in the current rotation
        self.turn_order = deque()  # job numbers awaiting their next turn
        self.jobs = {}
        self.terminal = deque()
        self.stopping = False
        self.worker = Thread(target=self.schedule, name="anvilgap-sweep", daemon=True)
        self.worker.start()

    def close(self):
        with self.changed:
            self.stopping = True
            self.changed.notify_all()
        self.worker.join(timeout=3)

    def submit(self, seal):
        with self.changed:
            if len(self.pending) >= 8:
                raise Problem(429, "sweep_queue_full", "全扫队列已满。")
            job = SweepJob(seal)
            self.jobs[job.number] = job
            self.pending.append(job)
            self.events.add("sweep_queued", medium=seal.name, job=job.number)
            self.changed.notify()
            return job.public()

    def lookup(self, number):
        job = self.jobs.get(number)
        if job is None:
            raise Problem(404, "unknown_sweep", "该全扫作业未保留。")
        return job

    def detail(self, number):
        with self.changed:
            return self.lookup(number).public()

    def list(self):
        with self.changed:
            return {"jobs": [job.public() for job in reversed(self.jobs.values())]}

    def cancel(self, number):
        with self.changed:
            job = self.lookup(number)
            if job.state == "queued":
                self._discard_pending(job)
                self.finish(job, "cancelled")
            elif job.state == "running":
                job.state = "cancelling"
                self.events.add("sweep_cancelling", medium=job.seal.name, job=job.number)
            # ``cancelling`` / terminal jobs are idempotent here.
            self.changed.notify_all()
            return job.public()

    def _discard_pending(self, job):
        try:
            self.pending.remove(job)
        except ValueError:
            pass

    def finish(self, job, outcome):
        job.state = outcome
        job.finished_ns = monotonic_ns()
        self.active.pop(job.number, None)
        try:
            self.turn_order.remove(job.number)
        except ValueError:
            pass
        self.terminal.append(job.number)
        if len(self.terminal) > 24:
            evicted = self.terminal.popleft()
            self.jobs.pop(evicted, None)
        self.events.add("sweep_finished", medium=job.seal.name, job=job.number, state=outcome,
                        checked=job.coverage.next_block, findings=len(job.coverage.findings))

    # -- scheduler ---------------------------------------------------------

    def schedule(self):
        while True:
            job = None
            try:
                with self.changed:
                    if self.stopping:
                        return
                    self.admit_locked()
                    job = self.pick_locked(monotonic_ns())
                    if job is None:
                        self.wait_for_turn_locked()
                        continue
                self.run_turn(job)
            except Exception:  # noqa: BLE001 - the scheduler thread must stay alive
                with self.changed:
                    if job is not None and job.state not in TERMINAL:
                        self.finish(job, "failed")
                self.changed.notify_all()

    def admit_locked(self):
        """Move eligible queued jobs into the active rotation.

        When no rotation is active the global FIFO head starts a fresh one.
        While a rotation is active, queued jobs on one of its channels join
        it immediately (same-channel interleaving); jobs on other channels
        keep their global queue position until the rotation drains.
        """
        if not self.active:
            if self.pending:
                self.start_job_locked(self.pending.popleft())
            return
        active_rails = {active.seal.rail for active in self.active.values()}
        for job in list(self.pending):
            if job.seal.rail in active_rails:
                self._discard_pending(job)
                self.start_job_locked(job)

    def start_job_locked(self, job):
        job.state = "running"
        job.ready_ns = 0
        self.active[job.number] = job
        # Newly admitted jobs take the first turn so a short queued disk can
        # publish its early-prefix evidence before the rotation resumes.
        self.turn_order.appendleft(job.number)
        self.events.add("sweep_started", medium=job.seal.name, job=job.number)

    def pick_locked(self, now_ns):
        """Return the next job that may take a slice, or None."""
        # Cancellation requests are finalised before issuing another read.
        for number in self.turn_order:
            job = self.active.get(number)
            if job is not None and job.state == "cancelling":
                return job
        for _ in range(len(self.turn_order)):
            number = self.turn_order[0]
            job = self.active.get(number)
            if job is None:
                self.turn_order.popleft()
                continue
            if job.state == "cancelling":
                return job
            if job.state == "running" and job.ready_ns <= now_ns:
                return job
            # Not ready (policy gap cooling down): rotate it to the tail and
            # look for a runnable peer, preserving round-robin fairness.
            self.turn_order.rotate(-1)
        return None

    def wait_for_turn_locked(self):
        now_ns = monotonic_ns()
        cooling = [job.ready_ns for job in self.active.values() if job.state == "running"]
        earliest = min(cooling, default=now_ns + 0.02 * 1_000_000)
        timeout = max(0.001, min(0.1, (earliest - now_ns) / 1_000_000))
        self.changed.wait(timeout=timeout)

    def run_turn(self, job):
        with self.changed:
            if job.state == "cancelling" or self.stopping:
                self.finish(job, "cancelled")
                return
            first = job.coverage.next_block
        # The edition is snapshotted when the slice is dispatched toward the
        # gate; groups already queued keep the values they adopted.
        edition = self.hot.current()
        total = job.seal.geometry.blocks
        stop = min(total, first + edition.limits.slice_blocks)
        with self.changed:
            if job.state == "cancelling" or self.stopping:
                self.finish(job, "cancelled")
                return
        self.events.add("slice_started", medium=job.seal.name, job=job.number, edition=edition.number,
                        first=first, count=stop - first)
        results, waited = self.groups.read(job.seal, range(first, stop), edition.number, "sweep")
        with self.changed:
            # Only the completed group is published; the prefix is contiguous
            # and owned solely by this job.
            job.coverage.append(results, edition.number)
            self.events.add("slice_finished", medium=job.seal.name, job=job.number, edition=edition.number,
                            first=first, count=stop - first, wait_ms=waited,
                            discrepancies=sum(item["outcome"] != "matched" for item in results))
            if job.state == "cancelling" or self.stopping:
                # The started group's results are retained before closing.
                self.finish(job, "cancelled")
                return
            if stop == total:
                self.finish(job, "complete")
                return
            job.ready_ns = monotonic_ns() + edition.limits.gap_ms * 1_000_000
            try:
                self.turn_order.remove(job.number)
            except ValueError:
                pass
            self.turn_order.append(job.number)
