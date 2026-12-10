import { get, make, placeholder, table } from './dom.js';

export const trialStates = {
  running: '试行中', passed: '通过', withdrawn: '已撤回',
  insufficient: '样本不足', superseded: '人工接管',
};

const outcomeClass = {
  passed: 'good', withdrawn: 'bad', insufficient: 'watching', superseded: 'watching',
};

function metric(label, value, cls) {
  const box = make('div', undefined, 'trial-metric');
  box.append(make('small', label));
  const strong = make('strong', value);
  if (cls) strong.className = cls;
  box.append(strong);
  return box;
}

function activeCard(trial) {
  const card = make('div', undefined, 'trial-card');
  const head = make('div', undefined, 'trial-card-head');
  const badge = make('span', trialStates[trial.status] ?? trial.status,
    `trial-badge ${outcomeClass[trial.status] ?? ''}`);
  head.append(make('code', trial.id.slice(0, 14)), badge,
    make('small', `候选代次 #${trial.trial_edition} · 基准 #${trial.base_edition}`));
  card.append(head);

  const progress = make('progress');
  progress.max = trial.thresholds.min_samples;
  progress.value = Math.min(trial.sample_count, trial.thresholds.min_samples);
  progress.setAttribute('aria-label', '新代次完整样本进度');
  card.append(progress);

  const metrics = make('div', undefined, 'trial-metrics');
  metrics.append(
    metric('完整样本', `${trial.sample_count}/${trial.thresholds.min_samples}`),
    metric('回执 P95 ms', trial.p95_ms === null ? '—' : String(trial.p95_ms),
      trial.p95_ms !== null && trial.p95_ms > trial.thresholds.p95_limit_ms ? 'bad' : 'good'),
    metric('铜纹推进 块', String(trial.copper_blocks),
      trial.copper_blocks < trial.thresholds.copper_min_blocks ? 'bad' : 'good'),
    metric('生效→结论 ms', trial.decision_latency_ms === null ? '—' : String(trial.decision_latency_ms)),
  );
  card.append(metrics);
  if (trial.reason) card.append(make('p', trial.reason, 'trial-reason'));
  return card;
}

function historyTable(trials) {
  const rows = trials.slice(0, 8).map((trial) => [
    make('code', trial.id.slice(0, 10)),
    make('span', trialStates[trial.status] ?? trial.status, outcomeClass[trial.status]),
    trial.decision_latency_ms === null ? '—' : `${trial.decision_latency_ms}`,
    String(trial.sample_count),
    trial.p95_ms === null ? '—' : String(trial.p95_ms),
    String(trial.copper_blocks),
    trial.restored_edition === null ? '—' : `#${trial.restored_edition}`,
  ]);
  return table(['试行', '结论', '耗时 ms', '样本', 'P95', '铜块', '恢复代次'], rows);
}

export function renderTrials(view) {
  const state = get('trial-state');
  const statusBox = get('trial-status');
  const historyBox = get('trial-history');
  const trials = view?.trials ?? [];
  const active = view?.active ?? null;
  get('trial-form').querySelector('button').disabled = false;
  if (active) {
    state.textContent = `进行中 ${active.id.slice(0, 10)}`;
    statusBox.replaceChildren(activeCard(active));
  } else {
    const latest = trials[0] ?? null;
    state.textContent = latest ? `最近：${trialStates[latest.status] ?? latest.status}` : '无试行';
    if (latest) {
      statusBox.replaceChildren(activeCard(latest));
    } else {
      statusBox.replaceChildren(placeholder('尚未启动试行。'));
    }
  }
  if (trials.length === 0) {
    historyBox.replaceChildren();
    return;
  }
  historyBox.replaceChildren(make('p', '试行记录（有界保留）', 'quiet trial-history-title'),
    historyTable(trials));
}
