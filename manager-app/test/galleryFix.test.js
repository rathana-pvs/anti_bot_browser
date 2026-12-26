import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const source = readFileSync(new URL('../src/modules/phone-manager/galleryFix.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } });
const { galleryFixState } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

const checked = (over = {}) => ({ serial: 'A12', gallery_fixed: false, magisk_root: false, flashing_available: true, usb: true, ...over });

test('nothing shows before a check of the selected phone, or when the phone could not be asked', () => {
  assert.equal(galleryFixState(null, 'A12', true).kind, 'hidden');
  assert.equal(galleryFixState(checked(), 'A13', true).kind, 'hidden');
  assert.equal(galleryFixState(checked({ gallery_fixed: null }), 'A12', true).kind, 'hidden');
});

test('a fixed phone says so and offers nothing', () => {
  assert.deepEqual(galleryFixState(checked({ gallery_fixed: true }), 'A12', true), { kind: 'fixed' });
});

test('a phone with su is fixed through it, whatever the pairs', () => {
  const state = galleryFixState(checked({ magisk_root: true, flashing_available: false, usb: false }), 'A12', false);
  assert.equal(state.possible, true);
  assert.match(state.how, /su/);
});

test('a phone without root is fixed by rooting with a matching pair only when it can be flashed', () => {
  assert.equal(galleryFixState(checked(), 'A12', true).possible, true);
  assert.match(galleryFixState(checked(), 'A12', true).how, /flash the original back/);
  assert.equal(galleryFixState(checked({ flashing_available: false }), 'A12', true).possible, false);
  assert.equal(galleryFixState(checked({ usb: false }), 'A12', true).possible, false);
  assert.equal(galleryFixState(checked(), 'A12', false).possible, false);   // no Magisk app to root with
});
