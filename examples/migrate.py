"""Migrate a real legacy policy volume to the versioned record while both client generations keep operating."""

import json
import os
from subprocess import run
from sys import executable
from threading import Thread
from time import monotonic, sleep

from access import eventually, install, request, wait_job
from compare import Traffic
from instance import ROOT, instance, medium_home


def legacy_record():
    """Twelve retained revisions of real publish and restore history in the unmarked format."""
    plan = [
        ("startup", None, (16, 0)),
        ("install", None, (8, 4)),
        ("install", None, (3, 6)),
        ("restore", 1, None),
        ("install", None, (24, 80)),
        ("restore", 2, None),
        ("install", None, (16, 0)),
        ("install", None, (5, 10)),
        ("restore", 4, None),
        ("install", None, (2, 2)),
        ("restore", 0, None),
        ("install", None, (12, 8)),
    ]
    editions = []
    for number, (kind, origin, values) in enumerate(plan):
        limits = dict(editions[origin]["limits"]) if values is None else {
            "slice_blocks": values[0], "gap_ms": values[1],
        }
        editions.append({"number": number, "kind": kind, "origin": origin, "limits": limits})
    return {"active": editions[-1]["number"], "editions": editions}


def write_legacy(home, record):
    """Byte-compatible with the previous writer: compact JSON without a format marker."""
    (home / "policy.json").write_text(json.dumps(record, ensure_ascii=False, separators=(",", ":")),
                                      encoding="utf-8")


def read_record(home):
    return json.loads((home / "policy.json").read_text(encoding="utf-8"))


def check_same_history(before, after):
    """Item-by-item: values, restore origins, active edition, retention order."""
    assert after["active"] == before["active"] == after["editions"][-1]["number"]
    former, current = before["editions"], after["editions"]
    assert [entry["number"] for entry in current] == [entry["number"] for entry in former]
    for old, new in zip(former, current):
        assert new["limits"] == old["limits"], new
        assert new["origin"] == old["origin"], new
        assert new["kind"] == old["kind"], new
    return {"revisions": len(current), "active": after["active"]}


def migration(base, home, before):
    stored = request(base, "policy/storage")
    assert stored["format"] == 2 and stored["active"]["number"] == before["active"]
    disk = read_record(home)
    assert disk["format"] == 2
    summary = check_same_history(before, disk)
    assert stored["active"] == disk["editions"][-1]
    assert stored["retained"] == list(reversed(disk["editions"][:-1]))
    page = request(base, "events?limit=100")
    assert any(event["event"] == "policy_migrated" for event in page["events"])
    return {"format": stored["format"], **summary}


def online(base):
    active = request(base, "policy")["active"]["number"]
    process = request(base, "process")
    job = request(base, "sweeps", {"medium": "copper"}, 202)["job"]
    admitted = {}

    def queued_proof():
        try:
            admitted.update(request(base, "proofs", {"medium": "chalk", "first": 10, "count": 2}))
        except Exception as exc:
            admitted["error"] = str(exc)

    try:
        eventually(lambda: request(base, "pulse"), lambda pulse: pulse["rails"]["kiln"]["active"] == "sweep")
        worker = Thread(target=queued_proof)
        worker.start()
        eventually(lambda: request(base, "events?limit=100"),
                   lambda page: any(event["event"] == "proof_started" and event["edition"] == active
                                    for event in page["events"]))
        started = request(base, f"sweeps/{job}")["checked"]
        with Traffic(base, "chalk", 10, 3, 0.05) as traffic:
            began = monotonic()
            installed = install(base, active, 6, 2)
            install_ms = (monotonic() - began) * 1000
            began = monotonic()
            restored = request(base, "policy/restore", {"base": installed["number"], "origin": active}, 201)
            restore_ms = (monotonic() - began) * 1000
            assert install_ms < 300 and restore_ms < 300
            sleep(0.3)
        worker.join()
        assert "error" not in admitted and admitted["edition"] == active
        assert request(base, "process")["pid"] == process["pid"]
        assert request(base, f"sweeps/{job}")["checked"] > started
        final = eventually(lambda: request(base, f"sweeps/{job}"),
                           lambda detail: detail["last_edition"] == restored["number"])
        assert final["first_edition"] == active
        assert {str(active), str(restored["number"])} <= set(final["recent_edition_blocks"])
        assert final["older_edition_blocks"] + sum(final["recent_edition_blocks"].values()) == final["checked"]
        errors = sum("error" in record for record in traffic.records)
        assert traffic.records and errors == 0
        return {"install_ms": round(install_ms, 1), "restore_ms": round(restore_ms, 1), "pid": process["pid"],
                "admitted_edition": admitted["edition"], "coverage": final["checked"],
                "samples": len(traffic.records)}
    finally:
        request(base, f"sweeps/{job}/cancel", {})
        wait_job(base, job, "cancelled", "complete")


def reopen(home, expected):
    image = (home / "policy.json").read_bytes()
    with instance(home, read_ms=4) as base:
        assert (home / "policy.json").read_bytes() == image
        page = request(base, "events?limit=100")
        assert not any(event["event"] == "policy_migrated" for event in page["events"])
        started = [event for event in page["events"] if event["event"] == "service_started"]
        assert started and started[0]["storage"] == 2
        stored = request(base, "policy/storage")
        assert stored["format"] == 2 and stored["active"]["number"] == expected
        proof = request(base, "proofs", {"medium": "chalk", "first": 11, "count": 1})
        assert proof["edition"] == expected and proof["blocks"][0]["outcome"] == "mismatch"
        installed = install(base, expected, 9, 1)
        restored = request(base, "policy/restore", {"base": installed["number"], "origin": expected}, 201)
        assert restored["origin"] == expected
        stored = request(base, "policy/storage")
        disk = read_record(home)
        assert stored["format"] == disk["format"] == 2 and disk["active"] == restored["number"]
        assert stored["active"] == disk["editions"][-1]
        assert stored["retained"] == list(reversed(disk["editions"][:-1]))
        numbers = [entry["number"] for entry in disk["editions"]]
        assert len(numbers) <= 12 and numbers == sorted(numbers) and len(set(numbers)) == len(numbers)
        return {"active": restored["number"], "retained": len(stored["retained"]),
                "restored_from": restored["origin"], "proof_edition": proof["edition"]}


def deferred():
    with medium_home() as home:
        with instance(home) as base:
            request(base, "policy")
        write_legacy(home, legacy_record())
        os.chmod(home, 0o555)
        try:
            with instance(home) as base:
                stored = request(base, "policy/storage")
                assert stored["format"] == 1 and stored["active"]["number"] == 11
                page = request(base, "events?limit=100")
                assert any(event["event"] == "policy_migration_deferred" for event in page["events"])
                failed = request(base, "policy/install",
                                 {"base": 11, "limits": {"slice_blocks": 4, "gap_ms": 4}}, 503)
                assert failed["error"] == "policy_write_failed"
                assert request(base, "policy")["active"]["number"] == 11
                assert "format" not in read_record(home)
                os.chmod(home, 0o755)
                installed = install(base, 11, 4, 4)
                assert installed["number"] == 12
                assert request(base, "policy/storage")["format"] == 2
                assert read_record(home)["format"] == 2
                return {"deferred_format": stored["format"], "write_failed": failed["error"],
                        "migrated_format": 2, "active": installed["number"]}
        finally:
            os.chmod(home, 0o755)


def boot_failure(home):
    args = [executable, "-m", "anvilgap", "--home", str(home), "--demo", "--port", "0"]
    result = run(args, cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0, result.stdout
    return result.stderr.strip()


def damaged():
    with medium_home() as home:
        with instance(home):
            pass
        policy = home / "policy.json"
        raw = json.dumps(legacy_record(), ensure_ascii=False, separators=(",", ":")).encode()
        policy.write_bytes(raw[:48])
        truncated = boot_failure(home)
        assert "损坏" in truncated and policy.read_bytes() == raw[:48]
        future = json.dumps({"format": 3, **legacy_record()}, ensure_ascii=False, separators=(",", ":")).encode()
        policy.write_bytes(future)
        unknown = boot_failure(home)
        assert "无法辨认" in unknown and policy.read_bytes() == future
        return {"truncated": truncated, "unknown_version": unknown}


def main():
    with medium_home() as home:
        before = legacy_record()
        write_legacy(home, before)
        with instance(home, read_ms=4) as base:
            print(json.dumps({"workflow": "migration", **migration(base, home, before)}, ensure_ascii=False),
                  flush=True)
            print(json.dumps({"workflow": "online", **online(base)}, ensure_ascii=False), flush=True)
            expected = request(base, "policy")["active"]["number"]
        print(json.dumps({"workflow": "reopen", **reopen(home, expected)}, ensure_ascii=False), flush=True)
    print(json.dumps({"workflow": "deferred", **deferred()}, ensure_ascii=False), flush=True)
    print(json.dumps({"workflow": "damaged", **damaged()}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
