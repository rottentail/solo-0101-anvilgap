from pathlib import Path

from .problems import Problem


ROOT = Path(__file__).resolve().parent.parent / "web"
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}


def resolve_asset(path):
    if path == "/":
        file = ROOT / "index.html"
    elif path.startswith("/anvil-ui/") and len(path.split("/")) == 3:
        file = ROOT / path.split("/")[-1]
    else:
        raise Problem(404, "page_missing", "未找到该页面。")
    mime = TYPES.get(file.suffix)
    if not mime or not file.is_file():
        raise Problem(404, "asset_missing", "未找到该资源。")
    return mime + "; charset=utf-8", file.read_bytes()
