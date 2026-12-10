import { api } from './client.js';
import { get, make } from './dom.js';
import { volumes, sweepTable } from './coverage-view.js';
import { refreshEvents } from './event-view.js';
import { activeNumber, editedBase, resetEdit, showPolicy } from './policy-view.js';
import { renderReceipt } from './receipt-view.js';
import { renderTrials } from './trial-view.js';

let catalog;
let refreshing = false;
let mutating = false;
let viewSignature;

function notice(message, failure = false) {
  const area = get('notice');
  area.hidden = !message;
  area.classList.toggle('bad', failure);
  area.textContent = message;
}

function setupMedia(newCatalog) {
  if (catalog?.run === newCatalog.run) return;
  catalog = newCatalog;
  const select = get('medium');
  select.replaceChildren(...catalog.media.map((item) => {
    const option = make('option', item.title);
    option.value = item.name;
    return option;
  }));
  get('proof-form').querySelector('button').disabled = false;
}

async function refresh() {
  if (refreshing || mutating) return;
  refreshing = true;
  try {
    const [pulse, process, policy, sweeps, trials] = await Promise.all([
      api('pulse'), api('process'), api('policy'), api('sweeps'), api('trials'),
    ]);
    if (catalog?.run !== pulse.run) setupMedia(await api('media'));
    get('service-lamp').classList.add('online');
    get('instance').textContent = `在线 · 进程 ${process.pid} · ${process.run.slice(0, 6)}`;
    get('tail').textContent = pulse.proof_latency.p95_ms === null ? '—' : `${pulse.proof_latency.p95_ms} 毫秒`;
    get('samples').textContent = `${pulse.proof_latency.samples} 个已完成样本`;
    get('scanned').textContent = String(pulse.totals.sweep_blocks ?? 0);
    get('rss').textContent = process.available ? `${(process.status.rss_kib / 1024).toFixed(1)} MiB` : '—';
    get('proc-source').textContent = process.available ? 'Linux 进程观测' : '当前环境未提供内核样本';
    const signature = JSON.stringify([catalog.run, pulse.rails, sweeps.jobs]);
    if (signature !== viewSignature) {
      const focused = document.activeElement?.dataset.actionKey;
      volumes(catalog, sweeps.jobs, submit, pulse);
      sweepTable(sweeps.jobs, catalog, cancel);
      if (focused) document.querySelector(`[data-action-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
      viewSignature = signature;
    }
    showPolicy(policy);
    renderTrials(trials);
    await refreshEvents();
  } catch (error) {
    get('service-lamp').classList.remove('online');
    get('instance').textContent = '连接中断';
    notice(error.message, true);
  } finally {
    refreshing = false;
  }
}

async function action(button, operation) {
  if (mutating) return;
  mutating = true;
  button.disabled = true;
  try {
    notice(await operation());
  } catch (error) {
    notice(error.message, true);
  } finally {
    mutating = false;
    button.disabled = false;
    await refresh();
  }
}

function submit(medium, button) {
  return action(button, async () => {
    const job = await api('sweeps', { medium });
    return `已接收全扫 ${job.job.slice(0, 8)}。`;
  });
}

function cancel(number, button) {
  return action(button, async () => {
    await api(`sweeps/${number}/cancel`, {});
    return '已确认取消请求。已核验块仍保留在作业中。';
  });
}

get('proof-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const data = new FormData(event.target);
  action(event.submitter, async () => {
    const result = await api('proofs', { medium: data.get('medium'), first: Number(data.get('first')), count: Number(data.get('count')) });
    renderReceipt(result);
    return '即时核验完成。';
  });
});

get('policy-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const data = new FormData(event.target);
  action(event.submitter, async () => {
    const edition = await api('policy/install', {
      base: editedBase(), limits: { slice_blocks: Number(data.get('slice')), gap_ms: Number(data.get('gap')) },
    });
    resetEdit();
    return `方案 #${edition.number} 已发布。`;
  });
});

get('restore-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const origin = Number(get('origin').value);
  action(event.submitter, async () => {
    const edition = await api('policy/restore', { base: activeNumber(), origin });
    resetEdit();
    return `方案 #${edition.number} 已应用代次 #${origin} 的取值。`;
  });
});

get('trial-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const data = new FormData(event.target);
  action(event.submitter, async () => {
    const trial = await api('trials', {
      base: activeNumber(),
      limits: { slice_blocks: Number(data.get('slice')), gap_ms: Number(data.get('gap')) },
      min_samples: Number(data.get('min')),
      window_ms: Number(data.get('window')),
    });
    return `限时试行 ${trial.id.slice(0, 10)} 已生效：候选代次 #${trial.trial_edition}，`
      + `满 ${trial.thresholds.min_samples} 样本后按 P95/${trial.thresholds.copper_min_blocks} 块规则裁决。`;
  });
});

refresh();
setInterval(refresh, 1000);
