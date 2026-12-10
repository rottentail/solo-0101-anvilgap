import re

from .http_input import body, query, query_number, string
from .problems import Problem, integer
from .watch import MAX_WATCHES, SseStream, watch_key


PREFIX = "/anvil/v1/"
KEY_PARTS = re.compile(r"^([a-z][a-z0-9-]{0,23}):([0-9]{1,5})\Z")


def parse_watches(raw, catalog):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_WATCHES:
        raise Problem(422, "invalid_watches", f"订阅须包含 1 至 {MAX_WATCHES} 个介质块。")
    watches = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"medium", "block"}:
            raise Problem(422, "invalid_watch", "每个订阅目标须为含 medium 与 block 的对象。")
        name = string(item["medium"], "介质标识")
        seal = catalog.get(name)
        block = item["block"]
        integer(block, 0, seal.geometry.blocks - 1, "块序号")
        key = watch_key(name, block)
        if key not in seen:
            seen.add(key)
            watches.append((name, block))
    return watches


def parse_key_list(raw, catalog):
    if not isinstance(raw, str) or not raw:
        raise Problem(422, "invalid_watch_keys", "keys 须为逗号分隔的 medium:block 列表。")
    parts = raw.split(",")
    if not 1 <= len(parts) <= MAX_WATCHES:
        raise Problem(422, "invalid_watch_keys", f"一次最多查询 {MAX_WATCHES} 个块。")
    watches = []
    for part in parts:
        match = KEY_PARTS.fullmatch(part.strip())
        if match is None:
            raise Problem(422, "invalid_watch_keys", f"订阅目标格式无效：{part}")
        name, block_text = match.group(1), match.group(2)
        seal = catalog.get(name)
        block = int(block_text)
        integer(block, 0, seal.geometry.blocks - 1, "块序号")
        watches.append((name, block))
    return watches


def read(service, endpoint, parameters):
    if endpoint == "events":
        values = query(parameters, {"run", "after", "limit"})
        return service.events.page(values.get("run"), query_number(values.get("after"), None),
                                   query_number(values.get("limit"), 40))
    if endpoint == "dispositions":
        values = query(parameters, {"keys", "medium"})
        if values.get("keys") is not None and values.get("medium") is not None:
            raise Problem(422, "invalid_query", "keys 与 medium 只能择一。")
        if values.get("keys") is not None:
            watches = parse_key_list(values["keys"], service.catalog_index)
            return service.watch.dispositions(watches)
        if values.get("medium") is not None:
            seal = service.catalog_index.get(string(values["medium"], "介质标识"))
            return service.watch.dispositions([(seal.name, block) for block in range(seal.geometry.blocks)])
        return service.watch.all_known()
    if endpoint.startswith("subscriptions/"):
        parts = endpoint.split("/")
        if len(parts) == 2:
            return service.watch.detail(parts[1])
        if len(parts) == 3 and parts[2] == "events":
            values = query(parameters, {"after", "limit", "wait", "run"})
            return service.watch.poll(
                parts[1], query_number(values.get("after"), None),
                query_number(values.get("limit"), 40),
                query_number(values.get("wait"), 0), values.get("run"),
            )
        if len(parts) == 3 and parts[2] == "stream":
            query(parameters, ())
            return SseStream(service.watch, parts[1])
    query(parameters, ())
    if endpoint == "media":
        return service.catalog()
    if endpoint == "sweeps":
        return service.sweeps.list()
    if endpoint.startswith("sweeps/") and endpoint.count("/") == 1:
        return service.sweeps.detail(endpoint.split("/")[1])
    if endpoint == "policy":
        return service.hot.public()
    if endpoint == "pulse":
        return service.pulse()
    if endpoint == "process":
        return service.process()
    raise Problem(404, "route_missing", "未找到该接口。")


def write(service, endpoint, handler):
    if endpoint == "proofs":
        values = body(handler, {"medium", "first", "count"})
        return 200, service.proofs.read(string(values["medium"], "介质标识"), values["first"], values["count"])
    if endpoint == "sweeps":
        values = body(handler, {"medium"})
        return 202, service.sweeps.submit(service.catalog_index.get(string(values["medium"], "介质标识")))
    if endpoint.startswith("sweeps/") and endpoint.endswith("/cancel") and endpoint.count("/") == 2:
        body(handler, ())
        return 200, service.sweeps.cancel(endpoint.split("/")[1])
    if endpoint == "subscriptions":
        values = body(handler, {"watches"})
        return service.watch.create(parse_watches(values["watches"], service.catalog_index))
    if endpoint.startswith("subscriptions/") and endpoint.endswith("/close") and endpoint.count("/") == 2:
        body(handler, ())
        return 200, service.watch.close(endpoint.split("/")[1])
    if endpoint == "policy/install":
        values = body(handler, {"base", "limits"})
        return 201, service.hot.install(values["base"], values["limits"])
    if endpoint == "policy/restore":
        values = body(handler, {"base", "origin"})
        return 201, service.hot.restore(values["base"], values["origin"])
    raise Problem(404, "route_missing", "未找到该接口。")
