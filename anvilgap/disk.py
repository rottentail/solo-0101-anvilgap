import os
from contextlib import contextmanager
from threading import Lock
from time import sleep


class FaceReader:
    """实际盘面读取器。

    ``read_ms`` 为合成台给每个块读取注入的固定等待，便于在不同机器上复现
    慢盘队列。``block_pulls`` 是进入块层的读取次数（每次 ``pull`` 一块），
    与内核 ``/proc/self/io`` 的边界不同：页缓存命中时 ``read_bytes`` 可能
    不增长，但本计数仍反映服务发起了多少次块读取。
    """

    def __init__(self, read_ms):
        self.read_ms = read_ms
        self.delay = read_ms / 1000
        self._lock = Lock()
        self.block_pulls = 0
        self.pull_bytes = 0

    @contextmanager
    def open(self, path):
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            yield None
            return
        try:
            yield descriptor
        finally:
            os.close(descriptor)

    def pull(self, descriptor, offset, length):
        if descriptor is None:
            return None
        if self.delay:
            sleep(self.delay)
        with self._lock:
            self.block_pulls += 1
        try:
            incoming = os.pread(descriptor, length, offset)
        except OSError:
            return None
        with self._lock:
            self.pull_bytes += len(incoming)
        return incoming

    def stats(self):
        with self._lock:
            return {
                "read_ms": self.read_ms,
                "block_pulls": self.block_pulls,
                "pull_bytes": self.pull_bytes,
            }
