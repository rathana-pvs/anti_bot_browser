import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

const source = readFileSync(new URL('../src/services/phoneAccountClean.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: {
  target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS,
} });

function load(startPhoneClean, fetchPhoneClean) {
  const exports = {};
  vm.runInNewContext(outputText, {
    exports, Error,
    require: () => ({ startPhoneClean, fetchPhoneClean }),
    setTimeout: callback => { callback(); },
  });
  return exports.cleanPhoneAccount;
}

const progress = (state, reason = null) => ({ profile_id: 'account-1', state, reason, steps: [], result: null });

test('waits for cleaning to finish before reporting the account removed', async () => {
  const calls = [], states = [];
  const replies = [progress('running'), progress('done')];
  const clean = load(async id => { calls.push(`start:${id}`); return progress('running'); },
    async id => { calls.push(`read:${id}`); return replies.shift(); });
  const result = await clean('account-1', p => states.push(p.state));
  assert.equal(result.state, 'done');
  assert.deepEqual(calls, ['start:account-1', 'read:account-1', 'read:account-1']);
  assert.deepEqual(states, ['running', 'running', 'done']);
});

test('returns cleaning failure without retrying or deleting the PC account', async () => {
  let starts = 0, reads = 0;
  const clean = load(async () => { starts++; return progress('running'); },
    async () => { reads++; return progress('failed', 'Facebook could not be cleared'); });
  const result = await clean('account-1');
  assert.equal(result.state, 'failed');
  assert.equal(result.reason, 'Facebook could not be cleared');
  assert.equal(starts, 1);
  assert.equal(reads, 1);
});

test('lost progress response is uncertain and never restarts the clean', async () => {
  let starts = 0, reads = 0;
  const clean = load(async () => { starts++; return progress('running'); },
    async () => { reads++; throw new Error('Network unavailable'); });
  await assert.rejects(clean('account-1'), /Cleaning may still be running.*Network unavailable/);
  assert.equal(starts, 1);
  assert.equal(reads, 1);
});

test('a refused clean does not poll or fall back to a PC-only delete', async () => {
  let reads = 0;
  const clean = load(async () => { throw new Error('Phone offline'); },
    async () => { reads++; return progress('done'); });
  await assert.rejects(clean('account-1'), /Phone offline/);
  assert.equal(reads, 0);
});

// Exercise the actual table handler: its batch ordering and failure policy live in the UI.
const table = readFileSync(new URL('../src/components/devices/DevicesPage.tsx', import.meta.url), 'utf8');
const handler = table.slice(table.indexOf('  const removeTicked = async () => {'), table.indexOf('\n  if (!scan)', table.indexOf('  const removeTicked = async () => {')));
const handlerJs = ts.transpileModule(handler + '\nexports.run = removeTicked;', { compilerOptions: {
  target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS,
} }).outputText;

function batch(clean) {
  const alerts = [], confirmations = [], cleaned = [], state = { selected: new Set(['one', 'two']), removing: false, refreshed: 0 };
  const exports = {};
  vm.runInNewContext(handlerJs, {
    exports, Error,
    linked: [{ profile_id: 'one', profile_name: 'One' }, { profile_id: 'two', profile_name: 'Two' }],
    ticked: state.selected,
    showConfirm: async message => { confirmations.push(message); return true; },
    showAlert: async message => { alerts.push(message); },
    showToast() {},
    setRemoving: value => { state.removing = value; },
    setCleanStatus() {},
    setTicked: update => { state.selected = update(state.selected); },
    cleanPhoneAccount: async (id, report) => { cleaned.push(id); return clean(id, report); },
    deleteProfile: () => { throw new Error('PC-only deletion must not be called'); },
    onAccountsRemoved: async () => { state.refreshed++; },
  });
  return { run: exports.run, state, cleaned, alerts, confirmations };
}

test('batch keeps failed accounts selected and removes only completed cleans', async () => {
  const b = batch(async id => progress(id === 'one' ? 'failed' : 'done', 'App data could not be cleared'));
  await b.run();
  assert.deepEqual(b.cleaned, ['one', 'two']);
  assert.deepEqual([...b.state.selected], ['one']);
  assert.equal(b.state.refreshed, 1);
  assert.equal(b.state.removing, false);
  assert.match(b.alerts[0], /Cleaned and removed 1 of 2/);
  assert.match(b.confirmations[0], /Every app’s data.*Photos and videos are deleted/);
});

test('batch stops after uncertain progress and leaves remaining users untouched', async () => {
  const b = batch(async () => { throw new Error('Cleaning may still be running'); });
  await b.run();
  assert.deepEqual(b.cleaned, ['one']);
  assert.deepEqual([...b.state.selected], ['one', 'two']);
  assert.match(b.alerts[0], /Cleaned and removed 0 of 2/);
  assert.equal(b.state.removing, false);
});
