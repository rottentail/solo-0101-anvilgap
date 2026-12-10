from dataclasses import asdict, dataclass

from .problems import Problem, integer


@dataclass(frozen=True)
class Limits:
    slice_blocks: int = 16
    gap_ms: int = 0

    def public(self):
        return asdict(self)

    @classmethod
    def parse(cls, value):
        if not isinstance(value, dict) or set(value) != {"slice_blocks", "gap_ms"}:
            raise Problem(422, "invalid_limits", "方案须同时给出后台读组大小和组间留白。")
        return cls(
            integer(value["slice_blocks"], 1, 24, "后台读组大小"),
            integer(value["gap_ms"], 0, 80, "组间留白"),
        )
