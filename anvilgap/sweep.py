from collections import deque
from threading import Condition, Thread
from time import monotonic_ns

from .problems import Problem
from .sweepjobs import TERMINAL, SweepJob


class SweepDesk:
    def __init__(self, groups, hot, events, handover=None):
        self.groups, self.hot, self.events = groups, hot, events
        self.handover = handover
        self.changed = Condition()
        self.pending = deque()
        self.jobs = {}
        self.terminal = deque()
        self.stopping = False
        self.worker = Thread(target=self.consume, name="anvilgap-sweep", daemon=True)
        self.worker.start()

    def close(self):
        with self.changed:
            self.stopping = True
            self.changed.notify_all()
        self.worker.join()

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

    def roster_view(self, number):
        """供交接溯源对照内存在册状态；不存在返回 None。"""
        with self.changed:
            job = self.jobs.get(number)
            if job is None:
                return None
            return {
                "job": job.number, "medium": job.seal.name, "state": job.state,
                "checked": job.coverage.next_block, "total": job.seal.geometry.blocks,
                "in_terminal_window": job.number in self.terminal,
            }

    def is_active(self, number):
        with self.changed:
            job = self.jobs.get(number)
            return job is not None and job.state not in TERMINAL

    def list(self):
        with self.changed:
            return {"jobs": [job.public() for job in reversed(self.jobs.values())]}

    def cancel(self, number):
        with self.changed:
            job = self.lookup(number)
            if job.state == "queued":
                self.pending.remove(job)
                self.finish(job, "cancelled")
            elif job.state == "running":
                job.state = "cancelling"
                self.events.add("sweep_cancelling", medium=job.seal.name, job=job.number)
            self.changed.notify_all()
            return job.public()

    def finish(self, job, outcome):
        job.state = outcome
        job.finished_ns = monotonic_ns()
        self.terminal.append(job.number)
        if len(self.terminal) > 24:
            del self.jobs[self.terminal.popleft()]
        self.events.add("sweep_finished", medium=job.seal.name, job=job.number, state=outcome,
                        checked=job.coverage.next_block, findings=len(job.coverage.findings))
        if self.handover is not None:
            # 终态快照进入有界交接台账；即使本单随即被 24 单窗口淘汰也仍可按原编号复核。
            self.handover.archive(job)

    def consume(self):
        while True:
            with self.changed:
                self.changed.wait_for(lambda: self.pending or self.stopping)
                if self.stopping:
                    return
                job = self.pending.popleft()
                job.state = "running"
                self.events.add("sweep_started", medium=job.seal.name, job=job.number)
            try:
                self.run_job(job)
            except Exception:
                with self.changed:
                    self.finish(job, "failed")

    def run_job(self, job):
        total = job.seal.geometry.blocks
        while True:
            with self.changed:
                if job.state == "cancelling" or self.stopping:
                    self.finish(job, "cancelled")
                    return
                first = job.coverage.next_block
            edition = self.hot.current()
            stop = min(total, first + edition.limits.slice_blocks)
            with self.changed:
                if job.state == "cancelling" or self.stopping:
                    self.finish(job, "cancelled")
                    return
            self.events.add("slice_started", medium=job.seal.name, job=job.number, edition=edition.number,
                            first=first, count=stop - first)
            results, waited = self.groups.read(job.seal, range(first, stop), edition.number, "sweep")
            with self.changed:
                job.coverage.append(results, edition.number)
                job.last_group = results
                self.events.add("slice_finished", medium=job.seal.name, job=job.number, edition=edition.number,
                                first=first, count=stop - first, wait_ms=waited,
                                discrepancies=sum(item["outcome"] != "matched" for item in results))
                if job.state == "cancelling" or self.stopping:
                    self.finish(job, "cancelled")
                    return
                if stop == total:
                    self.finish(job, "complete")
                    return
                if edition.limits.gap_ms:
                    self.changed.wait_for(lambda: job.state in TERMINAL or job.state == "cancelling" or self.stopping,
                                          timeout=edition.limits.gap_ms / 1000)
