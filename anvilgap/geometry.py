from dataclasses import dataclass

from .problems import Problem, integer


@dataclass(frozen=True)
class Geometry:
    block_bytes: int
    length: int

    @property
    def blocks(self):
        return (self.length + self.block_bytes - 1) // self.block_bytes

    def span(self, block):
        offset = block * self.block_bytes
        return offset, min(self.block_bytes, self.length - offset)

    def requested(self, first, count):
        integer(first, 0, self.blocks - 1, "起始块")
        integer(count, 1, 12, "块数")
        if first + count > self.blocks:
            raise Problem(422, "outside_medium", "请求区间越过介质末块。")
        return range(first, first + count)
