from collections import deque
from contextlib import contextmanager
from threading import Condition
from time import monotonic_ns

from .clock import elapsed_ms


class Rail:
    def __init__(self):
        self.changed = Condition()
        self.current = None
        self.waiting = deque()

    @contextmanager
    def access(self, lane, edition):
        started = monotonic_ns()
        seat = (object(), lane, edition)
        with self.changed:
            self.waiting.append(seat)
            self.changed.wait_for(lambda: self.current is None and self.waiting[0] is seat)
            self.current = self.waiting.popleft()
        try:
            yield elapsed_ms(started)
        finally:
            with self.changed:
                self.current = None
                self.changed.notify_all()

    def public(self):
        with self.changed:
            return {
                "active": self.current[1] if self.current else None,
                "active_edition": self.current[2] if self.current else None,
                "waiting_proof": sum(seat[1] == "proof" for seat in self.waiting),
                "waiting_sweep": sum(seat[1] == "sweep" for seat in self.waiting),
                "waiting_repair": sum(seat[1] == "repair" for seat in self.waiting),
            }
