/** A batch's items with shared text: one caption and first comment for every item that has none of its own. */

export interface SharedText {
  caption: string;
  comment: string;
}

export interface TextItem {
  type: string;
  caption: string;
  first_comment: string;
  media_name?: string;
  media_file?: string;
}

/** The item's file name without its folder or extension: "v001" for "clips/v001.mp4". */
export function itemName(item: Pick<TextItem, 'media_name' | 'media_file'>): string {
  const file = (item.media_name || item.media_file || '').split(/[\\/]/).pop() || '';
  return file.replace(/\.[^.]+$/, '');
}

/** `{name}` becomes the item's file name, so one shared caption can still differ per item. */
export function fillName(text: string, item: Pick<TextItem, 'media_name' | 'media_file'>): string {
  return text.replace(/\{name\}/gi, itemName(item));
}

/** Where an item's caption comes from. A Live item always has its own. */
export function captionSource(item: TextItem, shared: SharedText): 'own' | 'shared' | 'none' {
  if (item.caption.trim()) return 'own';
  return item.type !== 'live' && shared.caption.trim() ? 'shared' : 'none';
}

/** The caption that is posted: the item's own, else the shared one, with `{name}` filled in. */
export function captionOf(item: TextItem, shared: SharedText): string {
  const source = captionSource(item, shared);
  return source === 'none' ? '' : fillName(source === 'own' ? item.caption : shared.caption, item);
}

/** The first comment that is posted: the item's own, else the shared one. Live items take none. */
export function commentOf(item: TextItem, shared: SharedText): string {
  if (item.type === 'live') return '';
  return fillName(item.first_comment.trim() || shared.comment.trim(), item);
}

export interface CaptionEntry {
  caption: string;
  comment?: string;
  /** The file the caption is for, when the file names one. */
  name?: string;
}

const NAME_COLUMNS = ['file', 'filename', 'file name', 'name', 'video', 'media'];
const CAPTION_COLUMNS = ['caption', 'text', 'description'];
const COMMENT_COLUMNS = ['comment', 'first comment', 'first_comment', 'link', 'url'];

/** Rows of a CSV, with quoted fields that may hold commas, quotes ("") and line breaks. */
function csvRows(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [], field = '', quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') { field += '"'; i++; }
      else if (ch === '"') quoted = false;
      else field += ch;
    } else if (ch === '"' && !field) quoted = true;
    else if (ch === ',') { row.push(field); field = ''; }
    else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && text[i + 1] === '\n') i++;
      row.push(field); rows.push(row); row = []; field = '';
    } else field += ch;
  }
  if (field || row.length) { row.push(field); rows.push(row); }
  return rows.filter(cells => cells.some(cell => cell.trim()));
}

/**
 * Captions from a file the person picked.
 *
 * - A CSV with a header row: a caption column (caption, text or description), and optionally the file it is
 *   for (file, filename, name, video or media) and a first comment (comment, link or url).
 * - Plain text: captions separated by lines of `---`, so a caption can span lines; without any `---`, one
 *   caption per line.
 */
export function parseCaptionFile(text: string, fileName = ''): CaptionEntry[] {
  const clean = text.replace(/^﻿/, '');
  const firstLine = clean.split(/\r?\n/, 1)[0].toLowerCase();
  const header = firstLine.split(',').map(cell => cell.trim().replace(/^"|"$/g, ''));
  if (/\.csv$/i.test(fileName) || header.some(cell => CAPTION_COLUMNS.includes(cell))) {
    const [head, ...rows] = csvRows(clean);
    const columns = (head || []).map(cell => cell.trim().toLowerCase());
    const at = (names: string[]) => columns.findIndex(column => names.includes(column));
    const captionAt = at(CAPTION_COLUMNS), nameAt = at(NAME_COLUMNS), commentAt = at(COMMENT_COLUMNS);
    if (captionAt < 0) throw new Error('The CSV needs a "caption" column.');
    return rows.map(cells => ({
      caption: (cells[captionAt] || '').trim(),
      ...(commentAt >= 0 && (cells[commentAt] || '').trim() ? { comment: cells[commentAt].trim() } : {}),
      ...(nameAt >= 0 && (cells[nameAt] || '').trim() ? { name: cells[nameAt].trim() } : {}),
    })).filter(entry => entry.caption || entry.comment);
  }
  const blocks = /^\s*---\s*$/m.test(clean) ? clean.split(/^\s*---\s*$/m) : clean.split(/\r?\n/);
  return blocks.map(block => block.trim()).filter(Boolean).map(caption => ({ caption }));
}

export interface CaptionFileResult<T> {
  items: T[];
  /** Items that took a caption from the file. */
  applied: number;
  /** Entries the file named that match no item, or that were left over. */
  unused: number;
}

const stem = (name: string) => itemName({ media_name: name }).toLowerCase();

/**
 * Gives items their own captions (and comments) from a file. Entries that name a file go to the item with
 * that file name, wherever it is. Entries without a name go, in order, to `targetIds` (or to every item when
 * none are given). Live items are left alone.
 */
export function applyCaptionFile<T extends TextItem & { id: string }>(items: T[], entries: CaptionEntry[], targetIds?: string[]): CaptionFileResult<T> {
  const byName = new Map<string, CaptionEntry>();
  const inOrder: CaptionEntry[] = [];
  for (const entry of entries) {
    if (entry.name) byName.set(stem(entry.name), entry);
    else inOrder.push(entry);
  }
  const targets = new Set(targetIds?.length ? targetIds : items.map(item => item.id));
  let applied = 0, next = 0;
  const usedNames = new Set<string>();
  const result = items.map(item => {
    if (item.type === 'live') return item;
    const named = byName.get(itemName(item).toLowerCase());
    const entry = named || (targets.has(item.id) && !byName.size ? inOrder[next++] : undefined);
    if (!entry) return item;
    if (named) usedNames.add(itemName(item).toLowerCase());
    applied++;
    return { ...item, ...(entry.caption ? { caption: entry.caption } : {}), ...(entry.comment ? { first_comment: entry.comment } : {}) };
  });
  const unused = (byName.size - usedNames.size) + (byName.size ? inOrder.length : Math.max(0, inOrder.length - next));
  return { items: result, applied, unused };
}
