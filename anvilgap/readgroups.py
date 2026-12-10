from .coalesce import Coalescer
from .rails import Rail
from .verdicts import inspect


class ReadGroups:
    """通道门控 + 盘面读取的装配点。

    所有真正的介质读组都经过 :meth:`execute_group`：在对应通道的
    :class:`Rail` 上排队取得唯一持组权，打开盘面文件并逐块拉取、裁决，
    最后按“实际执行的读组”计量。即时核验的并发同块合并由
    :class:`Coalescer` 在调用本方法之前完成；全扫与关闭合并时的即时核验
    直接走本方法，保持一请求（或一扫片）一读组的原契约。
    """

    def __init__(self, catalog_index, disk_access, samples, coalesce_enabled=True):
        self.rails = {seal.rail: Rail() for seal in catalog_index.media.values()}
        self.disk_access = disk_access
        self.samples = samples
        self.coalesce = Coalescer(self, enabled=coalesce_enabled)

    def execute_group(self, seal, blocks, edition, lane):
        pulled = 0
        with self.rails[seal.rail].access(lane, edition) as waited:
            with self.disk_access.open(seal.path) as descriptor:
                results = []
                for block in blocks:
                    offset, length = seal.geometry.span(block)
                    incoming = self.disk_access.pull(descriptor, offset, length)
                    pulled += 1
                    results.append(inspect(seal, block, incoming))
        self.samples.charge(lane, results, waited)
        return results, waited, {"block_pulls": pulled}

    def read(self, seal, blocks, edition, lane):
        # 全扫切片与合并关闭时的专用读组：返回旧的二元组契约。
        results, waited, _meta = self.execute_group(seal, blocks, edition, lane)
        return results, waited

    def proof_read(self, seal, blocks, edition, receipt):
        return self.coalesce.join(seal, blocks, edition, receipt)

    def media_stats(self):
        stats = self.disk_access.stats()
        stats["coalesce_enabled"] = self.coalesce.enabled
        return stats

    def public(self):
        return {name: rail.public() for name, rail in self.rails.items()}
