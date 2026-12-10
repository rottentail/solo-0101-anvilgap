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
| `POST proofs` | 传 `medium`、`first`、`count`，获取逐块核验及等待时间 |
| `POST sweeps` | 传 `medium`，受理一个全扫 |
| `GET sweeps`、`GET sweeps/{job}` | 查看在册作业、覆盖和异常 |
| `POST sweeps/{job}/cancel` | 传 `{}`。作业保留已经接手的读组结果 |
| `GET policy` | 查看生效代次和保留取值 |
| `POST policy/install` | 传 `base` 和 `limits`，其中含 `slice_blocks` 和 `gap_ms` |
| `POST policy/restore` | 传 `base` 和保留的历史代次 `origin` |
| `GET pulse`、`GET process` | 获取服务样本、进程身份和 Linux 计数 |
| `GET events` | 省略参数读最新页。用 `run`、`after`、`limit` 续读 |
| `POST handoffs` | 传 `{}` 或 `after` 事件游标，打开一个观察窗 |
| `POST handoffs/{id}/close` | 传 `{}`。关闭窗口并把交接证据落盘 |
| `GET handoffs`、`GET handoffs/{id}` | 列出已存交接、读取单份交接文件 |

## 交接导出

开窗后服务照常接单；关窗把窗口期间的事件、即时回执逐块证据、全扫读组与热发布固化为 `handoffs/<编号>.json`（原子写入，最多同时 8 个开窗，保留最近 16 份，进程重开后仍可读取）。文件记录进程身份、观察起止、事件序号范围与缺失情况；`after` 游标越过保留边界时如实标注缺口而不是拒绝。窗内开始、关窗时未完成的请求与读组单独列出，复核时不得计入成功样本。单份文件不超过 128 KiB，超出时按既定阶梯省略细节并标注 `detail_dropped`；关窗即可取件。

## 运行对照

```bash
python3 -m compileall -q anvilgap examples
python3 examples/observe.py all
python3 examples/compare.py --read-ms 6 --seconds 0.65
python3 examples/handoff.py run --read-ms 6
python3 examples/handoff.py review handoff-out/normal.json
```

复演各自分配回环端口和临时数据目录。对照主动采集即时核验客户端延迟、各窗全扫推进、策略代次以及同一进程的内核计数。报告区分无全扫、异通道全扫、同通道全扫、热变更期间和撤回后工况。`--raw` 可保留逐请求证据。若在资源紧张的宿主机运行，可以对照 `gate_p95_ms` 与客户端计时。发布刷新已校验的读组取值，已持有旧策略的读组完整推进后再使用新值。

`examples/handoff.py run` 让两路短读与铜纹盘全扫同通道重叠一秒并在中间热发布，先后导出正常交接与事件游标掉队后的交接两份文件；`review` 子命令离线重算窗内即时核验 P95、全扫推进量，并指出哪次热发布与等待重叠。

自动化测试延后。上述命令通过实际服务入口演练现有契约。
