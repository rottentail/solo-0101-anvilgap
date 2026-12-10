from .books import SealBook
from .disk import FaceReader
from .eventlog import EventLog
from .handover import DEFAULT_CAP_BYTES, DEFAULT_TTL_SECONDS, HandoverDesk
from .hot import HotDesk
from .kernel import sample
from .proof import ProofDesk
from .readgroups import ReadGroups
from .samplebook import Samples
from .sweep import SweepDesk


class VerifyService:
    def __init__(self, home, read_ms, handover_cap_bytes=DEFAULT_CAP_BYTES,
                 handover_ttl_seconds=DEFAULT_TTL_SECONDS):
        self.home = home
        self.catalog_index = SealBook(home)
        self.events = EventLog()
        self.hot = HotDesk(home, self.events)
        self.samples = Samples()
        self.groups = ReadGroups(self.catalog_index, FaceReader(read_ms), self.samples)
        self.proofs = ProofDesk(self.catalog_index, self.hot, self.groups, self.samples, self.events)
        self.handover = HandoverDesk(home, self.events, cap_bytes=handover_cap_bytes,
                                    ttl_seconds=handover_ttl_seconds)
        self.sweeps = SweepDesk(self.groups, self.hot, self.events, self.handover)
        self.handover.sweeps = self.sweeps
        self.events.add("service_started", edition=self.hot.current().number,
                        handover_cap_bytes=self.handover.cap_bytes,
                        handover_ttl_seconds=self.handover.ttl_seconds)

    def catalog(self):
        return {"run": self.events.run, "media": [seal.public() for seal in self.catalog_index.media.values()],
                "rails": sorted(self.groups.rails)}

    def pulse(self):
        return {"run": self.events.run, **self.samples.public(), "rails": self.groups.public()}

    def process(self):
        return sample(self.events.run)

    def close(self):
        self.sweeps.close()
        self.handover.close()
