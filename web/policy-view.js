import { get, make } from './dom.js';

let live;
let currentView;
let pendingBase;

export function activeNumber() {
  return live?.number;
}

export function resetEdit() {
  pendingBase = undefined;
}

export function showPolicy(view) {
  currentView = view;
  const { active, retained } = view;
  live = active;
  get('active').textContent = `#${active.number}`;
  get('active-limits').textContent = `${active.limits.slice_blocks} 块 / 组 · 留白 ${active.limits.gap_ms} 毫秒`;
  get('policy-epoch').textContent = `当前 #${active.number}`;
  const form = get('policy-form');
  if (pendingBase === undefined) {
    form.elements.slice.value = active.limits.slice_blocks;
    form.elements.gap.value = active.limits.gap_ms;
  }
  form.querySelector('button').disabled = false;
  get('discard-policy-edit').hidden = pendingBase === undefined || pendingBase === active.number;
  const history = get('origin');
  const previous = history.value;
  history.replaceChildren(...retained.map(({ number, limits }) => {
    const choice = make('option', `#${number} · ${limits.slice_blocks} 块 / ${limits.gap_ms} 毫秒`);
    choice.value = number;
    return choice;
  }));
  if (Array.from(history.options).some((choice) => choice.value === previous)) history.value = previous;
  history.disabled = retained.length === 0;
  get('restore-form').querySelector('button').disabled = history.disabled;
}

export function editedBase() {
  return pendingBase ?? activeNumber();
}

get('policy-form').addEventListener('input', () => { pendingBase ??= activeNumber(); });

get('discard-policy-edit').addEventListener('click', () => {
  resetEdit();
  showPolicy(currentView);
});
