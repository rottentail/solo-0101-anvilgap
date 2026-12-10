from collections import Counter, deque
from threading import Lock

from .clock import distribution


class Samples:
    def __init__(self):
        self.lock = Lock()
        self.proofs = deque(maxlen=160)
        self.waits = {"proof": deque(maxlen=160), "sweep": deque(maxlen=160), "repair": deque(maxlen=160)}
        self.counts = Counter()

    def charge(self, lane, results, waited):
        with self.lock:
            self.counts[lane + "_groups"] += 1
            self.counts[lane + "_blocks"] += len(results)
            self.counts[lane + "_bytes"] += sum(item["observed_bytes"] for item in results)
            self.waits[lane].append(waited)

    def finish(self, duration, discrepancies):
        with self.lock:
            self.proofs.append(duration)
            self.counts["proofs"] += 1
            self.counts["proof_discrepancies"] += discrepancies

    def repaired(self, ok):
        with self.lock:
            self.counts["repairs" if ok else "repair_failures"] += 1

    def public(self):
        with self.lock:
            return {
                "totals": dict(self.counts), "proof_latency": distribution(self.proofs),
                "gate_wait": {kind: distribution(values) for kind, values in self.waits.items()},
            }
