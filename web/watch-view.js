import { api } from './client.js';
import { get, make, placeholder, table } from './dom.js';

const CONCLUSION_TEXT = {
  unverified: '尚无结论',
  ok: '吻合',
  anomaly_mismatch: '摘要不符',
  anomaly_short: '短读',
  anomaly_unreadable: '读取失败',
};
const TRANSITION_TEXT = {
  first_anomaly: '首次异常',
  first_verified_ok: '首次核验吻合',
  repeat: '重复见证',
  recovered: '恢复 · 读回吻合',
  anomaly_returned: '异常再现',
  conclusion_changed: '结论变化',
};
const SOURCE_TEXT = { proof: '抽读回执', sweep: '全扫作业' };

let catalog = null;
let watches = [];
let subscription = null;
let feed = [];
let busy = false;
let autoLoaded = false;

function status(text, bad = false) {
  const node = get('watch-status');
  node.textContent = text;
  node.classList.toggle('bad', bad);
}

function renderGap(message) {
  const box = get('watch-gap');
  if (!message) {
    box.hidden = true;
    box.textContent = '';
    return;
  }
  box.hidden = false;
  box.textContent = message;
}

function addWatch(medium, block) {
  const item = { medium, block };
  const key = `${medium}:${block}`;
  if (watches.some((watch) => `${watch.medium}:${watch.block}` === key)) {
    status('该块已在订阅中。');
    return;
  }
  const mediumInfo = catalog?.media.find((entry) => entry.name === medium);
  if (!mediumInfo || !Number.isInteger(block) || block < 0 || block >= mediumInfo.blocks) {
    status(`块序号须在 0 至 ${mediumInfo ? mediumInfo.blocks - 1 : '?'} 之间。`, true);
    return;
  }
  watches = [...watches, item];
  subscription = null;
  feed = [];
  renderStates(null);
  refreshWatch();
}

function removeWatch(key) {
  watches = watches.filter((watch) => `${watch.medium}:${watch.block}` !== key);
  subscription = null;
  feed = [];
  renderGap(null);
  renderStates(null);
  refreshWatch();
}

function renderQuick() {
  const box = get('watch-quick');
  box.replaceChildren();
  const byName = new Map(catalog.media.map((item) => [item.name, item]));
  const anchors = [
    ['白垩 #11 坏块', 'chalk', 11],
    ['燧石末块短读', 'flint', byName.get('flint')?.blocks - 1],
    ['铜纹 #7 未核验', 'copper', 7],
  ];
  for (const [label, medium, block] of anchors) {
    const info = byName.get(medium);
    if (!info || block === undefined || block < 0 || block >= info.blocks) continue;
    const button = make('button', label, 'watch-quick-btn');
    button.type = 'button';
    button.addEventListener('click', () => addWatch(medium, block));
    box.append(button);
  }
}

function renderStates(snapshot) {
  const box = get('watch-states');
  box.replaceChildren();
  if (!watches.length) {
    box.append(placeholder('添加要按介质与块值守的目标；未核验块显示“尚无结论”。'));
    return;
  }
  for (const watch of watches) {
    const key = `${watch.medium}:${watch.block}`;
    const state = snapshot?.[key];
    const conclusion = state?.conclusion ?? 'unverified';
    const row = make('div', '', 'watch-state-row');
    const head = make('div', '', 'watch-state-head');
    head.append(make('code', key));
    head.append(make('span', CONCLUSION_TEXT[conclusion] ?? conclusion, `badge badge-${conclusion}`));
    const remove = make('button', '取消订阅', 'watch-remove');
    remove.type = 'button';
    remove.addEventListener('click', () => removeWatch(key));
    head.append(remove);
    const meta = make('small');
    if (state && state.witnesses > 0) {
      const last = state.last ?? {};
      meta.textContent = `见证 ${state.witnesses} 次 · 末证 ${SOURCE_TEXT[last.source] ?? last.source} ${String(last.ref ?? '').slice(0, 10)} · ${state.label}`;
    } else {
      meta.textContent = '本进程尚无任何读回证据。';
    }
    row.append(head, meta);
    box.append(row);
  }
}

function renderFeed() {
  const box = get('watch-feed');
  if (!feed.length) {
    box.replaceChildren(placeholder('等待订阅块的读观察。'));
    return;
  }
  const rows = feed.slice().reverse().map((event) => {
    const transition = TRANSITION_TEXT[event.transition] ?? event.transition ?? '观察';
    const conclusion = CONCLUSION_TEXT[event.conclusion] ?? event.conclusion ?? '—';
    const evidence = event.ref ? `${SOURCE_TEXT[event.source] ?? event.source} ${String(event.ref).slice(0, 10)}` : '—';
    return [
      make('code', `#${event.sequence}`),
      make('code', `${event.medium}:${event.block}`),
      make('span', transition, `feed-transition t-${event.transition ?? 'plain'}`),
      make('span', conclusion, `badge badge-${event.conclusion ?? 'unverified'}`),
      String(event.witness ?? '—'),
      evidence,
    ];
  });
  box.replaceChildren(table(['序号', '目标', '变化', '结论', '见证', '证据'], rows));
}

export function setWatchCatalog(nextCatalog) {
  if (catalog?.run === nextCatalog.run) return;
  catalog = nextCatalog;
  const select = get('watch-medium');
  select.replaceChildren(...catalog.media.map((item) => {
    const option = make('option', item.title);
    option.value = item.name;
    option.dataset.blocks = String(item.blocks);
    return option;
  }));
  const blockInput = get('watch-block');
  const selected = catalog.media[0];
  blockInput.max = String(selected.blocks - 1);
  if (Number(blockInput.value) > selected.blocks - 1) blockInput.value = '0';
  renderQuick();
  if (!autoLoaded) {
    const byName = new Map(catalog.media.map((item) => [item.name, item]));
    const combo = [['chalk', 11], ['flint', (byName.get('flint')?.blocks ?? 1) - 1], ['copper', 7]];
    if (combo.every(([name, block]) => {
      const info = byName.get(name);
      return info && Number.isInteger(block) && block >= 0 && block < info.blocks;
    })) {
      autoLoaded = true;
      watches = combo.map(([medium, block]) => ({ medium, block }));
      renderStates(null);
      refreshWatch();
    }
  }
}

export async function refreshWatch() {
  if (!catalog || busy) return;
  if (!watches.length) {
    subscription = null;
    status('未订阅');
    renderStates(null);
    renderFeed();
    return;
  }
  busy = true;
  try {
    if (!subscription) {
      const created = await api('subscriptions', { watches });
      subscription = { id: created.subscription, cursor: created.cursor };
      renderStates(created.snapshot);
      renderFeed();
      status(`订阅 ${created.subscription.slice(4, 12)}`);
    }
    let page;
    try {
      page = await api(`subscriptions/${subscription.id}/events?after=${subscription.cursor}&limit=40`);
    } catch (error) {
      if (!['watch_gap', 'watch_run_changed', 'unknown_subscription'].includes(error.code)) throw error;
      // 游标跨过保留窗口、进程更换或订阅随旧进程消失：明确展示缺口/重订，
      // 重新取当前已知状态并建立续读。
      renderGap(error.code === 'unknown_subscription'
        ? '订阅已随服务进程结束；已重新订阅并取当前状态。'
        : '证据缺口：续读游标已越过事件保留窗口，缺口内证据无法补读；已重新取当前状态并建立续读。');
      subscription = null;
      feed = [];
      const recreated = await api('subscriptions', { watches });
      subscription = { id: recreated.subscription, cursor: recreated.cursor };
      renderStates(recreated.snapshot);
      renderFeed();
      status('已重新同步');
      return;
    }
    subscription.cursor = page.next;
    renderGap(null);
    renderStates(page.snapshot);
    if (page.events.length) {
      feed = [...feed, ...page.events].slice(-40);
      renderFeed();
    }
    status(`续读 #${page.oldest}–#${page.head}`);
  } catch (error) {
    status(`订阅中断：${error.message}`, true);
  } finally {
    busy = false;
  }
}

get('watch-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const data = new FormData(event.target);
  const medium = String(data.get('medium') ?? '');
  const block = Number(data.get('block'));
  addWatch(medium, block);
});

get('watch-medium').addEventListener('change', (event) => {
  const info = catalog?.media.find((item) => item.name === event.target.value);
  const input = get('watch-block');
  if (info) input.max = String(info.blocks - 1);
});

renderFeed();
