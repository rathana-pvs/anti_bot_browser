import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const source = readFileSync(new URL('../src/services/polledJson.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } });
const { fetchPolledJson } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

function backend(body) {
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push(options?.headers?.['If-None-Match'] ?? null);
    await new Promise(resolve => setTimeout(resolve, 10));
    if (options?.headers?.['If-None-Match'] === '"v1"') return { status: 304, ok: false, headers: new Map() };
    return { status: 200, ok: true, json: async () => body(), headers: new Map([['ETag', '"v1"']]) };
  };
  return requests;
}

test('views asking at the same moment share one request', async () => {
  const requests = backend(() => [{ id: 'a' }]);
  const [first, second] = await Promise.all([
    fetchPolledJson('/api/shared', () => new Error('failed')),
    fetchPolledJson('/api/shared', () => new Error('failed')),
  ]);
  assert.equal(requests.length, 1);
  assert.equal(first, second);
});

test('an unchanged list comes back as 304 and returns the same object', async () => {
  const requests = backend(() => [{ id: 'a' }]);
  const first = await fetchPolledJson('/api/etag', () => new Error('failed'));
  const again = await fetchPolledJson('/api/etag', () => new Error('failed'));
  assert.deepEqual(requests, [null, '"v1"']);
  assert.equal(again, first, 'the same object, so React state does not change');
});

test('a failed request reports the caller error and is not shared afterwards', async () => {
  globalThis.fetch = async () => ({ status: 500, ok: false, headers: new Map() });
  await assert.rejects(fetchPolledJson('/api/fails', () => new Error('Failed to load phones')), /Failed to load phones/);
  await assert.rejects(fetchPolledJson('/api/fails', () => new Error('again')), /again/);
});

test('stalled requests are aborted and a retry can start a fresh request', async () => {
  let signal;
  globalThis.fetch = async (_url, options) => {
    signal = options.signal;
    assert.equal(options.cache, 'no-store');
    return new Promise(() => {});
  };
  await assert.rejects(fetchPolledJson('/api/stalled', () => new Error('failed'), 20), /timed out/);
  assert.equal(signal.aborted, true);
  backend(() => [{ id: 'recovered' }]);
  assert.deepEqual(await fetchPolledJson('/api/stalled', () => new Error('failed')), [{ id: 'recovered' }]);
});

test('the timeout covers stalled response bodies and error bodies too', async () => {
  for (const ok of [true, false]) {
    globalThis.fetch = async () => ({ status: ok ? 200 : 503, ok, json: () => new Promise(() => {}) });
    await assert.rejects(fetchPolledJson(`/api/body-${ok}`, () => new Promise(() => {}), 20), /timed out/);
  }
});

test('an unexpected 304 without a cached body reports the actual problem', async () => {
  globalThis.fetch = async () => ({ status: 304, ok: false });
  await assert.rejects(fetchPolledJson('/api/no-cache', () => new Error('generic')), /HTTP 304 without cached data/);
});
