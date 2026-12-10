from .books import SealBook
from .disk import FaceReader
from .eventlog import EventLog
from .hot import HotDesk
from .kernel import sample
from .proof import ProofDesk
from .readgroups import ReadGroups
from .repair import RepairDesk
from .samplebook import Samples
from .sweep import SweepDesk


class VerifyService:
    def __init__(self, home, read_ms):
        self.catalog_index = SealBook(home)
        self.events = EventLog()
        self.hot = HotDesk(home, self.events)
        self.samples = Samples()
        disk = FaceReader(read_ms)
        self.groups = ReadGroups(self.catalog_index, disk, self.samples)
        self.proofs = ProofDesk(self.catalog_index, self.hot, self.groups, self.samples, self.events)
        self.repairs = RepairDesk(self.catalog_index, self.hot, self.groups, disk, self.samples, self.events)
        self.sweeps = SweepDesk(self.groups, self.hot, self.events)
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
