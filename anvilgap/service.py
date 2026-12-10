from .books import SealBook
from .disk import FaceReader
from .eventlog import EventLog
from .hot import HotDesk
from .kernel import sample
from .proof import ProofDesk
from .readgroups import ReadGroups
from .samplebook import Samples
from .sweep import SweepDesk
from .watch import WatchDesk


class VerifyService:
    def __init__(self, home, read_ms):
        self.catalog_index = SealBook(home)
        self.events = EventLog()
        self.watch = WatchDesk(self.events)
        self.hot = HotDesk(home, self.events)
        self.samples = Samples()
        self.groups = ReadGroups(self.catalog_index, FaceReader(read_ms), self.samples)
        self.proofs = ProofDesk(self.catalog_index, self.hot, self.groups, self.samples,
                                self.events, self.watch)
        self.sweeps = SweepDesk(self.groups, self.hot, self.events, self.watch)
        self.events.add("service_started", edition=self.hot.current().number)

    def catalog(self):
        return {"run": self.events.run, "media": [seal.public() for seal in self.catalog_index.media.values()],
                "rails": sorted(self.groups.rails)}

    def pulse(self):
        return {"run": self.events.run, **self.samples.public(), "rails": self.groups.public()}

    def process(self):
        return sample(self.events.run)

    def close(self):
        self.sweeps.close()
