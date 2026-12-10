from hashlib import sha256
from time import monotonic_ns
from uuid import uuid4

from .clock import elapsed_ms
from .problems import Problem, integer
from .verdicts import inspect


class RepairDesk:
    """In-place block recovery: trusted bytes are admitted only when they match the seal."""

    def __init__(self, catalog_index, hot, groups, disk_access, samples, events):
        self.catalog_index, self.hot, self.groups = catalog_index, hot, groups
        self.disk_access, self.samples, self.events = disk_access, samples, events

    def repair(self, name, block, data):
        start = monotonic_ns()
        seal = self.catalog_index.get(name)
        integer(block, 0, seal.geometry.blocks - 1, "块序号")
        offset, length = seal.geometry.span(block)
        if len(data) != length:
            self.events.add("repair_rejected", medium=name, block=block, reason="repair_length")
            raise Problem(422, "repair_length", "参考字节数与封存块长不符。",
                          expected_bytes=length, observed_bytes=len(data))
        if sha256(data).hexdigest() != seal.expected[block]:
            self.events.add("repair_rejected", medium=name, block=block, reason="repair_digest")
            raise Problem(422, "repair_digest", "参考字节与封存摘要不符，未落盘。")
        edition = self.hot.current().number
        receipt = uuid4().hex[:20]
        trace = {"receipt": receipt, "medium": name, "block": block, "edition": edition}
        self.events.add("repair_started", **trace)
        with self.groups.rails[seal.rail].access("repair", edition) as waited:
            with self.disk_access.alter(seal.path) as descriptor:
                incoming = self.disk_access.pull(descriptor, offset, length)
                before = inspect(seal, block, incoming)
                written = False
                failure = None
                if incoming != data:
                    if self.disk_access.push(descriptor, offset, data):
                        written = True
                    else:
                        failure = "repair_io"
                after = inspect(seal, block, self.disk_access.pull(descriptor, offset, length))
                if failure is None and after["outcome"] != "matched":
                    failure = "repair_unverified"
        duration = elapsed_ms(start)
        self.samples.charge("repair", (before, after), waited)
        self.samples.repaired(failure is None)
        self.events.add("repair_finished", **trace, duration_ms=duration, wait_ms=waited,
                        before=before["outcome"], after=after["outcome"], written=written)
        if failure is not None:
            raise Problem(503, failure, "修复未能在盘面上确认，请重试。")
        return {
            **trace, "seal": seal.identity, "run": self.events.run,
            "duration_ms": duration, "wait_ms": waited,
            "written": written, "before": before, "after": after,
        }
