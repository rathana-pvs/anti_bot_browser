import React, { useState } from 'react';
import { Loader2 } from 'lucide-react';
import { addDecodoPorts, DecodoPortsResult } from '../services/api';
import { ProxySource } from '../types/proxy';
import { Dialog } from './ui/Dialog';

const inputClass = 'w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-xs text-zinc-200 outline-none focus:border-blue-500';
const MIN_PORT = 10001;
const MAX_PORT = 63000;
const MAX_PORTS = 200;

/** Adds Decodo ISP ports to a Decodo source: one proxy per port, each its own static IP. */
export const DecodoPortsDialog: React.FC<{
  source: ProxySource;
  onClose: () => void;
  onAdded: (result: DecodoPortsResult) => void;
}> = ({ source, onClose, onAdded }) => {
  const [host, setHost] = useState('isp.decodo.com');
  const [from, setFrom] = useState('10001');
  const [to, setTo] = useState('10010');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const first = Number(from);
  const last = Number(to);
  const valid = Number.isInteger(first) && Number.isInteger(last) && first >= MIN_PORT && last <= MAX_PORT && last >= first;
  const count = valid ? last - first + 1 : 0;

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;
    if (!valid) { setError(`Enter ports from ${MIN_PORT} to ${MAX_PORT}, with the last one the same as or after the first.`); return; }
    if (count > MAX_PORTS) { setError(`Add up to ${MAX_PORTS} ports at a time.`); return; }
    if (!username.trim() || !password) { setError('Enter the proxy username and password from the Decodo dashboard.'); return; }
    setSaving(true);
    setError(null);
    try {
      onAdded(await addDecodoPorts(source.id, { host: host.trim(), port_from: first, port_to: last, username: username.trim(), password }));
      onClose();
    } catch (err: any) {
      setError(err.message || String(err));
    } finally {
      setSaving(false);
    }
  };

  return <Dialog open onOpenChange={open => { if (!open && !saving) onClose(); }}
    title={`Add ports · ${source.name}`}
    description="Each port on a Decodo ISP endpoint is its own static IP. One proxy is added per port.">
    <form onSubmit={save} className="space-y-3 text-xs">
      <label className="block space-y-1.5">
        <span className="text-zinc-400">Endpoint</span>
        <input aria-label="Endpoint" value={host} onChange={e => setHost(e.target.value)} maxLength={100} className={`${inputClass} font-mono`} />
      </label>
      <div className="grid grid-cols-2 gap-2">
        <label className="block space-y-1.5">
          <span className="text-zinc-400">First port</span>
          <input autoFocus aria-label="First port" inputMode="numeric" value={from} onChange={e => setFrom(e.target.value.replace(/\D/g, ''))} className={`${inputClass} font-mono tabular-nums`} />
        </label>
        <label className="block space-y-1.5">
          <span className="text-zinc-400">Last port</span>
          <input aria-label="Last port" inputMode="numeric" value={to} onChange={e => setTo(e.target.value.replace(/\D/g, ''))} className={`${inputClass} font-mono tabular-nums`} />
        </label>
      </div>
      <p className="text-[11px] text-zinc-500">{count ? `${count} ${count === 1 ? 'proxy' : 'proxies'}: ${host || 'isp.decodo.com'}:${first}${count > 1 ? ` to :${last}` : ''}. Ports already in the pool are skipped.` : `Ports run from ${MIN_PORT} to ${MAX_PORT}.`}</p>
      <div className="grid grid-cols-2 gap-2">
        <label className="block space-y-1.5">
          <span className="text-zinc-400">Username</span>
          <input aria-label="Proxy username" autoComplete="off" value={username} onChange={e => setUsername(e.target.value)} maxLength={200} className={`${inputClass} font-mono`} />
        </label>
        <label className="block space-y-1.5">
          <span className="text-zinc-400">Password</span>
          <input aria-label="Proxy password" type="password" autoComplete="off" value={password} onChange={e => setPassword(e.target.value)} maxLength={200} className={`${inputClass} font-mono`} />
        </label>
      </div>
      <p className="text-[11px] leading-5 text-zinc-500">From the Decodo dashboard: ISP proxies → Proxy setup. The login is checked through the first new port before anything is added,
        then every new proxy is checked for its exit IP and location. A later check shows “IP changed” if Decodo moves a port to another IP.</p>
      {error && <p role="alert" className="text-red-400">{error}</p>}
      <div className="flex items-center justify-end gap-2 border-t border-zinc-800 pt-3">
        <button type="button" disabled={saving} onClick={onClose}
          className="rounded-md border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-zinc-300 hover:bg-zinc-800">Cancel</button>
        <button type="submit" disabled={saving}
          className="flex items-center gap-1.5 rounded-md bg-white px-4 py-1.5 font-semibold text-zinc-950 hover:bg-zinc-200 disabled:opacity-50">
          {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
          {saving ? 'Checking and adding…' : count ? `Add ${count} ${count === 1 ? 'proxy' : 'proxies'}` : 'Add proxies'}
        </button>
      </div>
    </form>
  </Dialog>;
};
