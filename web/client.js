export async function api(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  };
  options.signal = AbortSignal.timeout(6000);
  const response = await fetch(`/anvil/v1/${path}`, options);
  const result = await response.json().catch(() => null);
  if (!response.ok || !result) {
    const error = new Error(result?.message ?? '服务没有返回可读的答复。');
    error.code = result?.error;
    throw error;
  }
  return result;
}
