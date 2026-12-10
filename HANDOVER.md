# 交接班留存与清理操作说明（砧隙）

本文件面向接班值守人员，说明新增的**交接班留存台账**如何回答每一张全扫单
“为什么仍可查 / 为什么已经到期”，如何检查实际占用、执行清理、核对处理原因，
以及失败时如何处置。功能与既有 HTTP API、中文工位共用同一套接口。

- 代码：`anvilgap/handover.py`（台账、容量与原因、溯源、只读复核、离线 CLI）
- 接线：`anvilgap/service.py`、`anvilgap/api.py`、`anvilgap/sweep.py`
- 工位：页面「交接班留存」面板（`web/handover-view.js` + `web/handover.css`）
- 60 单对照演练：`examples/handover_drill.py`，报告 `reports/handover-drill-report.{json,md}`

## 1. 两层留存，不要混淆

| 层 | 载体 | 范围 | 查法 |
| --- | --- | --- | --- |
| 在册窗口 | 服务进程内存 `SweepDesk.jobs` | 最近 **24 个终态**作业；运行中作业永不参与淘汰 | `GET /anvil/v1/sweeps/{job}` |
| 交接台账 | `<home>/handover.json`（原子替换、后台合并落盘） | 每个终态全扫单的紧凑交接记录，总量受配置字节上限约束 | `GET /anvil/v1/handover/records/{job}`、`trace` |

老的例行全扫把早先异常单挤出 24 单窗口后，只要它已进入交接台账，维护人员仍可凭
**原编号**查到完整结论与少量证据。台账记录分三类，容量压力下按
`routine（普通归档） < cancel_boundary（取消边界） < anomaly（异常追踪）`
的优先级保留，同类按留存时间最久先淘汰。

每条记录包含：原编号、介质与封存身份、终态、核验块数与四类裁决计数、异常块证据
（块号、裁决、声明/实得字节、SHA-256）、策略代次；取消单另存边界块数、边界裁决
计数和**最后一个已完整接手读组**的逐块证据。证据只保存复核所需的最小字段，
单条通常 0.4–1.2 KiB；60 单演练实测台账记录净载荷约 54 KiB。

## 2. 配置：256 KiB 是默认上限

启动参数（默认值即任务要求的 256 KiB）：

```bash
python3 -m anvilgap --demo --read-ms 6 \
  --home /var/lib/anvilgap \
  --handover-cap-bytes 262144 \   # 可追踪交接记录总量上限，默认 262144 = 256 KiB；允许 1024..64 MiB
  --handover-ttl-seconds 0        # 记录到期秒数；0 = 不按墙钟到期（容量清理始终生效）
```

也可以在运行中在线调整并立即执行一次容量/到期收敛（变更与移除都会写审计）：

```bash
curl -s -X POST http://127.0.0.1:8427/anvil/v1/handover/configure \
  -H 'Content-Type: application/json' \
  -d '{"cap_bytes":262144,"ttl_seconds":0}'
```

注意：启动参数是每次进程的配置来源；`configure` 是在线重调，审计与台账文件中会
记录新旧值。清理操作本身**不需要重启进程**。

## 3. 检查实际占用（接班第一件事）

### 3.1 在线接口

```bash
curl -s http://127.0.0.1:8427/anvil/v1/handover/usage | python3 -m json.tool
```

关键字段：

- `cap_bytes`：配置上限（默认 262144）；
- `records_bytes`：台账记录的实际紧凑 JSON 字节数——容量不变量始终为
  `records_bytes <= cap_bytes`（服务在每次留存/清理后强制收敛，演练中并发轮询
  无一次越界）；
- `file_bytes`：`handover.json` 在磁盘上的实际大小（含审计段，通常略大于
  `records_bytes`）；
- `fill_ratio` / `pressure`（`ok` / `tight` ≥80% / `full`）、`free_bytes`；
- `by_class`：三类记录各自的条数与字节；
- `counters`：累计 `retained`、`evicted_capacity`、`expired_ttl`、`released`、
  `compacted`、`persist_failed`；
- `persist_ok` / `persist_error` / `load_error`：落盘与载入健康；
- `audit_entries` / `audit_limit`（审计环形保留 300 条）。

### 3.2 直接看磁盘与离线 CLI（服务未运行时也能用）

```bash
du -b /var/lib/anvilgap/handover.json          # 实际占用字节
python3 -m anvilgap.handover --home /var/lib/anvilgap usage
python3 -m anvilgap.handover --home /var/lib/anvilgap audit --limit 50
python3 -m anvilgap.handover --home /var/lib/anvilgap trace <16位原编号>
```

工位浏览器打开 `http://127.0.0.1:8427/`，「交接班留存」面板有容量条、记录表格、
单编号去向、证据复核按钮和审计流水，每 2 秒自动刷新。

## 4. 凭原编号查清每一单为什么可查或已到期

```bash
curl -s http://127.0.0.1:8427/anvil/v1/handover/trace/<原编号> | python3 -m json.tool
```

响应同时给出两层状态：

- `query_paths`：当前可查路径（`sweeps_roster`、`handover_ledger`）；
- `live`：在册窗口副本（状态、已核验块数；不存在为 `null`）；
- `record`：台账完整记录（在管时）；
- `handover_state`：台账层状态 `retained` / `ttl_expired` / `capacity_evicted` /
  `manual_release` / `never_archived`；
- `disposition`：此刻最直接的去向，取值与含义：

| disposition | 含义与核对方式 |
| --- | --- |
| `handover_retained` | 台账在管；`record.retain_reason` 说明留存原因（异常证据 / 取消边界 / 终态归档） |
| `live_running` | 作业仍在排队/核验/取消中，**清理永不回收**；等终态后自动归档 |
| `live_roster` | 终态但仍在最近 24 单内存窗口，`GET sweeps/{job}` 直接可查；台账层可能已按原因移除，见 `handover_state` 与 `decisions` |
| `ttl_expired` | 超过 `ttl_seconds`，清理时以 `ttl_expired` 原因移除；审计有条目含时间与字节 |
| `capacity_evicted` | 达到容量上限，按优先级与最久未留淘汰；审计含 `reason=capacity_evicted`、`bytes`、`trigger`（admit/cleanup/configure/startup） |
| `manual_release` | 值班用 release 手动释放；审计记录操作 |
| `unknown` | 本进程与台账均无此编号（核对编号是否抄错、是否换过数据目录） |

`decisions` 是该编号的全部审计流水（保留最近 20 条），每条带递增 `seq`、
`at_ms`、动作、原因和计量字节，可与 `GET handover/audit` 及服务 `events` 页的
`handover_retained` / `handover_record_removed` / `handover_cleanup` 事件互相印证。

### 4.1 只读复核证据（不改变任何结论）

```bash
curl -s -X POST http://127.0.0.1:8427/anvil/v1/handover/records/<原编号>/recheck \
  -H 'Content-Type: application/json' -d '{}'
```

服务用**同一套读语义**重新读取记录中的异常块与取消边界末组块，逐块比较裁决、
实得字节和 SHA-256，返回每项 `match` 与总判 `conclusion_unchanged`。该接口只读：
不写台账、不改原裁决、不影响作业。工位上点「复核」按钮等价。

也可以绕开台账直接复核介质结论，例如白垩第 11 块、燧石第 191 块：

```bash
curl -s -X POST http://127.0.0.1:8427/anvil/v1/proofs \
  -H 'Content-Type: application/json' \
  -d '{"medium":"chalk","first":11,"count":1}'
curl -s -X POST http://127.0.0.1:8427/anvil/v1/proofs \
  -H 'Content-Type: application/json' \
  -d '{"medium":"flint","first":191,"count":1}'   # 末块短读 observed_bytes=7680
```

## 5. 清理操作与安全保证

| 操作 | 接口 | 行为 |
| --- | --- | --- |
| 例行清理 | `POST handover/cleanup`，体 `{}` | 先到期收敛（TTL），再容量收敛（按优先级淘汰），写汇总审计，等待落盘后返回 `removed` 明细与前后 usage |
| 单条释放 | `POST handover/records/{job}/release`，体 `{}` | 仅删除该台账记录并记 `manual_release`；不触碰在册作业 |
| 立即落盘 | `POST handover/flush`，体 `{}` | 等待后台写线程把最新台账写入磁盘 |
| 在线调参 | `POST handover/configure` | 改容量/TTL 并立即收敛 |

清理的三条硬保证（演练均有断言）：

1. **不回收运行作业**：清理只遍历 `handover.json` 台账记录；记录只在作业进入终态
   后生成。演练在铜盘守卫作业运行期间连做 4 轮清理与 1 次释放，trace 始终为
   `live_running`，`GET sweeps/{guard}` 全程 200，守卫随后完整完成 768 块全吻合。
2. **不改变已发块结论**：台账证据是终态快照，清理只删记录；清理前后对同一异常单
   recheck 的 `(块, 裁决, 摘要)` 签名逐字节相同。
3. **不要求重启进程**：所有清理/调参都是在线 HTTP 操作；演练主实例 PID 全程不变。
   台账另在服务正常关闭时做最终刷盘，重启后自动载入（演练用同一目录重启新进程，
   65 条记录与选中单溯源全部仍在）。

容量极限的处理原因也是可核对的：若单条记录自身超过剩余容量，台账先压缩其证据
（保留块号/裁决/字节）并记 `capacity_compacted`；仍放不下才移除并记
`capacity_evicted`。任何移除都有审计条目，绝无静默丢失。

## 6. 60 单对照演练（已在隔离 Linux 跑通）

```bash
python3 examples/handover_drill.py
# 约 33 秒；产物：
#   reports/handover-drill-report.json   全量逐单数据与 103 项检查
#   reports/handover-drill-report.md     中文摘要与全部检查结果
```

演练在一次性临时目录中启动真实服务（脚本结束自动清理），内容与本次验收一致：

1. 主实例：`--handover-cap-bytes 262144 --read-ms 1`，策略调为每组 6 块；
   按 1..60 交替全扫 `chalk`（奇数，第 11 块 mismatch）与 `flint`（偶数，第 191
   块 short/7680）；在 #3/#4/#7/#15/#27/#39/#51 夹入运行中取消（边界均为 6 的
   倍数且计数自洽），在 #8/#20/#32/#44/#56 各夹一个排队即取消单（checked=0）；
2. 65 个终态全部入台账（实测净载荷约 54 KiB，远低于 256 KiB）；6 个选中早单
   （#1/#2/#5/#6 异常，#3/#4 取消边界）在 `GET sweeps/{id}` 全部 404
   `unknown_sweep`（已被 24 单窗口挤出），而 `handover/trace` 均为
   `handover_retained`，recheck 全部一致；第 60 单仍在在册窗口；
3. 每轮约 1200 次持续抽查交接查询：p50 ≈ 1.2–1.4 ms、p95 ≈ 3–4 ms、
   p99 ≈ 5–7 ms，留档各轮 max 均在 18 ms 以内（开发期另有一轮出现 92 ms 的单次
   调度尖峰），**每轮均 0 次超过 250 ms**（脚本以 `max ≤ 250 ms` 为硬断言），
   容量轮询 0 越界；逐轮精确数值见 `reports/handover-drill-report.json` 的
   `main.latency`；
4. 运行中清理安全、结论不变、PID 不变；同目录重启后 65 条记录可查、离线 CLI 正常；
5. 容量演练：独立实例 `--handover-cap-bytes 4096` 跑 36 单，产生 26 次
   `capacity_evicted` 审计，`records_bytes` 始终 ≤ 4096（终态 3973），被淘汰
   且挤出窗口的首单 trace 为 `capacity_evicted` 且 sweeps 404；
6. 到期演练：独立实例 `--handover-ttl-seconds 2`，3 单等待 2.6 秒后清理，
   恰有 3 条 `ttl_expired` 移除，trace 的 `handover_state=ttl_expired`；同批单仍在
   24 单内存窗口（`live_roster`，两层独立），新单不受影响。

复现环境为容器内 Linux（aarch64，Python 3.11，10 核）；脚本自带断言与退出码，
换主机后如延迟偶发超过 250 ms，应先查主机负载，再以报告中的 p95/max 与
`examples/compare.py` 口径对照。

## 7. 失败处理与交接班清单

**若 `usage.persist_ok=false`**：台账内存数据与查询仍可用，说明最近一次落盘失败
（常见为磁盘满、目录权限、EIO）。按 `persist_error` 排查 `df -h <home>` 与权限；
恢复空间后调 `POST handover/flush` 或任意一次 `cleanup`，写线程会重试并把
`persist_ok` 恢复为 `true`；服务事件页有 `handover_persist_failed`。

**若 `usage.load_error` 非空**：`handover.json` 曾损坏，服务已把坏文件改名为
`handover.json.corrupt-<毫秒时间戳>` 并以空台账启动，事件为
`handover_ledger_recovered`。可用 `python3 -m json.tool <corrupt文件>` 尝试人工
抢救；抢救出的记录可作为只读核对依据，新全扫终态会自动重建台账。不要在服务运行时
手工改写 `handover.json`（写线程的原子替换会覆盖外部修改）；确需编辑请先停服务
（关闭时会最终刷盘）。

**若某编号 trace=`unknown`**：先确认编号完整（作业号为 16 位十六进制）、`--home`
是否为当值数据目录、该单是否发生在当前台账文件建立之前；运行事件页可用
`run`/`after` 游标核对进程边界（旧进程事件需重新同步）。

**接班五分钟清单**：

1. `GET process` 确认 PID/运行身份与上一班记录一致（未意外重启）；
2. `GET handover/usage`：看 `records_bytes/cap_bytes`、`pressure`、`persist_ok`、
   `load_error`、各类计数；必要时 `du -b handover.json`；
3. `GET handover/records?limit=50` 浏览异常/取消边界单，对在追踪异常单点「复核」
   或调 recheck；
4. `GET handover/audit?limit=50` 看上一班之后的 `capacity_evicted` /
   `ttl_expired` / `manual_release`；若接近上限或 TTL 已到，执行一次
   `POST handover/cleanup` 并核对返回的 `removed` 原因；
5. 需要在新主机/新版本上留档时，运行 `python3 examples/handover_drill.py`，
   保存 `reports/` 下两份报告。

## 8. 接口一览（前缀 `/anvil/v1/`，本机回环、同源 JSON）

| 方法 | 入口 | 说明 |
| --- | --- | --- |
| GET | `handover/usage` | 容量、实际字节、分类计数、压力、落盘状态 |
| GET | `handover/records` | 列表；`medium`、`klass`（anomaly/cancel_boundary/routine）、`limit`（≤100） |
| GET | `handover/records/{job}` | 单条完整记录与证据；已移除返回 404 |
| GET | `handover/trace/{job}` | 两层去向、原因文案、可查路径、该单审计流水 |
| GET | `handover/audit` | 审计页；`after` 游标、`limit`（≤200） |
| POST | `handover/cleanup` | 体 `{}`；到期+容量清理，返回移除明细与前后占用 |
| POST | `handover/configure` | 体 `{"cap_bytes":int,"ttl_seconds":int}` |
| POST | `handover/records/{job}/recheck` | 体 `{}`；只读重算证据并比对 |
| POST | `handover/records/{job}/release` | 体 `{}`；手动释放单条台账记录 |
| POST | `handover/flush` | 体 `{}`；等待台账落盘 |
