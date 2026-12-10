from time import monotonic_ns

from .rails import Rail
from .verdicts import inspect


class ReadGroups:
    def __init__(self, catalog_index, disk_access, samples):
        self.rails = {seal.rail: Rail() for seal in catalog_index.media.values()}
        self.disk_access = disk_access
        self.samples = samples

    def read(self, seal, blocks, edition, lane):
        rail = self.rails[seal.rail]
        started, _ = rail.acquire(lane, edition)
        try:
            with self.disk_access.open(seal.path) as descriptor:
                results = []
                for block in blocks:
                    offset, length = seal.geometry.span(block)
                    incoming = self.disk_access.pull(descriptor, offset, length)
                    results.append(inspect(seal, block, incoming))
        finally:
            rail.release()
        waited = round((monotonic_ns() - started) / 1_000_000, 3)
        self.samples.charge(lane, results, waited)
        return results, waited

    def read_budgeted(self, seal, blocks, edition, deadline_ns):
        """Serve a foreground proof against an absolute deadline.

        Blocks are read one at a time in declared order. When the deadline has
        passed, the already adjudicated contiguous prefix is returned together
        with the first block that was never decided. If the channel cannot even
        be entered before the deadline, no block is charged or adjudicated.
        """
        rail = self.rails[seal.rail]
        started, remaining = rail.acquire_until("proof", edition, deadline_ns)
        if remaining is None:
            return {
                "acquired": False, "results": [], "waited": round((monotonic_ns() - started) / 1_000_000, 3),
                "timed_out": True, "pending_first": blocks[0], "pending_count": len(blocks),
            }
        results = []
        timed_out = False
        try:
            with self.disk_access.open(seal.path) as descriptor:
                for block in blocks:
                    if monotonic_ns() >= deadline_ns:
                        timed_out = True
                        break
                    offset, length = seal.geometry.span(block)
                    incoming = self.disk_access.pull(descriptor, offset, length)
                    results.append(inspect(seal, block, incoming))
                else:
                    timed_out = monotonic_ns() >= deadline_ns
        finally:
            rail.release()
        waited = round((monotonic_ns() - started) / 1_000_000, 3)
        pending_count = len(blocks) - len(results)
        self.samples.charge("proof", results, waited)
        return {
            "acquired": True, "results": results, "waited": waited, "timed_out": timed_out,
            "pending_first": blocks[len(results)] if pending_count else None,
            "pending_count": pending_count,
        }

    def public(self):
        return {name: rail.public() for name, rail in self.rails.items()}
