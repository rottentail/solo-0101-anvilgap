from collections import deque
from threading import Condition, Thread
from time import monotonic_ns

from .problems import Problem
from .sweepjobs import TERMINAL, SweepJob


class SweepDesk:
    def __init__(self, groups, hot, events, watch):
        self.groups, self.hot, self.events, self.watch = groups, hot, events, watch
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
                watch_items = self.watch.prepare(
                    "sweep", job.number, edition.number, job.seal.name, results)
                finished = self.events.add(
                    "slice_finished", medium=job.seal.name, job=job.number, edition=edition.number,
                    first=first, count=stop - first, wait_ms=waited,
                    discrepancies=sum(item["outcome"] != "matched" for item in results),
                    watch_items=watch_items,
                )
                self.watch.publish(finished, watch_items)
                if job.state == "cancelling" or self.stopping:
                    self.finish(job, "cancelled")
                    return
                if stop == total:
                    self.finish(job, "complete")
                    return
                if edition.limits.gap_ms:
                    self.changed.wait_for(lambda: job.state in TERMINAL or job.state == "cancelling" or self.stopping,
                                          timeout=edition.limits.gap_ms / 1000)
