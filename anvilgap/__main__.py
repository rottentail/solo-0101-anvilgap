import argparse
import signal
from pathlib import Path
from threading import Thread

from .homelock import private_home
from .httpd import Server
from .problems import Problem
from .seed import seed
from .service import VerifyService


def arguments():
    parser = argparse.ArgumentParser(description="启动砧隙在线介质核验台")
    parser.add_argument("--home", type=Path, default=Path(".anvilgap-state"), help="清单及介质目录")
    parser.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1", help="监听地址")
    parser.add_argument("--port", type=int, default=8427, help="端口，0 选择临时端口")
    parser.add_argument("--demo", action="store_true", help="在空目录生成确定性演示介质")
    parser.add_argument("--read-ms", type=int, default=0, choices=range(0, 21), help="每块的演练等待（毫秒）")
    parser.add_argument("--no-coalesce", action="store_true",
                        help="关闭同块并发请求的单飞合并，退回每请求独立读组（用于前后对照）")
    parser.add_argument("--verbose", action="store_true", help="输出 HTTP 访问日志")
    return parser.parse_args()


def main():
    args = arguments()
    with private_home(args.home):
        if args.demo:
            seed(args.home)
        app = VerifyService(args.home, args.read_ms, coalesce=not args.no_coalesce)
        try:
            with Server((args.host, args.port), app, args.verbose) as server:
                signal.signal(signal.SIGTERM, lambda *_: Thread(target=server.shutdown, daemon=True).start())
                print(f"ANVILGAP {server.server_port} {app.events.run}", flush=True)
                try:
                    server.serve_forever(poll_interval=0.2)
                except KeyboardInterrupt:
                    pass
        finally:
            app.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, RuntimeError, Problem) as exc:
        raise SystemExit(f"砧隙启动失败：{exc}") from exc
