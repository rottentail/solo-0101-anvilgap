from time import monotonic_ns
from uuid import uuid4

from .clock import elapsed_ms


class ProofDesk:
    def __init__(self, catalog_index, hot, groups, samples, events):
        self.catalog_index, self.hot, self.groups = catalog_index, hot, groups
        self.samples, self.events = samples, events

    def read(self, name, first, count):
        start = monotonic_ns()
        seal = self.catalog_index.get(name)
        blocks = seal.geometry.requested(first, count)
        number = self.hot.current().number
        request = uuid4().hex[:20]
        trace = {"receipt": request, "medium": name, "first": first, "count": count,
                 "edition": number}
        self.events.add("proof_started", **trace)
        results, waited, scheme = self.groups.proof_read(seal, blocks, number, request)
        duration = elapsed_ms(start)
        discrepancies = sum(item["outcome"] != "matched" for item in results)
        self.samples.finish(duration, discrepancies)
        self.events.add(
            "proof_finished", **trace, duration_ms=duration, wait_ms=waited,
            discrepancies=discrepancies, read_scheme=scheme["scheme"],
            read_group=scheme["group"], group_requests=scheme["group_requests"],
            group_block_reads=scheme["block_reads"],
        )
        return {
            **trace, "seal": seal.identity, "run": self.events.run,
            "duration_ms": duration, "wait_ms": waited,
            "scheme": scheme["scheme"], "read_scheme": scheme["scheme"],
            "read_group": scheme["group"],
            "group_requests": scheme["group_requests"],
            "group_block_reads": scheme["block_reads"],
            "blocks": results,
        }
