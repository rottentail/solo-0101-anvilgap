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

    def _enqueue(self, lane, edition):
        seat = (object(), lane, edition)
        self.waiting.append(seat)
        return seat

    def _take(self, seat):
        self.waiting.popleft()
        self.current = seat

    def acquire(self, lane, edition):
        """Block until the channel is free and this seat reaches the queue head."""
        started = monotonic_ns()
        with self.changed:
            seat = self._enqueue(lane, edition)
            self.changed.wait_for(lambda: self.current is None and self.waiting[0] is seat)
            self._take(seat)
        return started, None

    def acquire_until(self, lane, edition, deadline_ns):
        """Like acquire, but give up once the deadline passes while still waiting.

        Returns (start_ns, remaining_seconds). A remaining value of None means the
        channel was never handed over; a seat that got the channel always returns a
        non-negative remaining budget. Queue order is preserved on timeout.
        """
        started = monotonic_ns()
        with self.changed:
            seat = self._enqueue(lane, edition)
            while not (self.current is None and self.waiting[0] is seat):
                remaining = (deadline_ns - monotonic_ns()) / 1_000_000_000
                if remaining <= 0 or not self.changed.wait(timeout=remaining):
                    if not (self.current is None and self.waiting[0] is seat):
                        self.waiting.remove(seat)
                        self.changed.notify_all()
                        return started, None
            self._take(seat)
            return started, max(0.0, (deadline_ns - monotonic_ns()) / 1_000_000_000)

    def release(self):
        with self.changed:
            self.current = None
            self.changed.notify_all()

    @contextmanager
    def access(self, lane, edition):
        started, _ = self.acquire(lane, edition)
        try:
            yield elapsed_ms(started)
        finally:
            self.release()

    def public(self):
        with self.changed:
            return {
                "active": self.current[1] if self.current else None,
                "active_edition": self.current[2] if self.current else None,
                "waiting_proof": sum(seat[1] == "proof" for seat in self.waiting),
                "waiting_sweep": sum(seat[1] == "sweep" for seat in self.waiting),
            }
