from .rails import Rail
from .verdicts import inspect


class ReadGroups:
    def __init__(self, catalog_index, disk_access, samples):
        self.rails = {seal.rail: Rail() for seal in catalog_index.media.values()}
        self.disk_access = disk_access
        self.samples = samples

    def read(self, seal, blocks, edition, lane):
        with self.rails[seal.rail].access(lane, edition) as waited:
            with self.disk_access.open(seal.path) as descriptor:
                results = []
                for block in blocks:
                    offset, length = seal.geometry.span(block)
                    incoming = self.disk_access.pull(descriptor, offset, length)
                    results.append(inspect(seal, block, incoming))
        self.samples.charge(lane, results, waited)
        return results, waited

    def public(self):
        return {name: rail.public() for name, rail in self.rails.items()}
