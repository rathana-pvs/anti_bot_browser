import React, { useEffect, useMemo, useState } from 'react';
import { Check, KeyRound, Loader2, Mail, X } from 'lucide-react';
import type { Profile } from '../../types/profile';
import {
  EmailUpdateAccount, EmailUpdateStatus, MailboxPool,
  fetchEmailAccounts, fetchMailboxes, runEmailUpdate,
} from '../../services/emailUpdate';
import { Button } from '../ui/Button';

const STATUS: Record<EmailUpdateStatus, { label: string; tone: string }> = {
  none: { label: 'Not started', tone: 'text-zinc-500' },
  queued: { label: 'Queued', tone: 'text-amber-300' },
  confirmed: { label: 'Confirmed', tone: 'text-emerald-300' },
  rehearsed: { label: 'Rehearsed', tone: 'text-blue-300' },
  needs_password: { label: 'Needs password', tone: 'text-amber-300' },
  otp_required: { label: 'OTP required', tone: 'text-amber-300' },
  failed: { label: 'Failed', tone: 'text-red-300' },
};

/** Update email: one queued run per account. The Yandex mailboxes live in Settings › Mailboxes. */
export const EmailUpdateDialog: React.FC<{ profiles: Profile[]; onClose: () => void; onQueued: (message: string) => void }> = ({ profiles, onClose, onQueued }) => {
  const ids = useMemo(() => profiles.map(p => p.id), [profiles]);
  const [pool, setPool] = useState<MailboxPool | null>(null);
  const [accounts, setAccounts] = useState<Record<string, EmailUpdateAccount>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<'' | 'running'>('');
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const reload = async () => {
    const list = ids.length ? await fetchEmailAccounts(ids) : [];
    setAccounts(Object.fromEntries(list.map(a => [a.profile_id, a])));
  };

  useEffect(() => {
    let live = true;
    Promise.all([fetchMailboxes(), ids.length ? fetchEmailAccounts(ids) : Promise.resolve([] as EmailUpdateAccount[])])
      .then(([saved, list]) => {
        if (!live) return;
        setPool(saved);
        setAccounts(Object.fromEntries(list.map(a => [a.profile_id, a])));
      })
      .catch(err => live && setError(err.message || String(err)));
    return () => { live = false; };
  }, [ids]);

  const act = async (kind: typeof busy, work: () => Promise<void>) => {
    setBusy(kind);
    setError(null);
    setNote(null);
    try { await work(); } catch (err: any) { setError(err.message || String(err)); } finally { setBusy(''); }
  };

  const runnable = ids.filter(id => accounts[id]?.phone && accounts[id]?.facebook_uid
    && accounts[id]?.status !== 'confirmed' && accounts[id]?.status !== 'queued');
  const run = () => act('running', async () => {
    const result = await runEmailUpdate(runnable);
    setErrors(result.errors);
    await reload();
    setPool(await fetchMailboxes());
    const count = Object.keys(result.queued).length;
    if (count) onQueued(`Update email queued for ${count} account${count === 1 ? '' : 's'}. Each runs when its phone is free.`);
    if (count && !Object.keys(result.errors).length) onClose();
  });


  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm">
      <div role="dialog" aria-modal="true" aria-label="Update email"
        className="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-2xl">
        <div className="flex items-center justify-between border-b border-border px-5 py-4">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-zinc-100"><Mail className="h-4 w-4 text-zinc-400" />
            Update email · {profiles.length} account{profiles.length === 1 ? '' : 's'}</h2>
          <button onClick={onClose} disabled={!!busy} aria-label="Close" className="rounded p-1 text-zinc-400 hover:text-zinc-200"><X className="h-4 w-4" /></button>
        </div>
        <div className="min-h-0 flex-1 space-y-4 overflow-auto p-5 text-xs">
          {!pool && !error && <p className="flex items-center gap-2 text-zinc-400"><Loader2 className="h-3.5 w-3.5 animate-spin" />Loading…</p>}
          {pool && <section className="overflow-hidden rounded-lg border border-zinc-800">
            {profiles.length === 0 && <p className="p-4 text-center text-zinc-500">Select accounts first.</p>}
            {profiles.map(profile => {
              const account = accounts[profile.id];
              const status = STATUS[account?.status ?? 'none'];
              const why = errors[profile.id] || account?.error
                || (account && !account.phone ? 'Phone accounts only for now.' : '')
                || (account?.phone && !account.facebook_uid ? 'Facebook UID not known yet.' : '')
                || (['failed', 'needs_password'].includes(account?.status ?? '') ? account?.last_run?.error ?? '' : '');
              return <div key={profile.id} className="border-b border-zinc-800/70 px-3 py-2 last:border-b-0">
                <div className="flex items-center gap-2">
                  <span className="w-36 truncate font-medium text-zinc-200">{profile.name}</span>
                  <span className={`w-28 shrink-0 ${status.tone}`}>{status.label}</span>
                  <span className="min-w-0 flex-1 truncate text-zinc-400" title={account?.new_email}>
                    {account?.new_email || <span className="text-zinc-600">Mailbox picked when queued</span>}</span>
                  {account?.phone && <span title={account.has_password ? 'Has password' : 'No password'}
                    aria-label={account.has_password ? 'Has password' : 'No password'}
                    className={`flex shrink-0 items-center gap-1 ${account.has_password ? 'text-emerald-300/90' : 'text-red-300/90'}`}>
                    <KeyRound className="h-3 w-3" />{account.has_password ? <Check className="h-3.5 w-3.5" /> : <X className="h-3.5 w-3.5" />}</span>}
                </div>
                {why && <p className="mt-1 pl-1 text-[11px] text-red-300/90">{why}</p>}
              </div>;
            })}
          </section>}
          {note && <p className="text-emerald-300/90">{note}</p>}
          {error && <p role="alert" className="text-red-400">{error}</p>}
        </div>
        <div className="flex items-center justify-between gap-2 border-t border-border px-5 py-3 text-xs">
          <span className="text-zinc-500">{runnable.length} to update</span>
          <Button size="sm" onClick={() => void run()} disabled={!runnable.length || !!busy}>
            {busy === 'running' && <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />}Update {runnable.length} email{runnable.length === 1 ? '' : 's'}
          </Button>
        </div>
      </div>
    </div>
  );
};
