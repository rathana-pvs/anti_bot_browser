import React, { useEffect, useRef, useState } from 'react';
import { Loader2, RefreshCw, Trash2, Upload } from 'lucide-react';
import { MailboxPool, fetchMailboxes, importMailboxes, removeMailbox, testMailboxes } from '../services/emailUpdate';
import { Button } from './ui/Button';
import { Textarea } from './ui/Textarea';

const TONE = { ok: 'text-emerald-300/90', failed: 'text-red-300', untested: 'text-zinc-500' } as const;
const card = 'space-y-3 rounded-xl border border-zinc-800 bg-zinc-950/60 p-4';

/** Settings › Mailboxes: the Yandex mailboxes Update email gives out, one account each. */
export const MailboxSettings: React.FC = () => {
  const [pool, setPool] = useState<MailboxPool | null>(null);
  const [lines, setLines] = useState('');
  const [lineErrors, setLineErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<'' | 'importing' | 'testing' | 'removing'>('');
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let live = true;
    fetchMailboxes().then(saved => live && setPool(saved)).catch(err => live && setError(err.message || String(err)));
    return () => { live = false; };
  }, []);

  const act = async (kind: typeof busy, work: () => Promise<void>) => {
    setBusy(kind);
    setError(null);
    setNote(null);
    try { await work(); } catch (err: any) { setError(err.message || String(err)); } finally { setBusy(''); }
  };

  const upload = (file: File | undefined) => {
    if (!file) return;
    void file.text().then(text => setLines(prev => [prev.trim(), text.trim()].filter(Boolean).join('\n')));
  };

  const doImport = () => act('importing', async () => {
    const result = await importMailboxes(lines);
    setPool(result);
    setLineErrors(result.errors);
    const ok = result.results.filter(r => r.status === 'ok').length;
    const failed = result.results.length - ok;
    const skipped = Object.keys(result.errors).length;
    setNote(`${ok} mailbox${ok === 1 ? '' : 'es'} saved and working${failed ? `, ${failed} saved but could not log in` : ''}${skipped ? `, ${skipped} line${skipped === 1 ? '' : 's'} skipped` : ''}.`);
    // Saved lines leave the box (their passwords are not shown again); lines to fix stay.
    const fix = new Set(Object.keys(result.errors));
    setLines(lines.split('\n').filter(line => fix.has(line.split('|')[0].trim().toLowerCase()) || fix.has(line.trim().slice(0, 40))).join('\n'));
  });

  const test = (addresses?: string[]) => act('testing', async () => { setPool(await testMailboxes(addresses)); });
  const remove = (address: string) => act('removing', async () => { setPool(await removeMailbox(address)); });


  return (
    <div className="max-w-2xl space-y-4 text-xs">
      <div className={card}>
        <p className="font-semibold text-zinc-100">Add mailboxes</p>
        <Textarea value={lines} onChange={e => setLines(e.target.value)} rows={5} spellCheck={false} aria-label="Mailboxes to add"
          placeholder={'name1@yandex.com|abcdabcdabcdabcd\nname2@yandex.ru|efghefghefghefgh'} />
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={() => void doImport()} disabled={!!busy || !lines.trim()}>
            {busy === 'importing' && <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />}Test and save</Button>
          <Button size="sm" variant="outline" onClick={() => fileInput.current?.click()} disabled={!!busy}>
            <Upload className="mr-1 h-3.5 w-3.5" />Load a .txt file</Button>
          <input ref={fileInput} type="file" accept=".txt,text/plain" className="hidden"
            onChange={e => { upload(e.target.files?.[0]); e.target.value = ''; }} />
        </div>
        {Object.entries(lineErrors).map(([line, why]) => <p key={line} className="text-[11px] text-red-300/90">{line}: {why}</p>)}
        {note && <p className="text-emerald-300/90">{note}</p>}
      </div>

      <div className={card}>
        <div className="flex items-center justify-between">
          <p className="font-semibold text-zinc-100">Saved mailboxes</p>
          {pool && <span className="text-[11px] text-zinc-500">{pool.mailboxes.length} saved · {pool.working} working</span>}
        </div>
        {!pool && !error && <p className="flex items-center gap-2 text-zinc-400"><Loader2 className="h-3.5 w-3.5 animate-spin" />Loading…</p>}
        {pool && pool.mailboxes.length === 0 && <p className="text-zinc-500">No mailboxes yet.</p>}
        {pool && pool.mailboxes.length > 0 && <>
          <div className="max-h-80 overflow-auto rounded border border-zinc-800">
            {pool.mailboxes.map(m => <div key={m.address} className="flex items-center gap-2 border-b border-zinc-800/70 px-2 py-1.5 last:border-b-0">
              <span className="min-w-0 flex-1 truncate text-zinc-300">{m.address}</span>
              <span className={`w-16 shrink-0 ${TONE[m.status] ?? 'text-zinc-500'}`} title={m.error ?? undefined}>
                {m.status === 'ok' ? 'Works' : m.status === 'failed' ? 'No login' : 'Untested'}</span>
              <span className="w-24 shrink-0 text-zinc-500">{m.accounts} account{m.accounts === 1 ? '' : 's'}</span>
              <button onClick={() => void test([m.address])} disabled={!!busy} aria-label={`Test ${m.address}`} className="rounded p-1 text-zinc-500 hover:text-zinc-200"><RefreshCw className="h-3 w-3" /></button>
              <button onClick={() => void remove(m.address)} disabled={!!busy} aria-label={`Remove ${m.address}`} className="rounded p-1 text-zinc-500 hover:text-red-300"><Trash2 className="h-3 w-3" /></button>
            </div>)}
          </div>
          <div className="flex justify-end">
            <Button size="sm" variant="outline" className="whitespace-nowrap" onClick={() => void test()} disabled={!!busy}>
              {busy === 'testing' ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="mr-1 h-3.5 w-3.5" />}Test all</Button>
          </div>
        </>}
      </div>
      {error && <p role="alert" className="text-red-400">{error}</p>}
    </div>
  );
};
