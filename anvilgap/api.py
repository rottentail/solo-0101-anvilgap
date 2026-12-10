from .handover import KLASSES
from .http_input import body, query, query_number, string
from .problems import Problem, integer


PREFIX = "/anvil/v1/"


def read(service, endpoint, parameters):
    if endpoint == "events":
        values = query(parameters, {"run", "after", "limit"})
        return service.events.page(values.get("run"), query_number(values.get("after"), None),
                                   query_number(values.get("limit"), 40))
    if endpoint == "media":
        query(parameters, ())
        return service.catalog()
    if endpoint == "sweeps":
        query(parameters, ())
        return service.sweeps.list()
    if endpoint.startswith("sweeps/") and endpoint.count("/") == 1:
        query(parameters, ())
        return service.sweeps.detail(endpoint.split("/")[1])
    if endpoint == "policy":
        query(parameters, ())
        return service.hot.public()
    if endpoint == "pulse":
        query(parameters, ())
        return service.pulse()
    if endpoint == "process":
        query(parameters, ())
        return service.process()
    if endpoint == "handover/usage":
        query(parameters, ())
        return service.handover.usage()
    if endpoint == "handover/records":
        values = query(parameters, {"medium", "klass", "limit"})
        limit = query_number(values.get("limit"), 50)
        integer(limit, 1, 100, "交接记录页大小")
        medium = values.get("medium")
        if medium is not None:
            service.catalog_index.get(string(medium, "介质标识"))
        klass = values.get("klass")
        if klass is not None and klass not in KLASSES:
            raise Problem(422, "invalid_handover_class", "交接类别须为 anomaly、cancel_boundary 或 routine。")
        return service.handover.list_records(medium, klass, limit)
    if endpoint == "handover/audit":
        values = query(parameters, {"after", "limit"})
        limit = query_number(values.get("limit"), 60)
        integer(limit, 1, 200, "交接审计页大小")
        return service.handover.audit_page(query_number(values.get("after"), None), limit)
    if endpoint.startswith("handover/trace/") and endpoint.count("/") == 2:
        query(parameters, ())
        return service.handover.trace(endpoint.split("/")[2], service.sweeps)
    if endpoint.startswith("handover/records/") and endpoint.count("/") == 2:
        query(parameters, ())
        return service.handover.record_detail(endpoint.split("/")[2])
    query(parameters, ())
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
    if endpoint == "policy/install":
        values = body(handler, {"base", "limits"})
        return 201, service.hot.install(values["base"], values["limits"])
    if endpoint == "policy/restore":
        values = body(handler, {"base", "origin"})
        return 201, service.hot.restore(values["base"], values["origin"])
    if endpoint == "handover/cleanup":
        body(handler, ())
        return 200, service.handover.cleanup()
    if endpoint == "handover/flush":
        body(handler, ())
        return 200, {"flushed": service.handover.flush_now(), "usage": service.handover.usage()}
    if endpoint == "handover/configure":
        values = body(handler, {"cap_bytes", "ttl_seconds"})
        return 200, service.handover.configure(values["cap_bytes"], values["ttl_seconds"])
    if endpoint.startswith("handover/records/") and endpoint.endswith("/release") and endpoint.count("/") == 3:
        body(handler, ())
        return 200, service.handover.release(endpoint.split("/")[2])
    if endpoint.startswith("handover/records/") and endpoint.endswith("/recheck") and endpoint.count("/") == 3:
        body(handler, ())
        job = endpoint.split("/")[2]
        return 200, service.handover.recheck(job, service.proofs)
    raise Problem(404, "route_missing", "未找到该接口。")
