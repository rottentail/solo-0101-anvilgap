import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .geometry import Geometry


IDENTIFIER = re.compile(r"[a-z][a-z0-9-]{0,23}\Z")
HEX_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class Seal:
    name: str
    title: str
    rail: str
    path: Path
    geometry: Geometry
    expected: tuple[str, ...]
    identity: str

    def public(self):
        return {
            "name": self.name,
            "title": self.title,
            "rail": self.rail,
            "size": self.geometry.length,
            "block_bytes": self.geometry.block_bytes,
            "blocks": self.geometry.blocks,
            "seal": self.identity,
        }


def read_seal(home, record):
    if not isinstance(record, dict):
        raise ValueError("封存条目须为对象。")
    name, rail, title = record["name"], record["rail"], record["title"]
    if any(not isinstance(value, str) or not IDENTIFIER.fullmatch(value) for value in (name, rail)):
        raise ValueError("介质或通道标识无效。")
    if not isinstance(title, str) or not 1 <= len(title) <= 40:
        raise ValueError("介质名称长度无效。")
    size, length = record["block_bytes"], record["length"]
    if type(size) is not int or size not in (16384, 32768, 65536, 131072):
        raise ValueError("封存块大小无效。")
    if type(length) is not int or not 1 <= length <= size * 4096:
        raise ValueError("介质长度超出允许范围。")
    geometry = Geometry(size, length)
    parsed = record["digests"]
    if not isinstance(parsed, list) or len(parsed) != geometry.blocks or any(
        not isinstance(digest, str) or not HEX_DIGEST.fullmatch(digest) for digest in parsed
    ):
        raise ValueError("块摘要与封存几何不符。")
    identity = hashlib.sha256()
    identity.update(f"{name}/{size}/{length}\n".encode("ascii"))
    for digest in parsed:
        identity.update(bytes.fromhex(digest))
    return Seal(name, title, rail, home / f"{name}.face", geometry, tuple(parsed), identity.hexdigest())
