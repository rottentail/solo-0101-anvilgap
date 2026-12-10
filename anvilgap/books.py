import json

from .problems import Problem
from .seals import read_seal


class SealBook:
    def __init__(self, home):
        path = home / "seals.json"
        with path.open("rb") as source:
            raw = source.read(5_000_001)
        if len(raw) > 5_000_000:
            raise ValueError("封存清单超过大小限制。")
        data = json.loads(raw)
        records = data.get("media") if isinstance(data, dict) else None
        if not isinstance(records, list) or not 1 <= len(records) <= 16:
            raise ValueError("封存清单应含 1 至 16 个介质。")
        self.media = {}
        for record in records:
            seal = read_seal(home, record)
            if seal.name in self.media:
                raise ValueError(f"重复的介质标识 {seal.name}")
            self.media[seal.name] = seal

    def get(self, name):
        try:
            return self.media[name]
        except KeyError as exc:
            raise Problem(404, "unknown_medium", "封存清单中没有该介质。") from exc
