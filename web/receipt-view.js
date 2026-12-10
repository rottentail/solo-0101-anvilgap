import { get, make } from './dom.js';
import { outcomes } from './i18n.js';

export function renderReceipt(result) {
  const status = result.timed_out
    ? ` · 到期退出（预算 ${result.budget_ms} 毫秒）`
    : result.budget_ms ? ` · 预算 ${result.budget_ms} 毫秒内全部判明` : '';
  const head = make('p',
    `回执 ${result.receipt.slice(0, 8)} · 代次 ${result.edition} · ${result.duration_ms} 毫秒${status}`);
  const entries = result.blocks.map((block) => {
    const section = make('details');
    const summary = make('summary', `块 ${block.block} · ${outcomes[block.outcome]}`, block.outcome === 'matched' ? 'good' : 'bad');
    const description = make('dl');
    const fields = [
      ['观测字节', `${block.observed_bytes} / ${block.expected_bytes}`],
      ['封存摘要', block.expected], ['观测摘要', block.observed ?? '未获得完整块'],
    ];
    for (const [label, value] of fields) {
      const rendered = make('dd');
      rendered.append(make('code', value));
      description.append(make('dt', label), rendered);
    }
    section.append(summary, description);
    return section;
  });
  const nodes = [head, ...entries];
  if (result.timed_out) {
    const pending = result.pending;
    const tail = pending.count === 1
      ? `块 ${pending.first} 尚未判定`
      : `块 ${pending.first}–${pending.first + pending.count - 1}（共 ${pending.count} 块）尚未判定`;
    nodes.push(make('p', `到期时交付连续前缀，${tail}。`, 'bad'));
  }
  get('receipt').replaceChildren(...nodes);
}
