import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const source = readFileSync(new URL('../src/components/batchItems.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.ESNext } });
const { itemName, captionOf, commentOf, captionSource, parseCaptionFile, applyCaptionFile } =
  await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

const shared = { caption: 'Breaking: {name} #news', comment: 'https://site.example/story' };
const reel = (id, name, caption = '', first_comment = '') => ({ id, type: 'reel', media_name: name, media_file: `reel_${id}.mp4`, caption, first_comment });

test('an item without its own caption posts the shared one with its file name filled in', () => {
  const item = reel('a', 'clips/v001.mp4');
  assert.equal(itemName(item), 'v001');
  assert.equal(captionSource(item, shared), 'shared');
  assert.equal(captionOf(item, shared), 'Breaking: v001 #news');
  assert.equal(commentOf(item, shared), 'https://site.example/story');
});

test("an item's own caption and comment win over the shared ones", () => {
  const item = reel('a', 'v002.mp4', 'My own words', 'https://own.example');
  assert.equal(captionSource(item, shared), 'own');
  assert.equal(captionOf(item, shared), 'My own words');
  assert.equal(commentOf(item, shared), 'https://own.example');
});

test('a Live item never takes the shared caption or a comment', () => {
  const live = { type: 'live', caption: '', first_comment: '', media_name: 'x.mp4' };
  assert.equal(captionSource(live, shared), 'none');
  assert.equal(captionOf(live, shared), '');
  assert.equal(commentOf(live, shared), '');
});

test('with no shared caption an item without its own has none', () => {
  assert.equal(captionSource(reel('a', 'v.mp4'), { caption: ' ', comment: '' }), 'none');
});

test('plain text gives one caption per line, or blocks between --- lines', () => {
  assert.deepEqual(parseCaptionFile('One\n\nTwo\r\nThree\n').map(e => e.caption), ['One', 'Two', 'Three']);
  const blocks = parseCaptionFile('First line\nsecond line #tag\n---\nNext caption\n---\n');
  assert.deepEqual(blocks.map(e => e.caption), ['First line\nsecond line #tag', 'Next caption']);
});

test('a CSV names the file, caption and comment, with quoted commas and line breaks', () => {
  const csv = 'File,Caption,Link\nv001.mp4,"Hello, world",https://a.example\n"v002","Two\nlines ""quoted""",\n';
  assert.deepEqual(parseCaptionFile(csv, 'captions.csv'), [
    { caption: 'Hello, world', comment: 'https://a.example', name: 'v001.mp4' },
    { caption: 'Two\nlines "quoted"', name: 'v002' },
  ]);
});

test('a CSV without a caption column is refused', () => {
  assert.throws(() => parseCaptionFile('file,link\na.mp4,x', 'list.csv'), /caption/);
});

test('named captions go to the matching file wherever it is', () => {
  const items = [reel('a', 'v001.mp4'), reel('b', 'V002.MP4'), reel('c', 'v003.mp4')];
  const { items: out, applied, unused } = applyCaptionFile(items, [
    { name: 'v002.mp4', caption: 'Second', comment: 'https://two.example' }, { name: 'v009', caption: 'Missing' },
  ]);
  assert.deepEqual(out.map(i => i.caption), ['', 'Second', '']);
  assert.equal(out[1].first_comment, 'https://two.example');
  assert.deepEqual([applied, unused], [1, 1]);
});

test('unnamed captions go in order to the chosen items, and leftovers are counted', () => {
  const items = [reel('a', 'v1.mp4'), reel('b', 'v2.mp4'), reel('c', 'v3.mp4')];
  const picked = applyCaptionFile(items, [{ caption: 'X' }, { caption: 'Y' }, { caption: 'Z' }], ['a', 'c']);
  assert.deepEqual(picked.items.map(i => i.caption), ['X', '', 'Y']);
  assert.deepEqual([picked.applied, picked.unused], [2, 1]);
  const all = applyCaptionFile(items, [{ caption: 'X' }]);
  assert.deepEqual(all.items.map(i => i.caption), ['X', '', '']);
});
