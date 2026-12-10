from threading import Lock

from .limits import Limits
from .policy_disk import FORMAT_VERSION, HISTORY_SIZE, Edition, load_editions, migrate_editions, write_editions
from .problems import Problem, integer


class HotDesk:
    def __init__(self, home, events):
        self.path = home / "policy.json"
        self.events = events
        self.lock = Lock()
        self.editions, self.storage = load_editions(self.path)
        if self.storage != FORMAT_VERSION:
            try:
                migrate_editions(self.path, self.editions)
            except OSError as exc:
                self.events.add("policy_migration_deferred", storage=self.storage, reason=str(exc))
            else:
                self.storage = FORMAT_VERSION
                self.events.add("policy_migrated", storage=FORMAT_VERSION, active=self.editions[-1].number)

    def current(self):
        with self.lock:
            return self.editions[-1]

    def view(self):
        return {
            "active": self.editions[-1].public(),
            "retained": [edition.public() for edition in reversed(self.editions[:-1])],
        }

    def public(self):
        with self.lock:
            return self.view()

    def record(self):
        with self.lock:
            return {"format": self.storage, **self.view()}

    def commit(self, base, *, limits=None, origin=None):
        integer(base, 0, 2**53 - 1, "基准代次")
        with self.lock:
            active = self.editions[-1].number
            if base != active:
                raise Problem(409, "stale_policy", "方案基准已变化，请重新查看。", active=active)
            if active == 2**53 - 1:
                raise Problem(409, "policy_exhausted", "方案修订编号已用尽。")
            if origin is not None:
                retained = next((edition for edition in self.editions[:-1] if edition.number == origin), None)
                if retained is None:
                    raise Problem(404, "edition_unavailable", "该撤回目标未保留。")
                new = Edition(active + 1, retained.limits, "restore", origin)
            else:
                new = Edition(active + 1, limits, "install")
            history = (*self.editions, new)[-HISTORY_SIZE:]
            try:
                write_editions(self.path, history)
            except OSError as exc:
                raise Problem(503, "policy_write_failed", "方案此刻无法写入。") from exc
            self.editions = history
            self.storage = FORMAT_VERSION
            self.events.add("policy_changed", **new.public())
            return new.public()

    def install(self, base, limits):
        return self.commit(base, limits=Limits.parse(limits))

    def restore(self, base, origin):
        return self.commit(base, origin=integer(origin, 0, 2**53 - 1, "撤回目标"))
