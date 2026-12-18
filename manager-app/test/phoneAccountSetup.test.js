import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

const source = readFileSync(new URL('../src/services/phoneAccountSetup.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: {
  target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS,
} });

function load(setUpPhoneAccount, startAccountSetup) {
  const exports = {};
  vm.runInNewContext(outputText, { exports, Error, require: () => ({ setUpPhoneAccount, startAccountSetup }) });
  return exports.setUpExistingPhoneAccount;
}

test('existing phone account is relinked and then its ordinary setup starts', async () => {
  const calls = [];
  const account = { profile: { id: 'new-account', name: 'PIX01' }, page_id: null };
  const setup = load(async (serial, user) => { calls.push([serial, user]); return account; },
    async id => { calls.push(['setup', id]); });
  assert.equal(await setup('PHONE', 10), account);
  assert.deepEqual(calls, [['PHONE', 10], ['setup', 'new-account']]);
});

test('failed account creation never starts setup', async () => {
  let started = false;
  const setup = load(async () => { throw new Error('No free proxy'); }, async () => { started = true; });
  await assert.rejects(setup('PHONE', 10), /No free proxy/);
  assert.equal(started, false);
});

test('failure to start setup is surfaced instead of reporting success or recreating the account', async () => {
  let created = 0, started = 0;
  const setup = load(async () => { created++; return { profile: { id: 'new-account' } }; },
    async () => { started++; throw new Error('Phone is busy'); });
  await assert.rejects(setup('PHONE', 10), /account was added, but setup could not start.*Phone is busy/);
  assert.equal(created, 1);
  assert.equal(started, 1);
});
