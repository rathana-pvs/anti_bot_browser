import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const source = readFileSync(new URL('../src/modules/phone-manager/tableSort.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext },
});
const { sortRows, nextSort } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

const rows = [
  { id: 'a', name: 'carol', backup: 30 }, { id: 'b', name: null, backup: null },
  { id: 'c', name: 'Brenda', backup: 10 }, { id: 'd', name: 'User 10', backup: 20 }, { id: 'e', name: 'User 2', backup: null },
];
const key = (row, column) => column === 'name' ? row.name : row.backup;
const ids = list => list.map(row => row.id).join('');

test('no sort keeps the rows own order', () => {
  assert.equal(sortRows(rows, null, key), rows);
});

test('text sorts case-blind with numbers in order, empty values last both ways', () => {
  assert.equal(ids(sortRows(rows, { column: 'name', descending: false }, key)), 'caedb');
  assert.equal(ids(sortRows(rows, { column: 'name', descending: true }, key)), 'deacb');
});

test('numbers sort by value and ties without a value keep their order', () => {
  assert.equal(ids(sortRows(rows, { column: 'backup', descending: true }, key)), 'adcbe');
  assert.equal(ids(sortRows(rows, { column: 'backup', descending: false }, key)), 'cdabe');
});

test('clicks cycle ascending, descending, then back to the own order', () => {
  let sort = nextSort(null, 'name');
  assert.deepEqual(sort, { column: 'name', descending: false });
  sort = nextSort(sort, 'name');
  assert.deepEqual(sort, { column: 'name', descending: true });
  assert.equal(nextSort(sort, 'name'), null);
  assert.deepEqual(nextSort(sort, 'backup', ['backup']), { column: 'backup', descending: true });
  assert.deepEqual(nextSort({ column: 'backup', descending: true }, 'backup', ['backup']), { column: 'backup', descending: false });
  assert.equal(nextSort({ column: 'backup', descending: false }, 'backup', ['backup']), null);
});
