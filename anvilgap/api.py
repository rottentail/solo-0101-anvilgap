from .http_input import body, query, query_number, reference_bytes, string
from .problems import Problem


PREFIX = "/anvil/v1/"


def read(service, endpoint, parameters):
    if endpoint == "events":
        values = query(parameters, {"run", "after", "limit"})
        return service.events.page(values.get("run"), query_number(values.get("after"), None),
                                   query_number(values.get("limit"), 40))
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
    if endpoint == "repairs":
        values = body(handler, {"medium", "block", "bytes"}, 300_000)
        return 200, service.repairs.repair(string(values["medium"], "介质标识"), values["block"],
                                           reference_bytes(values["bytes"]))
    if endpoint == "sweeps":
        values = body(handler, {"medium"})
        return 202, service.sweeps.submit(service.catalog_index.get(string(values["medium"], "介质标识")))
    if endpoint.startswith("sweeps/") and endpoint.endswith("/cancel") and endpoint.count("/") == 2:
        body(handler, ())
        return 200, service.sweeps.cancel(endpoint.split("/")[1])
    if endpoint == "policy/install":
        values = body(handler, {"base", "limits"})
        return 201, service.hot.install(values["base"], values["limits"])
    if endpoint == "policy/restore":
        values = body(handler, {"base", "origin"})
        return 201, service.hot.restore(values["base"], values["origin"])
    raise Problem(404, "route_missing", "未找到该接口。")
