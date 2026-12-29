import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const source = readFileSync(new URL('../src/components/itemAssignment.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } });
const { assignOneEach, networkGroup } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

const ids = (prefix, count) => Array.from({ length: count }, (_, i) => `${prefix}${i}`);
const accounts = (count, group) => ids('acc', count).map((id, i) => ({ id, group: group?.(i) }));
const everyAccountOnce = (plan, count) => {
  const given = Object.values(plan).flat();
  assert.equal(given.length, count);
  assert.equal(new Set(given).size, count);
};

test('as many items as accounts: one each', () => {
  const plan = assignOneEach(ids('v', 10), accounts(10), 7);
  everyAccountOnce(plan, 10);
  assert.ok(Object.values(plan).every(list => list.length === 1));
});

test('fewer items: shared evenly, never 5 on one and 0 on another', () => {
  for (const seed of [1, 2, 3, 99, 12345]) {
    const plan = assignOneEach(ids('v', 10), accounts(25), seed);
    everyAccountOnce(plan, 25);
    const sizes = Object.values(plan).map(list => list.length).sort();
    assert.deepEqual(sizes, [2, 2, 2, 2, 2, 3, 3, 3, 3, 3]);
  }
});

test('more items than accounts: a pick of them, one account each', () => {
  const plan = assignOneEach(ids('v', 10), accounts(5), 4);
  everyAccountOnce(plan, 5);
  assert.equal(Object.keys(plan).length, 5);
  assert.ok(Object.values(plan).every(list => list.length === 1));
});

test('the same seed gives the same plan; another seed usually does not', () => {
  const a = assignOneEach(ids('v', 4), accounts(9), 42);
  assert.deepEqual(assignOneEach(ids('v', 4), accounts(9), 42), a);
  const others = [1, 2, 3, 4, 5].map(seed => JSON.stringify(assignOneEach(ids('v', 4), accounts(9), seed)));
  assert.ok(others.some(plan => plan !== JSON.stringify(a)));
});

test('accounts on one network get different items when there are enough', () => {
  // 3 proxies with 3 accounts each, 3 items of 3: each item lands once on every proxy.
  const list = accounts(9, i => `proxy:${i % 3}`);
  const group = Object.fromEntries(list.map(a => [a.id, a.group]));
  for (const seed of [1, 8, 77]) {
    const plan = assignOneEach(ids('v', 3), list, seed);
    everyAccountOnce(plan, 9);
    for (const given of Object.values(plan)) assert.equal(new Set(given.map(id => group[id])).size, given.length);
  }
});

test('nothing to give out gives an empty plan', () => {
  assert.deepEqual(assignOneEach([], accounts(3), 1), {});
  assert.deepEqual(assignOneEach(ids('v', 3), [], 1), {});
});

test('network group prefers the proxy, then the phone', () => {
  assert.equal(networkGroup({ id: 'a', network: { proxy_id: 'p1' } }), 'proxy:p1');
  assert.equal(networkGroup({ id: 'a', network: { proxy_host: 'h', proxy_port: 1 } }), 'proxy:h:1');
  assert.equal(networkGroup({ id: 'a', network: { proxy_host: '' }, runtime: { device_serial: 'S' } }), 'phone:S');
  assert.equal(networkGroup({ id: 'a' }), undefined);
});
