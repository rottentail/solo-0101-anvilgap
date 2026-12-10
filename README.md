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
| `GET trials`、`GET trials/{id}` | 查看当前试行与有界试行记录（含样本、P95、铜纹推进、理由、恢复/接管代次） |
| `POST trials` | 传 `base`、`limits`、`window_ms`，可选 `min_samples`、`p95_limit_ms`、`copper_min_blocks`、`sample_medium`、`scan_medium` |
| `GET pulse`、`GET process` | 获取服务样本、进程身份和 Linux 计数 |
| `GET events` | 省略参数读最新页。用 `run`、`after`、`limit` 续读 |

## 限时试行

值守台可以对候选读组取值发起一次有界试行。试行启动时候选取值以新方案代次在线安装；只有生效之后、且携带该新代次的即时核验回执与铜纹读组完成事件计入样本，跨过生效时刻的旧请求和旧读组（旧代次）不计入。默认裁决约定为：窗内凑满 12 个完整样本后，回执 P95 超过 120 毫秒，或铜纹盘新代次读组推进不足 24 块，即自动撤回到试行前取值并留下触发理由（`withdrawn`）；两项都满足则 `passed`，候选取值保留；窗长耗尽仍不足 12 个样本为 `insufficient`，同样回退；试行进行中同事经 `policy/install` 另发方案时，旧试行以 `superseded` 结束并记录接管代次。中文工位右侧“限时试行”面板使用同一接口，每秒刷新进度与历史。

值守演练脚本在隔离临时目录以每块 6 毫秒启动真实入口，保持同一 PID 与运行标识：提交一个铜纹盘全扫并连续推进到底，启动两个客户端以闭环节拍持续抽查白垩盘 10–12 连续块（含周期覆盖第 11 块不符点），依次核对通过、P95 撤回、铜纹不足撤回、420 毫秒短窗样本不足和同事人工接管，并独立读盘复核错块摘要。

```bash
python3 examples/trial_drill.py --read-ms 6
```

证据写入 `evidence/trial-drill/`：`trial_records.json`（全部阶段、服务端试行记录、边界归属、连续性标记与核对清单）、`trial_drill_report.md`（中文核对报告）、`client_samples.jsonl`（两个客户端逐请求计时与逐块裁决）。任一硬性核对失败时脚本以非零码退出。

## 运行对照

```bash
python3 -m compileall -q anvilgap examples
python3 examples/observe.py all
python3 examples/trial_drill.py --read-ms 6
python3 examples/compare.py --read-ms 6 --seconds 0.65
```

复演各自分配回环端口和临时数据目录。对照主动采集即时核验客户端延迟、各窗全扫推进、策略代次以及同一进程的内核计数。报告区分无全扫、异通道全扫、同通道全扫、热变更期间和撤回后工况。`--raw` 可保留逐请求证据。若在资源紧张的宿主机运行，可以对照 `gate_p95_ms` 与客户端计时。发布刷新已校验的读组取值，已持有旧策略的读组完整推进后再使用新值。

自动化测试延后。上述命令通过实际服务入口演练现有契约。
