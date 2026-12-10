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
| `GET coalesce` | 查看同块合并开关、在途飞行与有界的最近合并读组证据 |
| `GET pulse`、`GET process` | 获取服务样本、进程身份和 Linux 计数 |
| `GET events` | 省略参数读最新页。用 `run`、`after`、`limit` 续读 |

即时核验回执在原有字段上新增 `read_scheme`（`coalesced` 同块合并 / `solo` 合并通道中的单请求读组 / `dedicated` 关闭合并后的独立读组）、`read_group`、`group_requests`（共享该读组的回执路数）和 `group_block_reads`（该读组实际介质读块数）。`GET pulse` 新增 `media.block_pulls` 服务端块读取计数与 `coalesce` 合并统计；它与 `/proc/self/io` 的 `syscr`、`read_bytes` 是不同边界。

## 同块并发合并

同一时刻到达、指向同一介质同一连续块区间的即时核验会合并进同一个在途读组（单飞）：第一个请求作为 Leader 经通道门控真正读盘，每个块只拉一次；其余请求挂到同一飞行等待同一份逐块裁决，但每份回执仍有独立 `receipt`、独立耗时与事件配对。读组完成后飞行立即注销，**错开在上一轮完成之后的请求会开启新读组并重新读盘**，不存在跨轮结果缓存。任一成员客户端放弃等待（超时/断连）只结束它自己的等待，不影响共享读组交付给其余客户端。全扫不经过合并器，仍逐片独占通道并独立记录覆盖。

默认开启合并；启动加 `--no-coalesce` 可退回“每个即时请求一个读组”的旧行为，用于同机前后对照。完整工单场景（12 路同查白垩第 11 块的前后差异、混合 10/11/12 块跨热发布、逐条回执核对、取消一路、并行全扫覆盖、一次性盘改内容）由以下脚本实测并硬性断言：

```bash
python3 examples/coalesce_check.py --read-ms 6
python3 examples/coalesce_check.py --save-report /tmp/coalesce-report.json
```

在本机 `--read-ms 6` 的确定性演示盘上，该脚本稳定测得：12 路同查第 11 块时旧方案 12 个读组 / 12 次块读取、整轮墙钟约 88–98 ms、最慢回执约 87–92 ms；合并后 1 个读组 / 1 次块读取、整轮墙钟约 10–16 ms、最慢回执约 7–14 ms，12 份回执全部独立且都看到第 11 块 `mismatch`。混合 10/11/12 各 4 路形成 3 个读组、3 次块读取，热发布事件落在该轮受理—完成窗口内。

## 运行对照

```bash
python3 -m compileall -q anvilgap examples
python3 examples/observe.py all
python3 examples/coalesce_check.py --read-ms 6
python3 examples/compare.py --read-ms 6 --seconds 0.65
```

`coalesce_check.py` 会为每个场景分配独立临时目录与回环端口，顺序完成 A–F 六组核对并在全部断言通过时以退出码 0 结束；`--save-report` 可留存含 12 份逐回执行与事件交叉证据的 JSON。复演各自分配回环端口和临时数据目录。对照主动采集即时核验客户端延迟、各窗全扫推进、策略代次以及同一进程的内核计数。报告区分无全扫、异通道全扫、同通道全扫、热变更期间和撤回后工况。`--raw` 可保留逐请求证据。若在资源紧张的宿主机运行，可以对照 `gate_p95_ms` 与客户端计时。发布刷新已校验的读组取值，已持有旧策略的读组完整推进后再使用新值。

自动化测试延后。上述命令通过实际服务入口演练现有契约。
