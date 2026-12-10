# 砧隙 · 在线介质核验台

在浏览器抽查封存介质的块摘要，启动逐块全扫，并在服务继续接单时发布或撤回读组策略。前台核验与后台全扫通过实际文件读取工作。三块演示介质由固定配方生成。

## 启动

需要 Python 3.11 或更新版本。依赖 Python 标准库。Linux 提供完整进程观测，macOS 提供除 Linux 内核样本以外的入口。

```bash
python3 -m anvilgap --demo --read-ms 6
```

访问 `http://127.0.0.1:8427`。默认数据目录为 `.anvilgap-state`，可用 `--home` 指向专用目录。首次运行才生成清单和盘面。演示介质约占 69 MiB。容器入口默认只应映射到主机回环地址。

交接班台账默认把可追踪交接记录总量限制在 256 KiB（`--handover-cap-bytes`，默认 262144），`--handover-ttl-seconds` 可设置到期秒数（默认 0 不按时间到期）。详见 [HANDOVER.md](HANDOVER.md)。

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
| `GET handover/usage`、`GET handover/records`、`GET handover/records/{job}` | 交接台账占用、记录列表与单条证据 |
| `GET handover/trace/{job}` | 按原编号说明仍可查（在册窗口/台账）或已到期/淘汰/释放及原因流水 |
| `GET handover/audit` | 留存、到期、容量淘汰、手动释放的可核对审计 |
| `POST handover/cleanup` | 传 `{}`。在线执行到期与容量清理，返回移除明细；不回收运行作业 |
| `POST handover/configure` | 传 `{"cap_bytes":262144,"ttl_seconds":0}`，在线调整并立即收敛 |
| `POST handover/records/{job}/recheck` | 传 `{}`。用同一读语义只读复核异常与取消边界证据 |
| `POST handover/records/{job}/release` | 传 `{}`。手动释放单条台账记录 |

## 运行对照

```bash
python3 -m compileall -q anvilgap examples
python3 examples/observe.py all
python3 examples/compare.py --read-ms 6 --seconds 0.65
python3 examples/handover_drill.py
```

复演各自分配回环端口和临时数据目录。对照主动采集即时核验客户端延迟、各窗全扫推进、策略代次以及同一进程的内核计数。报告区分无全扫、异通道全扫、同通道全扫、热变更期间和撤回后工况。`--raw` 可保留逐请求证据。若在资源紧张的宿主机运行，可以对照 `gate_p95_ms` 与客户端计时。发布刷新已校验的读组取值，已持有旧策略的读组完整推进后再使用新值。

`examples/handover_drill.py` 在隔离临时目录对照跑 60 单（交替全扫白垩盘与燧石盘并夹入取消），验证旧单被 24 单内存窗口挤掉后仍能凭原编号在交接台账复核异常与取消边界，测量持续抽查下交接查询 250 ms 内答复，并演练 256 KiB 容量约束、4 KiB 占满淘汰与 TTL 到期；报告写入 `reports/handover-drill-report.json` 与 `.md`。值守操作、占用检查与失败处置见 [HANDOVER.md](HANDOVER.md)。

自动化测试延后。上述命令通过实际服务入口演练现有契约。
