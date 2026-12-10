import { get, make, placeholder, table } from './dom.js';
import { rails, states } from './i18n.js';

function instrument(medium, job) {
  const box = make('div', undefined, 'coverage-info');
  const bar = make('div', undefined, 'coverage');
  const progress = make('progress');
  progress.max = medium.blocks;
  progress.value = job?.checked ?? 0;
  progress.setAttribute('aria-label', `${medium.title}覆盖进度`);
  bar.append(progress);
  for (const finding of job?.findings ?? []) {
    const pin = make('span', undefined, 'pin');
    pin.style.left = `${(finding.block + 0.5) / medium.blocks * 100}%`;
    pin.title = `异常块 ${finding.block}`;
    bar.append(pin);
  }
  box.append(bar, make('small', `${job?.checked ?? 0} / ${medium.blocks} 块`));
  return box;
}

export function volumes(catalog, jobs, submit, pulse) {
  get('rail-status').textContent = Object.entries(pulse.rails).map(([rail, value]) => {
    const users = value.waiting_proof + value.waiting_sweep;
    return `${rails[rail] ?? rail} ${users ? `等候 ${users}` : value.active ? '在读' : '空闲'}`;
  }).join(' · ');
  const cards = catalog.media.map((medium) => {
    const job = jobs.find((candidate) => candidate.medium === medium.name);
    const row = make('article', undefined, 'volume');
    const label = make('div');
    label.append(make('h3', medium.title), make('small', `${rails[medium.rail] ?? medium.rail} · ${medium.block_bytes / 1024} KiB / 块`));
    const action = make('button', '加入全扫');
    action.type = 'button';
    action.dataset.actionKey = `submit-${medium.name}`;
    action.addEventListener('click', () => submit(medium.name, action));
    row.append(label, instrument(medium, job), action);
    return row;
  });
  const list = get('volumes');
  list.replaceChildren(...cards);
}

export function sweepTable(jobs, catalog, cancel) {
  const list = get('sweeps');
  get('sweep-count').textContent = `在册 ${jobs.length} 项`;
  const name = Object.fromEntries(catalog.media.map((item) => [item.name, item.title]));
  if (jobs.length === 0) {
    list.replaceChildren(placeholder('尚无全扫作业。'));
    return;
  }
  const rows = jobs.map((job) => {
    const control = make('span', '—', 'quiet');
    if (['queued', 'running'].includes(job.state)) {
      const button = make('button', '取消', 'minor');
      button.type = 'button';
      button.dataset.actionKey = `cancel-${job.job}`;
      button.addEventListener('click', () => cancel(job.job, button));
      control.replaceChildren(button);
    }
    const discrepancies = job.checked - job.outcomes.matched;
    const interval = job.first_edition === job.last_edition ? job.first_edition : `${job.first_edition} → ${job.last_edition}`;
    return [make('code', job.job.slice(0, 8)), name[job.medium], states[job.state], `${job.checked} / ${job.total}`,
      make('span', String(discrepancies), discrepancies ? 'bad' : 'quiet'), interval ?? '—', control];
  });
  list.replaceChildren(table(['作业', '介质', '状态', '已核验', '异常块', '使用代次', '操作'], rows));
}
