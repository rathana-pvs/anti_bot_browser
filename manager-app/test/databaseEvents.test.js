import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

// The module's own imports are replaced with stubs: a data: URL cannot resolve relative paths.
const source = readFileSync(new URL('../src/services/databaseEvents.ts', import.meta.url), 'utf8')
  .replace(/^import .*$/gm, '');
const stubs = "const API_BASE = '/api'; const isDesktopApp = () => true;\n";
const { outputText } = ts.transpileModule(stubs + source, {
  compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext },
});
const { watchDatabase } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

/** A fetch whose single /api/events response streams the frames pushed into it. */
function fakeStream() {
  const encoder = new TextEncoder();
  let controller;
  const body = new ReadableStream({ start(c) { controller = c; } });
  const requests = [];
  globalThis.window = globalThis;
  globalThis.fetch = async (url, options) => {
    requests.push({ url, options });
    if (requests.length > 1) return new Promise(() => undefined); // reconnects never answer
    return { ok: true, body };
  };
  return {
    requests,
    send: (frame) => controller.enqueue(encoder.encode(`id: ${frame.sequence}\ndata: ${JSON.stringify(frame)}\n\n`)),
  };
}

const settle = () => new Promise(resolve => setTimeout(resolve, 300));

test('goes live on the sync frame and reloads only for subscribed topics', async () => {
  const stream = fakeStream();
  let reloads = 0;
  const watch = watchDatabase(['queue'], ['queue'], async () => { reloads += 1; });
  try {
    await settle();
    assert.equal(stream.requests[0].url, '/api/events');
    assert.equal(watch.live(), false);
    stream.send({ sequence: 4, sync: true, domains: ['accounts', 'queue', 'settings'] });
    await settle();
    assert.equal(watch.live(), true);
    assert.equal(reloads, 1, 'the sync frame reloads once, covering commits made before the stream opened');
    stream.send({ sequence: 5, topics: ['proxies'] });
    await settle();
    assert.equal(reloads, 1, 'an unrelated topic does not reload');
    stream.send({ sequence: 6, topics: ['queue'] });
    stream.send({ sequence: 6, topics: ['queue'] });
    await settle();
    assert.equal(reloads, 2, 'a repeated sequence is ignored');
  } finally {
    watch.close();
  }
});

test('stays on fallback polling while a watched domain is not in the database', async () => {
  const stream = fakeStream();
  let reloads = 0;
  const watch = watchDatabase(['queue', 'accounts'], ['queue', 'accounts'], async () => { reloads += 1; });
  try {
    await settle();
    stream.send({ sequence: 1, sync: true, domains: ['queue'] });
    stream.send({ sequence: 2, topics: ['queue'] });
    await settle();
    assert.equal(watch.live(), false);
    assert.equal(reloads, 0);
  } finally {
    watch.close();
  }
});

test('panels share one stream, so they do not use up the connections other requests need', async () => {
  const stream = fakeStream();
  const reloads = { queue: 0, accounts: 0, late: 0 };
  const queue = watchDatabase(['queue'], ['queue'], async () => { reloads.queue += 1; });
  const accounts = watchDatabase(['accounts'], ['accounts'], async () => { reloads.accounts += 1; });
  let late;
  try {
    await settle();
    assert.equal(stream.requests.length, 1);
    stream.send({ sequence: 1, sync: true, domains: ['accounts', 'queue'] });
    await settle();
    assert.deepEqual([queue.live(), accounts.live()], [true, true]);
    late = watchDatabase(['queue'], ['queue'], async () => { reloads.late += 1; });
    await settle();
    assert.equal(stream.requests.length, 1, 'a panel opened later joins the open stream');
    assert.equal(late.live(), true);
    stream.send({ sequence: 2, topics: ['accounts'] });
    await settle();
    assert.deepEqual(reloads, { queue: 1, accounts: 2, late: 1 });
  } finally {
    queue.close();
    accounts.close();
    late?.close();
  }
});
