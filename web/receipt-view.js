import { get, make } from './dom.js';
import { outcomes } from './i18n.js';

function blockEntry(block, label) {
  const section = make('details');
  const summary = make('summary', `${label}块 ${block.block} · ${outcomes[block.outcome]}`, block.outcome === 'matched' ? 'good' : 'bad');
  const description = make('dl');
  const fields = [
    ['观测字节', `${block.observed_bytes} / ${block.expected_bytes}`],
    ['封存摘要', block.expected], ['观测摘要', block.observed ?? '未获得完整块'],
  ];
  for (const [name, value] of fields) {
    const rendered = make('dd');
    rendered.append(make('code', value));
    description.append(make('dt', name), rendered);
  }
  section.append(summary, description);
  return section;
}

export function renderReceipt(result) {
  const head = make('p', `回执 ${result.receipt.slice(0, 8)} · 代次 ${result.edition} · ${result.duration_ms} 毫秒`);
  const entries = result.blocks.map((block) => blockEntry(block, ''));
  get('receipt').replaceChildren(head, ...entries);
}

export function renderRepair(result) {
  const head = make('p', `回执 ${result.receipt.slice(0, 8)} · 代次 ${result.edition} · ${result.duration_ms} 毫秒 · ${result.written ? '已写回' : '无需写回'}`);
  get('repair-receipt').replaceChildren(head, blockEntry(result.before, '修复前 '), blockEntry(result.after, '修复后 '));
}
