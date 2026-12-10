import { get, make } from './dom.js';
import { outcomes, schemes } from './i18n.js';

export function renderReceipt(result) {
  const schemeLabel = schemes[result.read_scheme] ?? result.read_scheme ?? '读组';
  const sharing = result.group_requests > 1
    ? ` · 读组 ${result.read_group?.slice(4, 12) ?? ''} · ${result.group_requests} 路共享 · 介质读块 ${result.group_block_reads}`
    : (result.read_group ? ` · 读组 ${result.read_group?.slice(0, 12)}` : '');
  const head = make(
    'p',
    `回执 ${result.receipt.slice(0, 8)} · 代次 ${result.edition} · 方案：${schemeLabel}${sharing} · ${result.duration_ms} 毫秒`,
  );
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
  get('receipt').replaceChildren(head, ...entries);
}
