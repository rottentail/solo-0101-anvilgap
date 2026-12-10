import json
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def request(base, path, data=None, expected=200):
    payload = None if data is None else json.dumps(data).encode()
    headers = {} if payload is None else {"Content-Type": "application/json"}
    req = Request(f"{base}/anvil/v1/{path}", data=payload, headers=headers)
    try:
        with urlopen(req, timeout=5) as result:
            status, body = result.status, result.read()
    except HTTPError as exc:
        with exc:
            status, body = exc.code, exc.read()
    value = json.loads(body)
    if status != expected:
        raise RuntimeError(f"{path}: 预期 HTTP {expected}，实际 {status}，{value}")
    return value


def eventually(operation, predicate, seconds=8):
    until = monotonic() + seconds
    while monotonic() < until:
        result = operation()
        if predicate(result):
            return result
        sleep(0.01)
    raise RuntimeError("观测窗口内未出现预期状态。")


def wait_job(base, job, *states):
    return eventually(lambda: request(base, f"sweeps/{job}"), lambda value: value["state"] in states)


def install(base, edition, blocks, gap=0):
    return request(base, "policy/install", {"base": edition, "limits": {"slice_blocks": blocks, "gap_ms": gap}}, 201)
