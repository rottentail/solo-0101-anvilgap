import { api } from './client.js';
import { get, make, placeholder, table } from './dom.js';
import { events, states } from './i18n.js';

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
    const detail = [event.count === undefined ? null : `${event.count} 块`,
      event.block === undefined ? null : `块 ${event.block}`,
      event.before ? `${event.before}→${event.after}` : null,
      event.discrepancies ? `${event.discrepancies} 个异常` : null,
      states[event.state], event.edition === undefined ? null : `代次 ${event.edition}`].filter(Boolean).join(' · ');
    return [make('code', `#${event.sequence}`), events[event.event] ?? '新事件', event.medium ?? '—', detail || '—'];
  });
  get('event-list').replaceChildren(table(['序号', '时点', '介质', '详情'], rows));
}
