from hashlib import sha256


OUTCOMES = ("matched", "mismatch", "short", "unreadable")


def inspect(seal, block, incoming):
    offset, length = seal.geometry.span(block)
    expected = seal.expected[block]
    observed = None
    if incoming is None:
        outcome = "unreadable"
    elif len(incoming) != length:
        outcome = "short"
    else:
        observed = sha256(incoming).hexdigest()
        outcome = "matched" if expected == observed else "mismatch"
    return {
        "block": block, "offset": offset, "outcome": outcome,
        "expected_bytes": length, "observed_bytes": len(incoming) if incoming is not None else 0,
        "expected": expected, "observed": observed,
    }


def compact(result):
    """Condense a block verdict for the event log; anomalous blocks keep their digests."""
    record = {"block": result["block"], "outcome": result["outcome"],
              "observed_bytes": result["observed_bytes"]}
    if result["outcome"] != "matched":
        record["expected"] = result["expected"]
        record["observed"] = result["observed"]
    return record
