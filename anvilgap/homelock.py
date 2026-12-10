import fcntl
from contextlib import contextmanager


@contextmanager
def private_home(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (home / ".anvilgap.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("已有砧隙实例占用此介质目录。") from exc
        yield
