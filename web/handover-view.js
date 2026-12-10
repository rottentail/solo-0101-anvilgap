import { api } from './client.js';
import { get, make, placeholder, table } from './dom.js';
import { dispositions, handoverClasses, handoverReasons, states } from './i18n.js';

let selectedJob = null;
let detailSeq = 0;
let noticeTimer = null;

function notice(message, bad = false) {
  const area = get('handover-notice');
  area.hidden = false;
  area.textContent = message;
  area.classList.toggle('bad', bad);
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { area.hidden = true; }, 6000);
}

function ageText(ms) {
  if (ms === null || ms === undefined) return '—';
  const seconds = Math.max(0, Math.round(ms / 1000));
  if (seconds < 60) return `${seconds} 秒前`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} 分钟前`;
  return `${Math.round(minutes / 60)} 小时前`;
}

function expiryText(record) {
  if (!record.expires_ms) return '不过期';
  const left = record.expires_ms - Date.now();
  return left > 0 ? `${Math.ceil(left / 1000)} 秒后到期` : '已到期（待清理）';
}

function shortDigest(value) {
  return value ? `${value.slice(0, 10)}…${value.slice(-6)}` : '—';
}

function renderUsage(usage) {
  const percent = Math.min(100, usage.fill_ratio * 100);
  const fill = get('handover-meter-fill');
  fill.style.width = `${percent.toFixed(2)}%`;
  fill.className = `meter-fill ${usage.pressure}`;
  get('handover-meter').setAttribute('aria-valuenow', String(Math.round(percent)));
  get('handover-usage-text').textContent =
    `${(usage.records_bytes / 1024).toFixed(1)} / ${(usage.cap_bytes / 1024).toFixed(0)} KiB · ${usage.records} 单可追踪`;
  const persist = usage.persist_ok ? '落盘正常' : `落盘异常：${usage.persist_error ?? '未知'}`;
  const recovered = usage.load_error ? `；载入时恢复：${usage.load_error}` : '';
  get('handover-usage-meta').textContent =
    `磁盘文件 ${usage.file_bytes ?? '—'} B · 审计 ${usage.audit_entries}/${usage.audit_limit} · ${persist} · `
    + `到期策略 ${usage.ttl_seconds > 0 ? `${usage.ttl_seconds} 秒` : '不按时间'}${recovered}`;
  const pressureText = usage.pressure === 'full' ? '容量已满' : usage.pressure === 'tight' ? '占用偏紧' : '容量正常';
  get('handover-count').textContent = `${percent.toFixed(1)}% · ${pressureText}`;
}

function renderRecords(page) {
  const list = get('handover-records');
  if (!page.records.length) {
    list.replaceChildren(placeholder('尚无交接记录；全扫作业终态后会自动沉淀。'));
    return;
  }
  const rows = page.records.map((record) => {
    const code = make('button', record.job.slice(0, 8), 'job-link');
    code.type = 'button';
    code.dataset.job = record.job;
    code.dataset.action = 'trace';
    code.title = `查看 ${record.job} 的去向与原因`;
    if (record.job === selectedJob) code.classList.add('selected');
    const anomaly = record.anomaly_blocks
      ? make('span', String(record.anomaly_blocks), 'bad')
      : make('span', '0', 'quiet');
    const action = make('span');
    const recheck = make('button', '复核', 'minor');
    recheck.type = 'button';
    recheck.dataset.job = record.job;
    recheck.dataset.action = 'recheck';
    action.append(recheck);
    const reason = handoverReasons[record.retain_reason] ?? record.retain_reason;
    return [
      code,
      record.medium,
      handoverClasses[record.klass] ?? record.klass,
      states[record.state] ?? record.state,
      `${record.checked}/${record.total}`,
      anomaly,
      make('span', reason, 'quiet'),
      make('span', `${ageText(Date.now() - record.retained_ms)} · ${expiryText(record)}`, 'quiet'),
      action,
    ];
  });
  list.replaceChildren(table(['原编号', '介质', '类别', '终态', '核验', '异常', '留存原因', '留存/到期', '操作'], rows));
}

function evidenceTable(title, items) {
  const box = make('div', undefined, 'evidence-block');
  box.append(make('p', title, 'evidence-title'));
  if (!items.length) {
    box.append(make('p', '无', 'quiet'));
    return box;
  }
  const rows = items.map((item) => [
    `#${item.block}`,
    item.outcome,
    `${item.observed_bytes} B`,
    shortDigest(item.observed),
    make('span', item.match === undefined ? '' : (item.match ? '一致' : '不一致'),
      item.match === undefined ? 'quiet' : item.match ? 'good' : 'bad'),
  ]);
  box.append(table(['块', '裁决', '实得', '观测摘要', '复核'], rows));
  return box;
}

function renderTrace(trace) {
  const area = get('handover-detail');
  const token = ++detailSeq;
  area.replaceChildren();
  const head = make('div', undefined, 'trace-head');
  const title = make('code', trace.job);
  const badge = make('span', dispositions[trace.disposition] ?? trace.disposition,
    `disposition disposition-${trace.disposition}`);
  head.append(title, badge);
  area.append(head);
  area.append(make('p', trace.reason_text ?? trace.reason, 'trace-reason'));
  if (trace.query_paths?.length) {
    area.append(make('p', `可查路径：${trace.query_paths.map((path) => path === 'sweeps_roster' ? '在册作业接口' : '交接台账').join('、')}`, 'quiet'));
  }
  if (trace.live) {
    area.append(make('p', `在册副本：${states[trace.live.state] ?? trace.live.state} · 已核验 ${trace.live.checked}/${trace.live.total}`, 'quiet'));
  }

  const record = trace.record;
  if (record) {
    const meta = make('dl', undefined, 'trace-meta');
    const entries = [
      ['介质', record.medium],
      ['封存身份', shortDigest(record.seal) + '…'],
      ['交接类别', handoverClasses[record.klass] ?? record.klass],
      ['覆盖计数', JSON.stringify(record.outcomes)],
      ['策略代次', `${record.first_edition} → ${record.last_edition}`],
      ['留存原因', handoverReasons[record.retain_reason] ?? record.retain_reason],
      ['证据压缩', record.compacted ? '是（容量保护）' : '否'],
    ];
    for (const [key, value] of entries) {
      const dt = make('dt', key);
      const dd = make('dd', String(value));
      meta.append(dt, dd);
    }
    area.append(meta);
    area.append(evidenceTable(`异常证据（${record.findings.length} 条）`, record.findings.map((item) => ({ ...item }))));
    if (record.boundary) {
      const boundary = record.boundary;
      area.append(make('p',
        `取消边界：已接手到第 ${boundary.checked}/${boundary.total} 块；末读组块 ${boundary.last_group.map((item) => item.block).join('、') || '（空）'}`,
        'trace-reason'));
      area.append(evidenceTable('取消边界末读组证据', boundary.last_group));
    }
    const actions = make('div', undefined, 'trace-actions');
    const recheckButton = make('button', '凭原编号重新复核证据', 'affirm minor');
    recheckButton.type = 'button';
    recheckButton.dataset.action = 'recheck-detail';
    recheckButton.dataset.job = trace.job;
    const releaseButton = make('button', '释放此台账记录', 'minor danger-button');
    releaseButton.type = 'button';
    releaseButton.dataset.action = 'release';
    releaseButton.dataset.job = trace.job;
    actions.append(recheckButton, releaseButton);
    area.append(actions);
  }

  if (trace.decisions?.length) {
    const trail = make('details', undefined, 'decision-trail');
    trail.open = false;
    trail.append(make('summary', `处理原因流水（${trace.decisions.length} 条）`));
    const rows = trace.decisions.slice().reverse().map((entry) => [
      `#${entry.seq}`,
      new Date(entry.at_ms).toLocaleTimeString('zh-CN', { hour12: false }),
      entry.action,
      handoverReasons[entry.reason] ?? entry.reason ?? '—',
      entry.bytes ? `${entry.bytes} B` : (entry.removed !== undefined ? `移除 ${entry.removed}` : '—'),
    ]);
    trail.append(table(['序号', '时间', '动作', '原因', '计量'], rows));
    area.append(trail);
  }
  return token;
}

async function showTrace(job) {
  selectedJob = job;
  try {
    const trace = await api(`handover/trace/${job}`);
    renderTrace(trace);
    await refreshRecords();
  } catch (error) {
    notice(error.message, true);
  }
}

function renderRecheckResult(result) {
  const area = get('handover-detail');
  area.querySelector('#recheck-result')?.remove();
  const box = make('div', undefined, 'recheck-result');
  box.id = 'recheck-result';
  box.append(make('p',
    result.conclusion_unchanged
      ? `复核通过：${result.evidence.length + result.boundary_blocks.length} 项块结论与原记录逐块一致（${new Date(result.checked_at_ms).toLocaleTimeString('zh-CN', { hour12: false })}）。`
      : '复核发现结论漂移，请立即核查！',
    result.conclusion_unchanged ? 'good' : 'bad'));
  if (result.evidence.length) box.append(evidenceTable('异常证据实时复核', result.evidence));
  if (result.boundary_blocks.length) box.append(evidenceTable('取消边界末读组实时复核', result.boundary_blocks));
  area.append(box);
}

async function runRecheck(job, button) {
  if (button) button.disabled = true;
  try {
    const result = await api(`handover/records/${job}/recheck`, {});
    const trace = await api(`handover/trace/${job}`);
    renderTrace(trace);
    renderRecheckResult(result);
    notice(result.conclusion_unchanged ? `原编号 ${job.slice(0, 8)} 的证据复核一致。` : '复核发现不一致。',
      !result.conclusion_unchanged);
  } catch (error) {
    notice(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

async function releaseRecord(job, button) {
  if (!window.confirm(`确认释放交接记录 ${job}？\n只删除台账留存，不影响在册作业，也不改变已发块结论；该操作会记入审计。`)) return;
  if (button) button.disabled = true;
  try {
    const result = await api(`handover/records/${job}/release`, {});
    notice(`已释放 ${job.slice(0, 8)}（原因 manual_release），台账现 ${result.usage.records} 单。`);
    selectedJob = null;
    await refresh();
  } catch (error) {
    notice(error.message, true);
    if (button) button.disabled = false;
  }
}

async function runCleanup(button) {
  button.disabled = true;
  try {
    const result = await api('handover/cleanup', {});
    const removed = result.removed.length;
    const reasons = result.removed.reduce((acc, item) => {
      acc[item.reason] = (acc[item.reason] ?? 0) + 1;
      return acc;
    }, {});
    notice(removed
      ? `清理完成：移除 ${removed} 条（${Object.entries(reasons).map(([key, count]) => `${handoverReasons[key] ?? key}×${count}`).join('、')}）。`
      : '清理完成：无到期或超容量记录；运行作业与已发结论未受影响。');
    await refresh();
  } catch (error) {
    notice(error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function refreshAudit() {
  try {
    const page = await api('handover/audit?limit=40');
    const box = get('handover-audit');
    if (!page.entries.length) {
      box.replaceChildren(placeholder('暂无审计条目。'));
      return;
    }
    const rows = page.entries.slice().reverse().map((entry) => [
      `#${entry.seq}`,
      new Date(entry.at_ms).toLocaleTimeString('zh-CN', { hour12: false }),
      entry.action,
      entry.job ? make('code', entry.job.slice(0, 8)) : '—',
      handoverReasons[entry.reason] ?? entry.reason ?? '—',
      entry.bytes ? `${entry.bytes} B` : '—',
    ]);
    box.replaceChildren(table(['序号', '时间', '动作', '单号', '处理原因', '字节'], rows));
  } catch (error) {
    // 审计刷新失败不打断工位主流程。
    get('handover-audit').replaceChildren(placeholder(`审计读取失败：${error.message}`));
  }
}

async function refreshRecords() {
  const page = await api('handover/records?limit=50');
  renderRecords(page);
}

async function refresh() {
  try {
    const [usage, page] = await Promise.all([api('handover/usage'), api('handover/records?limit=50')]);
    renderUsage(usage);
    renderRecords(page);
    await refreshAudit();
    if (selectedJob) {
      const trace = await api(`handover/trace/${selectedJob}`);
      renderTrace(trace);
    }
  } catch (error) {
    get('handover-usage-text').textContent = '交接台账读取中断';
    notice(error.message, true);
  }
}

export function initHandover() {
  get('handover-cleanup').addEventListener('click', (event) => runCleanup(event.currentTarget));
  get('handover-records').addEventListener('click', (event) => {
    const target = event.target.closest('button[data-action]');
    if (!target) return;
    const job = target.dataset.job;
    if (target.dataset.action === 'trace') showTrace(job);
    if (target.dataset.action === 'recheck') runRecheck(job, target);
  });
  get('handover-detail').addEventListener('click', (event) => {
    const target = event.target.closest('button[data-action]');
    if (!target) return;
    if (target.dataset.action === 'recheck-detail') runRecheck(target.dataset.job, target);
    if (target.dataset.action === 'release') releaseRecord(target.dataset.job, target);
  });
  refresh();
  setInterval(refresh, 2000);
}
