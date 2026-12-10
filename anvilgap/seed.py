import hashlib

from .atomicfile import store_json


DEMO = (
    ("copper", "铜纹盘", "kiln", 768, 65536, None, 0),
    ("chalk", "白垩盘", "kiln", 144, 12288, 11, 0),
    ("flint", "燧石盘", "spare", 192, 8192, None, 512),
)
BLOCK_BYTES = 65536


def seed(home):
    catalog = home / "seals.json"
    if catalog.exists():
        return
    media = []
    for name, title, rail, blocks, tail, shifted, missing in DEMO:
        record = {
            "name": name, "title": title, "rail": rail,
            "block_bytes": BLOCK_BYTES, "length": (blocks - 1) * BLOCK_BYTES + tail,
            "digests": [],
        }
        with (home / f"{name}.face").open("wb") as face:
            for block in range(blocks):
                is_tail = block == blocks - 1
                size = tail if is_tail else BLOCK_BYTES
                reference = hashlib.shake_256(f"anvilgap/face/v1/{name}/{block}".encode()).digest(size)
                record["digests"].append(hashlib.sha256(reference).hexdigest())
                if block == shifted:
                    reference = bytes([reference[0] ^ 1]) + reference[1:]
                face.write(reference[: size - missing] if is_tail else reference)
        media.append(record)
    store_json(catalog, {"media": media})
