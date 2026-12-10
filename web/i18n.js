export const states = {
  queued: '排队中', running: '核验中', cancelling: '正在取消', cancelled: '已取消',
  complete: '已完成', failed: '执行失败',
};
export const outcomes = { matched: '吻合', mismatch: '摘要不符', short: '短读', unreadable: '读失败' };
export const events = {
  service_started: '进程上线', policy_changed: '方案热变更', proof_started: '即时核验受理',
  proof_finished: '即时核验完成', sweep_queued: '全扫入队', sweep_started: '全扫开始',
  sweep_cancelling: '全扫取消请求', sweep_finished: '全扫结束', slice_started: '读组开始', slice_finished: '读组完成',
};
export const rails = { kiln: '窑线', spare: '副线' };

export const handoverClasses = {
  anomaly: '异常追踪',
  cancel_boundary: '取消边界',
  routine: '普通归档',
};

export const handoverReasons = {
  retain_anomaly: '留存：异常证据',
  retain_cancel_boundary: '留存：取消边界',
  retain_terminal: '留存：终态归档',
  job_still_running: '运行中·在册保护',
  terminal_window: '仍在 24 单窗口',
  handover_retained: '台账在管',
  ttl_expired: '到期清理',
  capacity_evicted: '容量淘汰',
  capacity_compacted: '压缩证据留存',
  manual_release: '手动释放',
  never_seen: '无记录',
  config_changed: '配置变更',
  manual_cleanup: '例行清理',
  ledger_recovered: '台账恢复',
};

export const dispositions = {
  handover_retained: '交接台账可查',
  live_running: '作业运行中',
  live_roster: '内存窗口可查',
  expired_ttl: '已到期',
  capacity_evicted: '已因容量淘汰',
  manual_release: '已手动释放',
  unknown: '编号未知',
};
