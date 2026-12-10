"""即时核验的同块并发合并（单飞读组共享）。

同一秒内到达、且指向同一介质同一连续块区间的多个即时核验请求，合并进
同一个在途读组：

- 第一个请求（Leader）在通道门控中排队并真正读取介质，每个块只拉一次；
- 其余请求（Member）挂到同一个 :class:`Flight` 上等待同一份逐块裁决，
  但各自保留独立回执、独立计时与事件配对；
- 读组完成后飞行立即从登记表注销，此后才到达的请求开启新飞行、重新读盘，
  因此错开在上一轮完成之后的请求不会拿到旧轮次的结果；
- 任一成员提前放弃（客户端断连/超时）只影响它自己的等待，飞行结果仍会
  交付给其余成员，Leader 路径也保证飞行一定收束。

全扫作业不经过本合并器，仍由 :class:`anvilgap.readgroups.ReadGroups`
逐片独占通道，覆盖证据与即时回执互不替代。
"""

from collections import deque
from threading import Condition, Lock
from time import monotonic_ns
from uuid import uuid4

from .clock import elapsed_ms


class Flight:
    """一轮正在进行（或刚完成）的共享读组。"""

    def __init__(self, key, seal, blocks, leader_receipt, edition):
        self.key = key
        self.flight_id = "grp-" + uuid4().hex[:12]
        self.seal_name = seal.name
        self.blocks = tuple(blocks)
        self.edition = edition
        self.leader_receipt = leader_receipt
        self.created_ns = monotonic_ns()
        self.changed = Condition()
        self.done = False
        self.results = None
        self.rail_wait_ms = None
        self.meta = None
        self.error = None
        self.members = []
        self.size = 1
        self.completed_ns = None

    def attach(self, receipt):
        with self.changed:
            self.members.append(receipt)
            self.size += 1
            return self.size

    def finish(self, results, rail_wait_ms, meta):
        with self.changed:
            self.results = results
            self.rail_wait_ms = rail_wait_ms
            self.meta = meta
            self.completed_ns = monotonic_ns()
            self.done = True
            self.changed.notify_all()

    def fail(self, exc):
        with self.changed:
            self.error = exc
            self.completed_ns = monotonic_ns()
            self.done = True
            self.changed.notify_all()

    def await_done(self):
        with self.changed:
            while not self.done:
                self.changed.wait()


class Coalescer:
    def __init__(self, groups, enabled=True, recent_limit=24):
        self.groups = groups
        self.enabled = enabled
        self._registry_lock = Lock()
        self._flights = {}
        self._recent = deque(maxlen=recent_limit)
        self.completed = 0
        self.attached = 0
        self.merged_rounds = 0
        self.saved_block_reads = 0

    def join(self, seal, blocks, edition, receipt):
        """返回 ``(results, waited_ms, scheme_info)``。"""
        key = (seal.name, tuple(blocks))
        if not self.enabled:
            results, waited, meta = self.groups.execute_group(
                seal, blocks, edition, "proof")
            return results, waited, {
                "scheme": "dedicated", "group": "ded-" + receipt,
                "group_requests": 1, "block_reads": meta["block_pulls"],
            }

        with self._registry_lock:
            flight = self._flights.get(key)
            if flight is not None and not flight.done:
                leader = False
            else:
                flight = Flight(key, seal, blocks, receipt, edition)
                self._flights[key] = flight
                leader = True

        if leader:
            return self._run_leader(flight, seal, blocks, edition, receipt)

        member_started = monotonic_ns()
        flight.attach(receipt)
        flight.await_done()
        waited = elapsed_ms(member_started)
        if flight.error is not None:
            raise flight.error
        return flight.results, waited, self._info(flight)

    def _run_leader(self, flight, seal, blocks, edition, receipt):
        try:
            results, rail_wait, meta = self.groups.execute_group(
                seal, blocks, edition, "proof")
            flight.finish(results, rail_wait, meta)
        except BaseException as exc:  # 必须释放所有等待成员
            flight.fail(exc)
            raise
        finally:
            with self._registry_lock:
                if self._flights.get(flight.key) is flight:
                    del self._flights[flight.key]
            self._record(flight)
        return results, rail_wait, self._info(flight, meta=meta)

    @staticmethod
    def _info(flight, meta=None):
        if meta is None:
            meta = flight.meta or {"block_pulls": 0}
        return {
            "scheme": "coalesced" if flight.size > 1 else "solo",
            "group": flight.flight_id,
            "group_requests": flight.size,
            "block_reads": meta["block_pulls"],
        }

    def _record(self, flight):
        duration = elapsed_ms(flight.created_ns) if flight.completed_ns else None
        record = {
            "group": flight.flight_id,
            "medium": flight.seal_name,
            "blocks": list(flight.blocks),
            "edition": flight.edition,
            "leader": flight.leader_receipt,
            "receipts": [flight.leader_receipt, *flight.members],
            "requests": flight.size,
            "block_reads": flight.meta["block_pulls"] if flight.meta else 0,
            "rail_wait_ms": flight.rail_wait_ms,
            "duration_ms": duration,
            "outcome": "failed" if flight.error is not None else "shared",
        }
        with self._registry_lock:
            self.completed += 1
            if flight.size > 1:
                self.merged_rounds += 1
                self.attached += flight.size - 1
                self.saved_block_reads += (flight.size - 1) * len(flight.blocks)
            self._recent.appendleft(record)

    def public(self):
        with self._registry_lock:
            active = [
                {"group": flight.flight_id, "medium": flight.seal_name,
                 "blocks": list(flight.blocks), "edition": flight.edition,
                 "requests": flight.size}
                for flight in self._flights.values()
            ]
            return {
                "enabled": self.enabled,
                "active_flights": len(active),
                "active": active,
                "flights_completed": self.completed,
                "coalesced_requests": self.attached,
                "merged_rounds": self.merged_rounds,
                "duplicate_block_reads_saved": self.saved_block_reads,
                "recent": list(self._recent),
            }
