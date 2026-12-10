import { api } from './client.js';
import { get, make, placeholder, table } from './dom.js';
import { events, states, trialOutcomes } from './i18n.js';

let anchor = null;
let records = [];

export async function refreshEvents() {
  let page;
  try {
    page = await api(anchor ? `events?run=${anchor.run}&after=${anchor.next}&limit=60` : 'events');
  } catch (error) {
    if (!['event_gap', 'event_run_changed'].includes(error.code)) throw error;
    records = [];
    page = await api('events');
  }
  anchor = page;
  records = [...records, ...page.events].slice(-48);
  get('event-span').textContent = `保留 #${page.oldest}–#${page.head}`;
  if (!records.length) {
    get('event-list').replaceChildren(placeholder('等待进程事件。'));
    return;
  }
  const rows = records.slice().reverse().map((event) => {
    let detail;
    if (event.event === 'trial_finished') {
      detail = [
        trialOutcomes[event.outcome] ?? event.outcome,
        event.decision_latency_ms === undefined ? null : `${event.decision_latency_ms} ms`,
        event.samples === undefined ? null : `${event.samples} 样本`,
        event.p95_ms === undefined || event.p95_ms === null ? null : `P95 ${event.p95_ms}`,
        event.copper_blocks === undefined ? null : `铜 ${event.copper_blocks} 块`,
        event.restored_edition === undefined ? null : `恢复 #${event.restored_edition}`,
      ].filter(Boolean).join(' · ');
    } else if (event.event === 'trial_started') {
      detail = [
        `候选代次 #${event.trial_edition}`,
        `${event.min_samples} 样本`,
        `窗 ${event.window_ms} ms`,
        `P95 阈值 ${event.p95_limit_ms}`,
        `铜阈值 ${event.copper_min_blocks}`,
      ].join(' · ');
    } else {
      detail = [event.count === undefined ? null : `${event.count} 块`,
        event.discrepancies ? `${event.discrepancies} 个异常` : null,
        states[event.state], event.edition === undefined ? null : `代次 ${event.edition}`].filter(Boolean).join(' · ');
    }
    const detailCell = make('span', detail || '—');
    if (event.reason) detailCell.title = event.reason;
    return [make('code', `#${event.sequence}`), events[event.event] ?? '新事件', event.medium ?? '—', detailCell];
  });
  get('event-list').replaceChildren(table(['序号', '时点', '介质', '详情'], rows));
}
