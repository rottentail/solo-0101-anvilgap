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
| `POST subscriptions` | 传 `watches`（1–32 个 `{medium, block}`），建立块结论订阅，201 返回当前结论快照与事件游标 |
| `GET subscriptions/{id}` | 查看订阅目标、游标与各块当前处置结论 |
| `GET subscriptions/{id}/events` | 用 `after`、`limit`、`wait`（长等毫秒）续读逐块观察；`run` 不匹配返回 409 |
| `GET subscriptions/{id}/stream` | `text/event-stream` 推送 `snapshot`、`block_observation`、`gap` 帧 |
| `POST subscriptions/{id}/close` | 关闭订阅（`{}`） |
| `GET dispositions` | 用 `keys=chalk:11,flint:191` 或 `medium=chalk` 重新取当前已知结论 |

## 块结论订阅

订阅按 `介质 + 块序号` 过滤，只汇报能改变处置结论的观察，并保留每次读回的
证据（裁决、实得/预期字节、摘要、回执或全扫作业号、见证序号与来源）。每个
被订阅块的结论状态机为：

- `unverified`（尚无结论）：本进程还没有任何针对该块的完成读组；
- `anomaly_mismatch` / `anomaly_short` / `anomaly_unreadable`：最新裁决为
  摘要不符、短读或读取失败；首条观察标记 `first_anomaly`，后续相同结论标记
  `repeat`（重复见证，见证数递增）；
- `ok`（吻合）：最新读回摘要与封存一致；若此前出现过异常，该次观察标记
  `recovered`，即**恢复只在收到确实读回且摘要吻合的证据后报告**，替换盘面
  字节本身不会产生恢复事件。

订阅游标复用运行事件的单进程序号与 256 条保留窗口：游标越过最早保留号时
续读返回 `409 watch_gap`，响应体携带 `oldest`、`head`、`run` 和当前
`snapshot`（证据缺口）；客户端可用 `GET dispositions` 或重建订阅取回当前
已知状态，再以 `head` 为游标继续。推送通道为每连接独立有界邮箱，慢消费者
只丢推送缓冲并收到 `gap` 帧；读路径只做非阻塞投递，订阅者掉线不会使正常
核验（包括短读）失败。新订阅的当前结论直接来自内存结论簿，不重新读盘，
130 次重复抽读负载下从发起订阅到收到快照远低于 300 毫秒。

中文工位右侧“块结论订阅”面板使用同一组接口，预置白垩 #11、燧石末块和
铜纹 #7 的快捷订阅，并在缺口时自动重新同步。

## 运行对照

```bash
python3 -m compileall -q anvilgap examples
python3 examples/observe.py all
python3 examples/subscribe.py            # 订阅证据链：首次异常/130 重复/全扫/短读/未核验/缺口/恢复/300ms
python3 examples/compare.py --read-ms 6 --seconds 0.65
```

`examples/subscribe.py` 在独立临时目录启动两台生产入口：主台以
`--read-ms 6` 走完上述全部场景并做断言（含负载期间三次新订阅计时，上限
300ms）；另一台一次性演示卷上重算并写入白垩第 11 块的正确参考字节，
确认仅替换字节不报告恢复、只有后续吻合读回才发出 `recovered`。脚本退出码
0 即全部契约通过；`--read-ms 0` 可去掉演练等待。

复演各自分配回环端口和临时数据目录。对照主动采集即时核验客户端延迟、各窗全扫推进、策略代次以及同一进程的内核计数。报告区分无全扫、异通道全扫、同通道全扫、热变更期间和撤回后工况。`--raw` 可保留逐请求证据。若在资源紧张的宿主机运行，可以对照 `gate_p95_ms` 与客户端计时。发布刷新已校验的读组取值，已持有旧策略的读组完整推进后再使用新值。

自动化测试延后。上述命令通过实际服务入口演练现有契约。
