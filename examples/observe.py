"""Use the public endpoints to walk a seeded operating desk."""

import argparse
import json
from urllib.request import urlopen

from access import eventually, install, request, wait_job
from instance import instance, medium_home


def catalog(base):
    result = request(base, "media")
    assert [(item["name"], item["blocks"]) for item in result["media"]] == [
        ("copper", 768), ("chalk", 144), ("flint", 192),
    ]
    error = request(base, "proofs", {"medium": "elsewhere", "first": 0, "count": 1}, 404)
    with urlopen(base, timeout=5) as page:
        assert "盘面与覆盖" in page.read().decode()
    return {"media": len(result["media"]), "rails": result["rails"], "unknown": error["error"]}


def proof(base):
    result = request(base, "proofs", {"medium": "chalk", "first": 10, "count": 3})
    assert [item["outcome"] for item in result["blocks"]] == ["matched", "mismatch", "matched"]
    tail = request(base, "proofs", {"medium": "chalk", "first": 143, "count": 1})["blocks"][0]
    short = request(base, "proofs", {"medium": "flint", "first": 191, "count": 1})["blocks"][0]
    invalid = request(base, "proofs", {"medium": "flint", "first": 191, "count": 2}, 422)
    assert (tail["outcome"], tail["observed_bytes"]) == ("matched", 12288)
    assert (short["outcome"], short["observed_bytes"]) == ("short", 7680)
    return {"verdicts": [item["outcome"] for item in result["blocks"]], "short": short["observed_bytes"],
            "invalid": invalid["error"]}


def sweep(base):
    submitted = request(base, "sweeps", {"medium": "chalk"}, 202)
    invalid = request(base, "sweeps", {"medium": "elsewhere"}, 404)
    job = wait_job(base, submitted["job"], "complete", "failed")
    assert job["state"] == "complete" and job["checked"] == 144 and job["outcomes"]["mismatch"] == 1
    assert job["findings"][0]["block"] == 11
    return {"checked": job["checked"], "anomalous": job["findings"][0]["block"], "invalid": invalid["error"]}


def cancellation(base):
    fore = request(base, "sweeps", {"medium": "copper"}, 202)
    reserve = request(base, "sweeps", {"medium": "flint"}, 202)
    stopped = request(base, f"sweeps/{reserve['job']}/cancel", {})
    assert stopped["state"] == "cancelled" and stopped["checked"] == 0
    job = fore["job"]
    eventually(lambda: request(base, f"sweeps/{job}"), lambda result: result["checked"] >= 16)
    request(base, f"sweeps/{job}/cancel", {})
    cut = wait_job(base, job, "cancelled")
    assert 16 <= cut["checked"] < cut["total"]
    assert sum(cut["outcomes"].values()) == cut["checked"]
    missing = request(base, "sweeps/absent", expected=404)
    return {"queued_cancelled": stopped["checked"], "active_cancelled": cut["checked"], "missing": missing["error"]}


def policy(base):
    old = request(base, "policy")["active"]
    rejected = request(base, "policy/install", {"base": old["number"], "limits": {"slice_blocks": 0, "gap_ms": 0}}, 422)
    assert request(base, "policy")["active"] == old
    return {"edition": old["number"], "bounds": rejected["error"]}


def installation(base):
    old = request(base, "policy")["active"]["number"]
    before = request(base, "process")
    queued = request(base, "sweeps", {"medium": "copper"}, 202)
    try:
        eventually(lambda: request(base, "pulse"), lambda result: result["rails"]["kiln"]["active"] == "sweep")
        new = install(base, old, 3, 6)
        request(base, "policy/install", {"base": old, "limits": new["limits"]}, 409)
        immediate = request(base, "proofs", {"medium": "chalk", "first": 11, "count": 1})
        assert immediate["edition"] == new["number"] and immediate["blocks"][0]["outcome"] == "mismatch"
        job = eventually(lambda: request(base, f"sweeps/{queued['job']}"),
                         lambda result: result["last_edition"] == new["number"])
        assert job["first_edition"] == old
        after = request(base, "process")
        assert (before["pid"], before["run"]) == (after["pid"], after["run"])
    finally:
        request(base, f"sweeps/{queued['job']}/cancel", {})
        wait_job(base, queued["job"], "cancelled", "complete")
    return {"pid": after["pid"], "from": old, "to": new["number"], "mixed_coverage": job["recent_edition_blocks"]}


def rollback(base):
    active = request(base, "policy")["active"]
    issued = install(base, active["number"], 2, 4)
    old = request(base, "policy/restore", {"base": issued["number"], "origin": active["number"]}, 201)
    assert old["limits"] == active["limits"] and old["number"] > issued["number"]
    invalid = request(base, "policy/restore", {"base": old["number"], "origin": old["number"]}, 404)
    return {"current": old["number"], "restored_from": old["origin"], "invalid": invalid["error"]}


def pulse(base):
    start = request(base, "pulse")
    request(base, "proofs", {"medium": "chalk", "first": 11, "count": 2})
    end = request(base, "pulse")
    assert end["totals"]["proof_blocks"] == start["totals"].get("proof_blocks", 0) + 2
    assert end["totals"]["proof_discrepancies"] == start["totals"].get("proof_discrepancies", 0) + 1
    return {"proof_blocks": end["totals"]["proof_blocks"], **end["proof_latency"]}


def kernel(base):
    start = request(base, "process")
    request(base, "proofs", {"medium": "copper", "first": 30, "count": 3})
    end = request(base, "process")
    assert start["pid"] == end["pid"] and start["at_ns"] < end["at_ns"]
    if end["available"]:
        assert end["io"]["rchar"] - start["io"]["rchar"] >= 3 * 65536
    return {"available": end["available"], "pid": end["pid"], "io": end["io"], "status": end["status"]}


def event_page(base):
    start = request(base, "events")
    request(base, "proofs", {"medium": "chalk", "first": 11, "count": 1})
    one = request(base, f"events?run={start['run']}&after={start['next']}&limit=1")
    two = request(base, f"events?run={start['run']}&after={one['next']}&limit=100")
    assert one["events"][0]["event"] == "proof_started"
    assert two["events"][0]["event"] == "proof_finished"
    assert one["events"][0]["receipt"] == two["events"][0]["receipt"]
    invalid = request(base, "events?run=old-instance&after=0", expected=409)
    return {"sequences": [one["next"], two["next"]], "invalid": invalid["error"]}


def handoff(base):
    opened = request(base, "handoffs", {}, 201)
    request(base, "proofs", {"medium": "chalk", "first": 11, "count": 1})
    request(base, "proofs", {"medium": "copper", "first": 0, "count": 2})
    pending = request(base, "handoffs", {}, 201)
    early = request(base, f"handoffs/{pending['handoff']}", expected=409)
    summary = request(base, f"handoffs/{opened['handoff']}/close", {})
    assert summary["completed_proofs"] == 2 and summary["unfinished_proofs"] == 0
    document = request(base, f"handoffs/{opened['handoff']}")
    assert document["format"] == "anvilgap-handoff/1" and document["process"]["run"] == opened["run"]
    assert document["missing"]["events_before"] is None
    outcomes = [block["outcome"] for item in document["proofs"]["completed"] for block in item["blocks"]]
    assert "mismatch" in outcomes
    closed = request(base, f"handoffs/{opened['handoff']}/close", {}, 409)
    stale = request(base, "events?limit=1")["head"]
    for _ in range(160):
        request(base, "proofs", {"medium": "chalk", "first": 0, "count": 1})
    lagged = request(base, "handoffs", {"after": stale}, 201)
    request(base, "proofs", {"medium": "chalk", "first": 1, "count": 1})
    request(base, f"handoffs/{lagged['handoff']}/close", {})
    gapped = request(base, f"handoffs/{lagged['handoff']}")
    gap = gapped["missing"]["events_before"]
    assert gap and gap["dropped"] > 0 and gapped["window"]["first_sequence"] == gap["oldest_retained"]
    request(base, f"handoffs/{pending['handoff']}/close", {})
    listing = request(base, "handoffs")
    assert {item["handoff"] for item in listing["stored"]} >= {opened["handoff"], lagged["handoff"]}
    invalid = request(base, "handoffs", {"after": 2**40}, 422)
    missing = request(base, "handoffs/0123456789abcdef", expected=404)
    return {"completed": summary["completed_proofs"], "gap_dropped": gap["dropped"],
            "stored": len(listing["stored"]), "open_early": early["error"],
            "closed_again": closed["error"], "invalid": invalid["error"], "missing": missing["error"]}


CHECKS = {"catalog": catalog, "proof": proof, "sweep": sweep, "cancel": cancellation,
          "policy": policy, "install": installation, "restore": rollback, "pulse": pulse,
          "process": kernel, "events": event_page, "handoff": handoff}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflow", choices=(*CHECKS, "all"))
    args = parser.parse_args()
    modes = CHECKS if args.workflow == "all" else {args.workflow: CHECKS[args.workflow]}
    with medium_home() as home, instance(home, read_ms=4) as base:
        for name, operation in modes.items():
            print(json.dumps({"workflow": name, **operation(base)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
