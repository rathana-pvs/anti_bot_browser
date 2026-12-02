import React, { useState } from 'react';
import { Loader2 } from 'lucide-react';
import { leaseCentralProxies, type CentralLeaseResult } from '../services/api';
import type { ProxySource } from '../types/proxy';
import { Dialog } from './ui/Dialog';

const MAX = 50;
const inputClass = 'w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-xs text-zinc-200 outline-none focus:border-blue-500';

/** Leases new proxies from the central server into a Central server source. */
export const CentralLeaseDialog: React.FC<{
  source: ProxySource;
  onClose: () => void;
  onLeased: (result: CentralLeaseResult) => void;
}> = ({ source, onClose, onLeased }) => {
  const [count, setCount] = useState('1');
  const [country, setCountry] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;
    const n = Number(count);
    if (!Number.isInteger(n) || n < 1 || n > MAX) { setError(`Ask for 1 to ${MAX} proxies at a time.`); return; }
    const code = country.trim().toUpperCase();
    if (code && !/^[A-Z]{2}$/.test(code)) { setError('Use a two-letter country code, such as US or DE, or leave it empty.'); return; }
    setSaving(true);
    setError(null);
    try {
      onLeased(await leaseCentralProxies(source.id, n, code || undefined));
      onClose();
    } catch (err: any) {
      setError(err.message || String(err));
    } finally {
      setSaving(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open && !saving) onClose(); }} title={`Get proxies · ${source.name}`}
    description="The central server leases each proxy to your user only. Deleting a proxy here gives it back.">
    <form onSubmit={submit} className="space-y-3 text-xs">
      <div className="grid grid-cols-2 gap-2">
        <label className="block space-y-1.5">
          <span className="text-zinc-400">How many</span>
          <input autoFocus type="number" min={1} max={MAX} value={count} onChange={e => setCount(e.target.value)} aria-label="How many proxies" className={inputClass} />
        </label>
        <label className="block space-y-1.5">
          <span className="text-zinc-400">Country (optional)</span>
          <input value={country} maxLength={2} onChange={e => setCountry(e.target.value)} placeholder="Any" aria-label="Country code" className={`${inputClass} uppercase`} />
        </label>
      </div>
      {error && <p role="alert" className="text-red-400">{error}</p>}
      <div className="flex items-center justify-end gap-2 border-t border-zinc-800 pt-3">
        <button type="button" disabled={saving} onClick={onClose}
          className="rounded-md border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-zinc-300 hover:bg-zinc-800">Cancel</button>
        <button type="submit" disabled={saving}
          className="flex items-center gap-1.5 rounded-md bg-white px-4 py-1.5 font-semibold text-zinc-950 hover:bg-zinc-200 disabled:opacity-50">
          {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}{saving ? 'Leasing…' : 'Get proxies'}
        </button>
      </div>
    </form>
  </Dialog>;
};
