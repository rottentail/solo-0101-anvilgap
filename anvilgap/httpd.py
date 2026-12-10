import json
import re
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore
from urllib.parse import urlsplit

from . import api
from .assets import resolve_asset
from .problems import Problem
from .watch import SseStream


LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?\Z", re.I)
BUSY = (b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\n"
        b"Connection: close\r\nRetry-After: 1\r\n\r\n")


class Handler(BaseHTTPRequestHandler):
    server_version = "Anvilgap"
    sys_version = ""

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, format, *args):
        if self.server.verbose:
            super().log_message(format, *args)

    def send_bytes(self, status, payload, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, status, data):
        self.send_bytes(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def execute(self):
        try:
            if not LOCAL_HOST.fullmatch(self.headers.get("Host", "")):
                raise Problem(403, "local_only", "工位只接受本机来源。")
            if self.command == "POST":
                origin = self.headers.get("Origin")
                if origin and origin != "http://" + self.headers["Host"]:
                    raise Problem(403, "origin_refused", "工位只接受同源操作。")
            target = urlsplit(self.path)
            if target.scheme or target.netloc:
                raise Problem(400, "invalid_target", "请求地址无效。")
            if target.path.startswith(api.PREFIX):
                endpoint = target.path[len(api.PREFIX):]
                if self.command == "POST":
                    if target.query:
                        raise Problem(422, "invalid_query", "该操作只读取请求体。")
                    status, data = api.write(self.server.service, endpoint, self)
                else:
                    data = api.read(self.server.service, endpoint, target.query)
                    if isinstance(data, SseStream):
                        data.serve(self)
                        return
                    status, data = 200, data
                self.send_json(status, data)
            elif self.command == "GET":
                mime, content = resolve_asset(target.path)
                self.send_bytes(200, content, mime)
            else:
                raise Problem(404, "route_missing", "未找到该接口。")
        except Problem as exc:
            try:
                self.send_json(exc.status, exc.payload)
            except OSError:
                return
        except (ConnectionError, socket.timeout):
            return
        except ValueError:
            self.send_json(400, {"error": "invalid_request", "message": "请求格式无效。"})

    do_GET = execute
    do_POST = execute


class Server(ThreadingHTTPServer):
    daemon_threads = False
    request_queue_size = 64

    def __init__(self, address, service, verbose):
        self.service = service
        self.verbose = verbose
        self.slots = BoundedSemaphore(48)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            try:
                request.settimeout(0.1)
                request.sendall(BUSY)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()
