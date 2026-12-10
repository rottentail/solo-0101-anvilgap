import os
from contextlib import contextmanager
from time import sleep


class FaceReader:
    def __init__(self, read_ms):
        self.delay = read_ms / 1000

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

    @contextmanager
    def alter(self, path):
        try:
            descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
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
        try:
            return os.pread(descriptor, length, offset)
        except OSError:
            return None

    def push(self, descriptor, offset, data):
        if descriptor is None:
            return False
        if self.delay:
            sleep(self.delay)
        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                written += os.pwrite(descriptor, view[written:], offset + written)
            os.fsync(descriptor)
            return True
        except OSError:
            return False
