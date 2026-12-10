import json
from dataclasses import dataclass

from .atomicfile import store_json
from .limits import Limits


HISTORY_SIZE = 12
FORMAT_VERSION = 2
RECORD_BYTES = 65536


@dataclass(frozen=True)
class Edition:
    number: int
    limits: Limits
    kind: str
    origin: int | None = None

    def public(self):
        return {"number": self.number, "limits": self.limits.public(), "kind": self.kind, "origin": self.origin}


def parse_editions(data):
    if not isinstance(data, dict):
        raise ValueError("运行方案记录结构无效。")
    try:
        entries = data["editions"]
        active = data["active"]
    except KeyError as exc:
        raise ValueError("运行方案记录结构无效。") from exc
    if not isinstance(entries, list) or not 1 <= len(entries) <= HISTORY_SIZE:
        raise ValueError("运行方案记录范围无效。")
    editions = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("运行方案记录结构无效。")
        try:
            number, kind, origin, limits = entry["number"], entry["kind"], entry["origin"], entry["limits"]
        except KeyError as exc:
            raise ValueError("运行方案记录结构无效。") from exc
        if type(number) is not int or not 0 <= number <= 2**53 - 1:
            raise ValueError("方案修订编号无效。")
        if editions and number != editions[-1].number + 1:
            raise ValueError("方案历史不连续。")
        if kind == "restore":
            if type(origin) is not int or not 0 <= origin < number:
                raise ValueError("撤回来源无效。")
        elif origin is not None or kind != ("startup" if number == 0 else "install"):
            raise ValueError("方案历史动作无效。")
        editions.append(Edition(number, Limits.parse(limits), kind, origin))
    if active != editions[-1].number:
        raise ValueError("当前方案与方案历史不一致。")
    return tuple(editions)


def load_editions(path):
    """Read the persisted record, returning its editions and the storage version found."""
    if not path.exists():
        return (Edition(0, Limits(), "startup"),), FORMAT_VERSION
    with path.open("rb") as source:
        raw = source.read(RECORD_BYTES + 1)
    if len(raw) > RECORD_BYTES:
        raise ValueError("运行方案记录过大。")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError("运行方案记录损坏或不完整。") from exc
    if not isinstance(data, dict):
        raise ValueError("运行方案记录结构无效。")
    version = data.get("format", 1)
    if type(version) is not int or not 1 <= version <= FORMAT_VERSION:
        raise ValueError(f"运行方案记录版本无法辨认：{version!r}。")
    return parse_editions(data), version


def write_editions(path, editions):
    store_json(path, {"format": FORMAT_VERSION, "active": editions[-1].number,
                      "editions": [edition.public() for edition in editions]})


def migrate_editions(path, editions):
    """Rewrite a legacy record in the current format, then re-read and compare item by item."""
    expected = [edition.public() for edition in editions]
    write_editions(path, editions)
    reloaded, version = load_editions(path)
    if version != FORMAT_VERSION or [edition.public() for edition in reloaded] != expected:
        raise ValueError("运行方案迁移后核对不一致。")
    return reloaded
