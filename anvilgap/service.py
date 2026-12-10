from .books import SealBook
from .disk import FaceReader
from .eventlog import EventLog
from .hot import HotDesk
from .kernel import sample
from .proof import ProofDesk
from .readgroups import ReadGroups
from .samplebook import Samples
from .sweep import SweepDesk


class VerifyService:
    def __init__(self, home, read_ms, coalesce=True):
        self.home = home
        self.catalog_index = SealBook(home)
        self.events = EventLog()
        self.hot = HotDesk(home, self.events)
        self.samples = Samples()
        self.disk = FaceReader(read_ms)
        self.groups = ReadGroups(self.catalog_index, self.disk, self.samples,
                                 coalesce_enabled=coalesce)
        self.proofs = ProofDesk(self.catalog_index, self.hot, self.groups,
                                self.samples, self.events)
        self.sweeps = SweepDesk(self.groups, self.hot, self.events)
        self.events.add("service_started", edition=self.hot.current().number,
                        coalesce=coalesce)

    def catalog(self):
        return {"run": self.events.run, "media": [seal.public() for seal in self.catalog_index.media.values()],
                "rails": sorted(self.groups.rails)}

    def pulse(self):
        return {
            "run": self.events.run, **self.samples.public(),
            "rails": self.groups.public(),
            "media": self.groups.media_stats(),
            "coalesce": self.groups.coalesce.public(),
        }

    def coalesce_public(self):
        return {"run": self.events.run, **self.groups.coalesce.public()}

    def process(self):
        return sample(self.events.run)

    def close(self):
        self.sweeps.close()
