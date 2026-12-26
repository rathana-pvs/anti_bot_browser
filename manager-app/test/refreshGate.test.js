import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const source = readFileSync(new URL('../src/services/refreshGate.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } });
const { createRefreshGate } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

function setup() {
  const clock = { t: 100000 };
  const state = { loads: 0, modal: false, finish: null };
  const load = () => {
    state.loads += 1;
    return new Promise(resolve => { state.finish = resolve; });
  };
  const gate = createRefreshGate(load, () => state.modal, 15000, () => clock.t);
  const settle = async () => { state.finish?.(); state.finish = null; await new Promise(r => setImmediate(r)); };
  return { clock, state, gate, settle };
}

test('without stream events the fallback reloads every 15 s, not every tick', async () => {
  const { clock, state, gate, settle } = setup();
  void gate.tick();            // first tick loads at once
  await settle();
  assert.equal(state.loads, 1);
  for (let i = 0; i < 4; i += 1) { clock.t += 3000; void gate.tick(); await settle(); }
  assert.equal(state.loads, 1, '12 s later: still no reload');
  clock.t += 3000; void gate.tick(); await settle();
  assert.equal(state.loads, 2, '15 s after the last load: reload');
});

test('ticks during a slow load are dropped and do not queue another reload', async () => {
  const { clock, state, gate, settle } = setup();
  void gate.tick();
  for (let i = 0; i < 5; i += 1) { clock.t += 3000; void gate.tick(); }
  assert.equal(state.loads, 1);
  await settle();               // load ends after 15 s
  clock.t += 3000; void gate.tick(); await settle();
  assert.equal(state.loads, 1, 'next tick waits 15 s from when the slow load ended');
});

test('a change during a load reloads at the next tick', async () => {
  const { clock, state, gate, settle } = setup();
  void gate.tick();
  void gate.changed();
  await settle();
  clock.t += 3000; void gate.tick(); await settle();
  assert.equal(state.loads, 2);
});

test('an open dialog holds the reload until it closes', async () => {
  const { clock, state, gate, settle } = setup();
  state.modal = true;
  void gate.changed();
  void gate.tick();
  assert.equal(state.loads, 0);
  state.modal = false;
  clock.t += 3000; void gate.tick(); await settle();
  assert.equal(state.loads, 1);
});
