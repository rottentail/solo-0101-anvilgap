import json
import re
from urllib.parse import parse_qs

from .problems import Problem

HEX_BYTES = re.compile(r"(?:[0-9a-f]{2})+\Z")


def body(handler, keys, limit=8192):
    if handler.headers.get_content_type() != "application/json":
        raise Problem(415, "content_type", "请求须使用 JSON。")
    sizes = handler.headers.get_all("Content-Length") or []
    if len(sizes) != 1 or not re.fullmatch(r"[0-9]{1,6}", sizes[0]):
        raise Problem(400, "size_required", "请求长度无效。")
    length = int(sizes[0])
    if length > limit:
        raise Problem(413, "body_too_large", f"请求体超过 {limit} 字节。")
    try:
        raw = handler.rfile.read(length)
        value = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise Problem(400, "invalid_json", "无法读取请求中的 JSON。") from exc
    if not isinstance(value, dict) or set(value) != set(keys):
        raise Problem(422, "invalid_fields", "请求字段与该操作不符。")
    return value


def string(value, label):
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        raise Problem(422, "invalid_string", f"{label}须为 1 至 64 个字符。")
    return value


def reference_bytes(value):
    if not isinstance(value, str) or not HEX_BYTES.fullmatch(value) or len(value) > 262144:
        raise Problem(422, "invalid_reference", "参考字节须为小写十六进制，且不超过一个封存块。")
    return bytes.fromhex(value)


def query(raw, allowed):
    try:
        parts = parse_qs(raw, keep_blank_values=True, max_num_fields=8)
    except ValueError as exc:
        raise Problem(422, "invalid_query", "查询字段过多。") from exc
    if set(parts) - set(allowed) or any(len(values) != 1 for values in parts.values()):
        raise Problem(422, "invalid_query", "查询字段无效。")
    return {key: values[0] for key, values in parts.items()}


def query_number(value, default):
    if value is None:
        return default
    if not re.fullmatch(r"[0-9]{1,16}", value):
        raise Problem(422, "invalid_query_number", "查询数字无效。")
    return int(value)
