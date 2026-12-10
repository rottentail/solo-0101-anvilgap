from dataclasses import dataclass, field
from time import monotonic_ns
from uuid import uuid4

from .coverage import Coverage


TERMINAL = {"cancelled", "complete", "failed"}


@dataclass
class SweepJob:
    seal: object
    number: str = field(default_factory=lambda: uuid4().hex[:16])
    coverage: Coverage = field(default_factory=Coverage)
    state: str = "queued"
    admitted_ns: int = field(default_factory=monotonic_ns)
    finished_ns: int | None = None
    # 最近一个已完整接手读组的逐块裁决，供取消边界证据与交接复核使用。
    last_group: list = field(default_factory=list)

    def public(self):
        return {
            "job": self.number, "medium": self.seal.name, "seal": self.seal.identity,
            "state": self.state, "total": self.seal.geometry.blocks,
            "admitted_ns": self.admitted_ns, "finished_ns": self.finished_ns,
            **self.coverage.public(),
        }
