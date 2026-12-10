# 砧隙交接班留存 · 60 单对照演练报告

- 生成时间：2026-12-10T10:10:36+0000
- 环境：Linux-7.2.12-orbstack-00394-gbecdd6130068-aarch64-with-glibc2.36 / Python 3.11.2 / 10 核
- 配置：60 单（奇数 chalk 白垩、偶数 flint 燧石），读组 6 块，read-ms=1，台账上限 256 KiB，查询 SLA 250 ms
- 总体结论：**全部通过**（103/103 项检查）

## 选中单凭原编号复核

| 序号 | 介质 | 原编号 | 异常/边界 | 复核 |
| --- | --- | --- | --- | --- |
| #1 | chalk | `927524b1f4884f0c` | 块 11 mismatch（65536 B） | 一致 |
| #2 | flint | `a99205666d654bca` | 块 191 short（7680 B） | 一致 |
| #5 | chalk | `c50fcd7202c544fe` | 块 11 mismatch（65536 B） | 一致 |
| #6 | flint | `9c97e3bd06564d32` | 块 191 short（7680 B） | 一致 |
| #3 | chalk | `bcebde890f284563` | 取消边界 checked=18，末组块 [12, 13, 14, 15, 16, 17] | 一致 |
| #4 | flint | `9c02bf35bb2240b9` | 取消边界 checked=12，末组块 [6, 7, 8, 9, 10, 11] | 一致 |

## 持续抽查查询延迟（handover 只读接口）

样本 1212 次，错误 0；p50=1.268 ms，p95=3.146 ms，p99=5.154 ms，max=10.172 ms；超过 250 ms：0 次；容量轮询越界 0 次。

主实例终态台账占用 53870 / 262144 字节；PID 31064→31064（未重启）；守卫铜盘作业 4b06fdbf 清理后 complete 768 块全吻合。

## 跨进程重启留存

同目录新进程 PID 34776 载入 65 条记录，磁盘文件 64826 B，选中单去向 handover_retained；离线 CLI 可用。

## 容量占满演练（4 KiB 上限，36 单）

容量淘汰 26 次，终态 3973/4096 字节；首单 trace=capacity_evicted。
示例淘汰审计：seq=8 job=`f9e26f5a94cd4a7f` reason=capacity_evicted bytes=694 trigger=admit。

## 到期演练（TTL 2 秒）

清理移除 3 条 ttl_expired 记录；台账层去向 ['ttl_expired', 'ttl_expired', 'ttl_expired']；同批作业内存窗口状态 ['complete', 'complete', 'complete']（两层独立）；新作业保留正常。

## 全部检查项

| 检查 | 结果 | 详情 |
| --- | --- | --- |
| 第01单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第02单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第03单 chalk 运行中取消边界 | PASS | checked=18 target=12 outcomes={'matched': 17, 'mismatch': 1, 'short': 0, 'unreadable': 0} |
| 第04单 flint 运行中取消边界 | PASS | checked=12 target=6 outcomes={'matched': 12, 'mismatch': 0, 'short': 0, 'unreadable': 0} |
| 第05单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第06单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第07单 chalk 运行中取消边界 | PASS | checked=12 target=6 outcomes={'matched': 11, 'mismatch': 1, 'short': 0, 'unreadable': 0} |
| 第08单夹入排队取消（原编号 b37ab14f） | PASS | state=cancelled checked=0 |
| 第08单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第09单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第10单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第11单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第12单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第13单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第14单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第15单 chalk 运行中取消边界 | PASS | checked=18 target=12 outcomes={'matched': 17, 'mismatch': 1, 'short': 0, 'unreadable': 0} |
| 第16单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第17单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第18单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第19单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第20单夹入排队取消（原编号 70badf1c） | PASS | state=cancelled checked=0 |
| 第20单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第21单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第22单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第23单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第24单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第25单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第26单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第27单 chalk 运行中取消边界 | PASS | checked=12 target=6 outcomes={'matched': 11, 'mismatch': 1, 'short': 0, 'unreadable': 0} |
| 第28单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第29单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第30单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第31单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第32单夹入排队取消（原编号 0e8846bb） | PASS | state=cancelled checked=0 |
| 第32单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第33单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第34单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第35单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第36单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第37单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第38单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第39单 chalk 运行中取消边界 | PASS | checked=18 target=12 outcomes={'matched': 17, 'mismatch': 1, 'short': 0, 'unreadable': 0} |
| 第40单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第41单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第42单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第43单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第44单夹入排队取消（原编号 ab8b09c9） | PASS | state=cancelled checked=0 |
| 第44单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第45单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第46单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第47单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第48单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第49单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第50单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第51单 chalk 运行中取消边界 | PASS | checked=12 target=6 outcomes={'matched': 11, 'mismatch': 1, 'short': 0, 'unreadable': 0} |
| 第52单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第53单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第54单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第55单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第56单夹入排队取消（原编号 e9c0fe4f） | PASS | state=cancelled checked=0 |
| 第56单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第57单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第58单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 第59单 白垩全扫异常块 11 | PASS | outcomes={'matched': 143, 'mismatch': 1, 'short': 0, 'unreadable': 0} blocks=[11] |
| 第60单 燧石全扫末块短读 191/7680 | PASS | outcomes={'matched': 191, 'mismatch': 0, 'short': 1, 'unreadable': 0} blocks=[191] |
| 65 个终态单全部沉淀交接记录 | PASS | records=65 cap=262144 bytes=54028 |
| 台账同步落盘 | PASS | file_bytes=63931 |
| 选中单 #1 已被挤出在册窗口 | PASS | sweeps/927524b1 -> 404 unknown_sweep |
| 选中单 #2 已被挤出在册窗口 | PASS | sweeps/a9920566 -> 404 unknown_sweep |
| 选中单 #5 已被挤出在册窗口 | PASS | sweeps/c50fcd72 -> 404 unknown_sweep |
| 选中单 #6 已被挤出在册窗口 | PASS | sweeps/9c97e3bd -> 404 unknown_sweep |
| 选中单 #3 已被挤出在册窗口 | PASS | sweeps/bcebde89 -> 404 unknown_sweep |
| 选中单 #4 已被挤出在册窗口 | PASS | sweeps/9c02bf35 -> 404 unknown_sweep |
| 最新第 60 单仍在在册列表可查 | PASS | 10b2d17f state=complete |
| 异常选中单 #1（chalk 块11）凭原编号复核一致 | PASS | disposition=handover_retained recheck=True live=mismatch/65536 |
| 异常选中单 #2（flint 块191）凭原编号复核一致 | PASS | disposition=handover_retained recheck=True live=short/7680 |
| 异常选中单 #5（chalk 块11）凭原编号复核一致 | PASS | disposition=handover_retained recheck=True live=mismatch/65536 |
| 异常选中单 #6（flint 块191）凭原编号复核一致 | PASS | disposition=handover_retained recheck=True live=short/7680 |
| 取消边界选中单 #3（chalk checked=18）凭原编号复核 | PASS | boundary_blocks=6 invariant=True |
| 取消边界选中单 #4（flint checked=12）凭原编号复核 | PASS | boundary_blocks=6 invariant=True |
| 安全演练守卫作业已进入运行 | PASS | guard=4b06fdbf checked=4 |
| 手动释放一个排队取消台账记录 | PASS | usage records=64 |
| 被释放单的台账层给出 manual_release 原因，内存窗口副本不受影响 | PASS | disposition=live_roster handover_state=manual_release roster_state=cancelled |
| 清理第 1 轮期间守卫作业仍在册运行 | PASS | sweep_state=running trace=live_running cleanup_removed=0 |
| 清理第 2 轮期间守卫作业仍在册运行 | PASS | sweep_state=running trace=live_running cleanup_removed=0 |
| 清理第 3 轮期间守卫作业仍在册运行 | PASS | sweep_state=running trace=live_running cleanup_removed=0 |
| 清理第 4 轮期间守卫作业仍在册运行 | PASS | sweep_state=running trace=live_running cleanup_removed=0 |
| 守卫作业清理后完整完成且 768 块全部吻合（已发结论未受影响） | PASS | state=complete outcomes={'matched': 768, 'mismatch': 0, 'short': 0, 'unreadable': 0} |
| 清理前后异常块结论逐字节不变 | PASS | [(11, 'mismatch', '09ed95d3e04f844faeb1efa23651c5d7dafacaf15c683057b6f8f7239869d449')] |
| 主实例台账始终不超过 256 KiB 配置 | PASS | records_bytes=53870 cap=262144 |
| 全程未重启服务进程（PID 不变） | PASS | pid 31064 -> 31064 |
| 持续抽查交接查询 P95 与最大值均在 250ms 内 | PASS | samples=1212 p50=1.268 p95=3.146 p99=5.154 max=10.172 errors=0 |
| 持续抽查期间容量不变量无越界 | PASS | max_bytes=54028 |
| 同目录重启新进程后台账留存可查（交接班跨进程） | PASS | records=65 trace=handover_retained pid=34776 |
| 离线 CLI 可检查实际占用 | PASS | {
  "available": true,
  "path": "/tmp/anvilgap-volume-txgwnfct/handover.json",
  "file_bytes": 64826,
  "cap_bytes": 262144,
  "records_bytes": 53870,
  "records": 65,
  "ttl_seconds": 0,
  "seq": 72 |
| usage 报告的 file_bytes 与磁盘文件一致 | PASS | api=64826 stat=64826 |
| 4 KiB 小上限下 36 单持续写入，records_bytes 始终不超过配置 | PASS | final_bytes=3973 cap=4096 polls_over=0 |
| 容量占满时产生可核对的 capacity_evicted 审计原因 | PASS | evictions=26 example={"seq": 8, "at_ms": 1796897465567, "action": "evict", "job": "f9e26f5a94cd4a7f", "reason": "capacity_evicted", "medium": "chalk", "klass": "anomaly", "bytes": 694, "trigger": "admit"} |
| 被容量淘汰且挤出内存窗口的早期单可经 trace 查到淘汰原因 | PASS | first=f9e26f5a disposition=capacity_evicted handover_state=capacity_evicted roster=unknown_sweep |
| 容量演练期间交接查询仍在 250ms 内 | PASS | p95=1.73 max=2.675 samples=31 |
| TTL 2 秒到期后清理给出 ttl_expired 原因并移除 3 条台账记录 | PASS | before=['handover_retained', 'handover_retained', 'handover_retained'] expired=3 handover_state=['ttl_expired', 'ttl_expired', 'ttl_expired'] |
| 到期只清理交接台账，内存在册窗口中的同批作业仍可查（两层独立） | PASS | roster_states=['complete', 'complete', 'complete'] dispositions=['live_roster', 'live_roster', 'live_roster'] |
| 到期后新作业不受影响，再次清理无到期误删 | PASS | new=5d94f036 disposition=handover_retained |
