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

## 运行对照

```bash
python3 -m compileall -q anvilgap examples
python3 examples/observe.py all
python3 examples/compare.py --read-ms 6 --seconds 0.65
```

复演各自分配回环端口和临时数据目录。对照主动采集即时核验客户端延迟、各窗全扫推进、策略代次以及同一进程的内核计数。报告区分无全扫、异通道全扫、同通道全扫、热变更期间和撤回后工况。`--raw` 可保留逐请求证据。若在资源紧张的宿主机运行，可以对照 `gate_p95_ms` 与客户端计时。发布刷新已校验的读组取值，已持有旧策略的读组完整推进后再使用新值。

自动化测试延后。上述命令通过实际服务入口演练现有契约。

同通道排队改善的完整任务复演：

```bash
python3 examples/queue_drill.py --read-ms 6 --report /tmp/r006-report.json
```

该脚本在隔离临时目录启动 `--demo --read-ms 6` 生产入口，先提交铜纹盘（768 块），确认 `kiln` 通道在读后提交白垩盘（144 块，第 11 块不符），同时两个客户端以 50ms 节奏抽查白垩 10–12 块。它逐项硬性核对：白垩第 11 块的作业异常证据在进队后 600ms 内出现（实测约 250–280ms）、窗口期铜纹覆盖至少推进一个读组；运行中发布 `slice_blocks=3, gap_ms=5` 新代次后，热稳态抽查客户端 P95 不超过 150ms（实测约 68–70ms，默认 16 块大组前缀约 156–183ms 作为改善前对照）；同一 pid/run 下两个作业的覆盖代次账与 `slice_started/finished` 事件逐代相符；随后分别演练“先取消长扫铜纹、白垩跑完 144 块”和“先取消短扫白垩、铜纹继续推进”两种顺序，断言退出方终态前缀冻结、存活方覆盖只增不丢、读组区间连续无重复，且铜纹零不符、白垩仅第 11 块一处不符，进度互不串混。全部 51 项核对通过时退出码为 0。

调度语义：扫描台不再让一个长作业独占整个全局 worker；同通道后到作业在下一读组边界加入同一轮次并按读组粒度轮转，新接纳作业的第一转优先以尽快给出早期异常证据，不同通道仍维持全局准入边界。通道门控本身仍是每通道一个读组、按到达 FIFO；每个读组在派发时快照方案代次，在途旧组完整完成后才采用新值。
