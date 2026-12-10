from math import ceil
from time import monotonic_ns


def elapsed_ms(start):
    return round((monotonic_ns() - start) / 1_000_000, 3)


def distribution(values):
    if not values:
        return {"samples": 0, "p50_ms": None, "p95_ms": None, "max_ms": None}
    ordered = sorted(values)
    return {
        "samples": len(ordered),
        "p50_ms": ordered[ceil(len(ordered) * 0.5) - 1],
        "p95_ms": ordered[ceil(len(ordered) * 0.95) - 1],
        "max_ms": ordered[-1],
    }
