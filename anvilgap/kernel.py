import os
from pathlib import Path
from time import monotonic_ns


IO_FIELDS = ("rchar", "syscr", "read_bytes", "write_bytes")
STATUS_FIELDS = ("VmRSS", "Threads", "voluntary_ctxt_switches", "nonvoluntary_ctxt_switches")
LABELS = {"VmRSS": "rss_kib", "Threads": "threads", "voluntary_ctxt_switches": "voluntary_switches",
          "nonvoluntary_ctxt_switches": "involuntary_switches"}


def selected_fields(filename, wanted):
    try:
        lines = Path(filename).read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError):
        return None
    result = {}
    for line in lines:
        field, _, value = line.partition(":")
        if field in wanted:
            try:
                result[LABELS.get(field, field)] = int(value.split()[0])
            except (ValueError, IndexError):
                continue
    return result


def sample(run):
    data = selected_fields("/proc/self/io", IO_FIELDS)
    status = selected_fields("/proc/self/status", STATUS_FIELDS)
    return {
        "run": run, "pid": os.getpid(), "at_ns": monotonic_ns(),
        "io": data, "status": status, "available": data is not None and status is not None,
    }
