export const states = {
  queued: '排队中', running: '核验中', cancelling: '正在取消', cancelled: '已取消',
  complete: '已完成', failed: '执行失败',
};
export const outcomes = { matched: '吻合', mismatch: '摘要不符', short: '短读', unreadable: '读失败' };
export const events = {
  service_started: '进程上线', policy_changed: '方案热变更', proof_started: '即时核验受理',
  proof_finished: '即时核验完成', sweep_queued: '全扫入队', sweep_started: '全扫开始',
  sweep_cancelling: '全扫取消请求', sweep_finished: '全扫结束', slice_started: '读组开始', slice_finished: '读组完成',
  trial_started: '限时试行生效', trial_finished: '限时试行结论',
};
export const trialOutcomes = {
  running: '试行中', passed: '通过', withdrawn: '自动撤回',
  insufficient: '样本不足', superseded: '人工接管',
};
export const rails = { kiln: '窑线', spare: '副线' };
