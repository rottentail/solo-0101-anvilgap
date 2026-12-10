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
    # Scheduler-only: earliest monotonic instant the job may take its next
    # slice after a policy gap.  Zero means immediately runnable.
    ready_ns: int = 0

    def public(self):
        return {
            "job": self.number, "medium": self.seal.name, "seal": self.seal.identity,
            "state": self.state, "total": self.seal.geometry.blocks,
            "admitted_ns": self.admitted_ns, "finished_ns": self.finished_ns,
            **self.coverage.public(),
        }
