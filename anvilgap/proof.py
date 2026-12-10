from time import monotonic_ns
from uuid import uuid4

from .clock import elapsed_ms
from .problems import integer


class ProofDesk:
    def __init__(self, catalog_index, hot, groups, samples, events):
        self.catalog_index, self.hot, self.groups = catalog_index, hot, groups
        self.samples, self.events = samples, events

    def read(self, name, first, count, budget_ms=None):
        start = monotonic_ns()
        seal = self.catalog_index.get(name)
        blocks = seal.geometry.requested(first, count)
        number = self.hot.current().number
        request = uuid4().hex[:20]
        if budget_ms is not None:
            integer(budget_ms, 1, 10000, "到期预算")
        trace = {"receipt": request, "medium": name, "first": first, "count": count, "edition": number}
        self.events.add("proof_started", **trace, budget_ms=budget_ms)
        if budget_ms is None:
            receipt = self._full(seal, blocks, number, trace, start)
        else:
            receipt = self._budgeted(seal, blocks, number, trace, start, budget_ms)
        self.samples.finish(receipt["duration_ms"], receipt["discrepancies"])
        self.events.add("proof_finished", **trace, duration_ms=receipt["duration_ms"],
                        wait_ms=receipt["wait_ms"], discrepancies=receipt["discrepancies"],
                        timed_out=receipt["timed_out"], decided=len(receipt["blocks"]),
                        budget_ms=budget_ms)
        return receipt

    def _envelope(self, seal, trace, start, waited, results, timed_out, pending_first, pending_count, budget_ms):
        duration = elapsed_ms(start)
        receipt = {
            **trace, "seal": seal.identity, "run": self.events.run,
            "duration_ms": duration, "wait_ms": waited, "blocks": results,
            "budget_ms": budget_ms, "timed_out": timed_out,
            "pending": {"first": pending_first, "count": pending_count},
            "discrepancies": sum(item["outcome"] != "matched" for item in results),
        }
        return receipt

    def _full(self, seal, blocks, number, trace, start):
        results, waited = self.groups.read(seal, blocks, number, "proof")
        return self._envelope(seal, trace, start, waited, results, False, None, 0, None)

    def _budgeted(self, seal, blocks, number, trace, start, budget_ms):
        deadline_ns = start + budget_ms * 1_000_000
        outcome = self.groups.read_budgeted(seal, blocks, number, deadline_ns)
        timed_out = outcome["timed_out"]
        return self._envelope(
            seal, trace, start, outcome["waited"], outcome["results"], timed_out,
            outcome["pending_first"], outcome["pending_count"], budget_ms,
        )
