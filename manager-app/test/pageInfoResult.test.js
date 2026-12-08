import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

const source = readFileSync(new URL('../src/components/accounts/pageInfoResult.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS } });
const exports = {};
vm.runInNewContext(outputText, { exports });
const plain = value => JSON.parse(JSON.stringify(value));  // arrays from the vm context
const groupRun = (...args) => plain(exports.groupRun(...args));

const ORDER = ['bio', 'website', 'email', 'phone', 'address', 'profile_photo', 'cover_photo'];

test('a partial run lists what was filled, what was there and what is missing, with why', () => {
  const groups = groupRun(ORDER, {
    bio: 'filled', website: 'failed: adding a website is not supported on PC yet', email: 'already_set',
    phone: 'filled', address: 'already_set', profile_photo: 'failed: the file chooser did not take the photo',
    cover_photo: "failed: no Save button; screen shows ['(15) Facebook', 'x']",
  });
  assert.deepEqual(groups.filled, ['bio', 'phone']);
  assert.deepEqual(groups.alreadySet, ['email', 'address']);
  assert.deepEqual(groups.missing.map(m => [m.field, m.reason]), [
    ['website', 'not supported on PC yet'],
    ['profile_photo', 'the file chooser did not take the photo'],
    ['cover_photo', 'no Save button'],
  ]);
});

test('a rehearsal and fields the run skipped are not missing', () => {
  const groups = groupRun(ORDER, { bio: 'would_fill', phone: 'needs verification: kept open' });
  assert.equal(groups.filled.length + groups.alreadySet.length, 0);
  assert.deepEqual(groups.missing.map(m => [m.field, m.reason]), [['phone', 'needs checking on the Page']]);
});

test('a field is done only when every chosen Page has it', () => {
  const { doneOnAll } = exports;
  assert.equal(doneOnAll('bio', [{ bio: 'filled' }, { bio: 'already_set' }]), true);
  assert.equal(doneOnAll('bio', [{ bio: 'filled' }, { bio: 'failed: no Save' }]), false);
  assert.equal(doneOnAll('bio', [{ bio: 'filled' }, undefined]), false);
  assert.equal(doneOnAll('bio', []), false);
});

test('replaced fields are their own group and count as done', () => {
  const groups = groupRun(ORDER, { bio: 'replaced', email: 'already_set' });
  assert.deepEqual(groups.replaced, ['bio']);
  assert.equal(exports.doneOnAll('bio', [{ bio: 'replaced' }]), true);
});
