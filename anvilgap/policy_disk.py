import json
from dataclasses import dataclass

from .atomicfile import store_json
from .limits import Limits


HISTORY_SIZE = 12


@dataclass(frozen=True)
class Edition:
    number: int
    limits: Limits
    kind: str
    origin: int | None = None

    def public(self):
        return {"number": self.number, "limits": self.limits.public(), "kind": self.kind, "origin": self.origin}


def load_editions(path):
    if not path.exists():
        return (Edition(0, Limits(), "startup"),)
    with path.open("rb") as source:
        raw = source.read(65537)
    if len(raw) > 65536:
        raise ValueError("运行方案记录过大。")
    data = json.loads(raw)
    entries = data["editions"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= HISTORY_SIZE:
        raise ValueError("运行方案记录范围无效。")
    editions = []
    for entry in entries:
        number, kind, origin = entry["number"], entry["kind"], entry["origin"]
        if type(number) is not int or not 0 <= number <= 2**53 - 1:
            raise ValueError("方案修订编号无效。")
        if editions and number != editions[-1].number + 1:
            raise ValueError("方案历史不连续。")
        if kind == "restore":
            if type(origin) is not int or not 0 <= origin < number:
                raise ValueError("撤回来源无效。")
        elif origin is not None or kind != ("startup" if number == 0 else "install"):
            raise ValueError("方案历史动作无效。")
        editions.append(Edition(number, Limits.parse(entry["limits"]), kind, origin))
    if data["active"] != editions[-1].number:
        raise ValueError("当前方案与方案历史不一致。")
    return tuple(editions)


def write_editions(path, editions):
    store_json(path, {"active": editions[-1].number, "editions": [edition.public() for edition in editions]})
