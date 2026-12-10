# 砧隙 · 在线介质核验台

在浏览器抽查封存介质的块摘要，启动逐块全扫，并在服务继续接单时发布或撤回读组策略。前台核验与后台全扫通过实际文件读取工作。三块演示介质由固定配方生成。

## 启动

需要 Python 3.11 或更新版本。依赖 Python 标准库。Linux 提供完整进程观测，macOS 提供除 Linux 内核样本以外的入口。

```bash
python3 -m anvilgap --demo --read-ms 6
```

访问 `http://127.0.0.1:8427`。默认数据目录为 `.anvilgap-state`，可用 `--home` 指向专用目录。首次运行才生成清单和盘面。演示介质约占 69 MiB。容器入口默认只应映射到主机回环地址。

```bash
docker build -t anvilgap:local .
docker run --rm -p 127.0.0.1:8427:8427 anvilgap:local
```

指定已有目录时，它应由值守人员提供与盘面对应的 `seals.json`。每条介质包含 `name`、`title`、`rail`、`block_bytes`、`length` 和按块序号排列的 `digests`。数据文件为同目录的 `<name>.face`。块长允许 16、32、64 或 128 KiB，每盘最多 4096 块。运行实例独占该目录。控制面仅为本机值守台开放。

## HTTP 操作

所有接口位于 `/anvil/v1/`。写入型入口接收 JSON。

| 方法与入口 | 使用方式 |
| --- | --- |
| `GET media` | 查盘面、封存摘要身份与通道 |
| `POST proofs` | 传 `medium`、`first`、`count`，获取逐块核验及等待时间；可选 `budget_ms` 给到期预算 |
| `POST sweeps` | 传 `medium`，受理一个全扫 |
| `GET sweeps`、`GET sweeps/{job}` | 查看在册作业、覆盖和异常 |
| `POST sweeps/{job}/cancel` | 传 `{}`。作业保留已经接手的读组结果 |
| `GET policy` | 查看生效代次和保留取值 |
| `POST policy/install` | 传 `base` 和 `limits`，其中含 `slice_blocks` 和 `gap_ms` |
| `POST policy/restore` | 传 `base` 和保留的历史代次 `origin` |
| `GET pulse`、`GET process` | 获取服务样本、进程身份和 Linux 计数 |
| `GET events` | 省略参数读最新页。用 `run`、`after`、`limit` 续读 |

## 运行对照

```bash
python3 -m compileall -q anvilgap examples
python3 examples/observe.py all
python3 examples/compare.py --read-ms 6 --seconds 0.65
python3 examples/budget.py
```

`examples/budget.py` 用每块 6 毫秒的演示盘对白垩盘 10–13 块做三次带 50 毫秒到期预算的对照：空闲通道四块全部判明（第 11 块为摘要不符）、同通道全扫占线下只交付已判明的连续前缀与未判明范围、预算耗尽时连第一块都未判定；另附不带预算仍返回完整结果、等待中跨方案热发布且回执不串块、到期退出后同进程全扫与抽查继续的演练。带预算请求均在 85 毫秒内返回可用回执。

### 到期预算回执

`POST proofs` 可选传 1–10000 的整数 `budget_ms`。服务在受理时刻起算到期点：在通道队列中等到期则不判任何块直接交付；拿到通道后逐块读取，每块开读前检查到期，到期即停止，回执只含已经逐块判明的连续前缀。回执新增 `budget_ms`（不带预算为 `null`）、`timed_out` 与 `pending`（`first` 为首个未判块，`count` 为未判块数，全部判明时为 `{"first": null, "count": 0}`），原有字段保持不变。每个请求的块结论只来自本请求自己的读组，回执号互不相同。

复演各自分配回环端口和临时数据目录。对照主动采集即时核验客户端延迟、各窗全扫推进、策略代次以及同一进程的内核计数。报告区分无全扫、异通道全扫、同通道全扫、热变更期间和撤回后工况。`--raw` 可保留逐请求证据。若在资源紧张的宿主机运行，可以对照 `gate_p95_ms` 与客户端计时。发布刷新已校验的读组取值，已持有旧策略的读组完整推进后再使用新值。

自动化测试延后。上述命令通过实际服务入口演练现有契约。
