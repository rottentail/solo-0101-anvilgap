from collections import deque
from threading import Lock
from time import monotonic_ns
from uuid import uuid4

from .problems import Problem, integer


class EventLog:
    def __init__(self, limit=256):
        self.run = uuid4().hex
        self.sequence = 0
        self.events = deque(maxlen=limit)
        self.lock = Lock()

    def add(self, event, **details):
        with self.lock:
            self.sequence += 1
            self.events.append({
                "sequence": self.sequence, "at_ns": monotonic_ns(),
                "event": event, **details,
            })

    def position(self):
        with self.lock:
            oldest = self.events[0]["sequence"] if self.events else self.sequence + 1
            return self.sequence, oldest

    def retained_since(self, after):
        with self.lock:
            oldest = self.events[0]["sequence"] if self.events else self.sequence + 1
            kept = [dict(item) for item in self.events if item["sequence"] > after]
            return oldest, self.sequence, kept

    def page(self, run, after, limit):
        if run and run != self.run:
            raise Problem(409, "event_run_changed", "服务实例已更换，请重新同步事件。", run=self.run)
        integer(limit, 1, 100, "事件页大小")
        with self.lock:
            first = self.events[0]["sequence"] if self.events else self.sequence + 1
            if after is not None:
                integer(after, 0, self.sequence, "事件游标")
                if after < first - 1:
                    raise Problem(409, "event_gap", "该游标前的事件已超出保留范围。", oldest=first, run=self.run)
            cursor = self.sequence - limit if after is None else after
            events = [item for item in self.events if item["sequence"] > cursor][:limit]
            return {
                "run": self.run, "oldest": first, "head": self.sequence,
                "next": events[-1]["sequence"] if events else self.sequence,
                "events": events,
            }
