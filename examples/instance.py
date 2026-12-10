from contextlib import contextmanager
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
from subprocess import Popen, PIPE, TimeoutExpired
from sys import executable
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent.parent


@contextmanager
def medium_home():
    with TemporaryDirectory(prefix="anvilgap-volume-") as path:
        yield Path(path)


@contextmanager
def instance(home, read_ms=0, coalesce=True):
    args = [executable, "-m", "anvilgap", "--home", str(home), "--demo", "--port", "0", "--read-ms", str(read_ms)]
    if not coalesce:
        args.append("--no-coalesce")
    with Popen(args, cwd=ROOT, stdout=PIPE, bufsize=0) as process:
        try:
            with DefaultSelector() as watcher:
                watcher.register(process.stdout, EVENT_READ)
                if not watcher.select(timeout=12):
                    raise RuntimeError("服务没有在 12 秒内启动。")
            header = process.stdout.readline().decode().split()
            if len(header) != 3 or header[0] != "ANVILGAP":
                raise RuntimeError(f"服务启动失败：{header}")
            yield f"http://127.0.0.1:{header[1]}"
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
