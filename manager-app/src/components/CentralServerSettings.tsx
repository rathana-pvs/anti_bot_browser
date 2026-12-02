import React, { useEffect, useState } from 'react';
import { Check, CircleAlert, Loader2, RefreshCw, Server } from 'lucide-react';
import { connectCentral, disconnectCentral, fetchCentralGemini, fetchCentralStatus, reportCentralNow, type CentralReport, type CentralStatus } from '../services/api';
import { loadAISettings, newKeyRow, saveAISettings, type AISettings } from '../services/aiSettings';
import { useAppDialog } from './ui/AppDialogProvider';

const card = 'space-y-3 rounded-xl border border-zinc-800 bg-zinc-950/60 p-4';
const input = 'w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2.5 text-xs text-zinc-100 outline-none placeholder:text-zinc-600 focus:border-blue-500';
const GEMINI_LABEL = 'Central server';

const ago = (at: number) => {
  const s = Math.max(0, Math.round((Date.now() - at) / 1000));
  return s < 60 ? 'just now' : s < 3600 ? `${Math.floor(s / 60)} min ago` : new Date(at).toLocaleTimeString();
};
const reportText = (r: CentralReport) =>
  `${r.accounts} account${r.accounts === 1 ? '' : 's'} on its proxies · ${r.phones} phone${r.phones === 1 ? '' : 's'} · ${r.leases} lease${r.leases === 1 ? '' : 's'}`;

/**
 * Connects this PC to the central server with a one-time enrollment code from the server's Users & devices page.
 * Once connected, Proxies can lease proxies from the server (a source whose provider is Central server), and
 * Gemini calls can go through the server with this PC's device token.
 */
export const CentralServerSettings: React.FC<{ onGeminiLinked: (settings: AISettings) => void }> = ({ onGeminiLinked }) => {
  const { showConfirm } = useAppDialog();
  const [status, setStatus] = useState<CentralStatus | null>(null);
  const [url, setUrl] = useState('');
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    fetchCentralStatus().then((s) => { if (live) { setStatus(s); setUrl(s.url); } })
      .catch((err) => { if (live) setError(err.message || String(err)); });
    return () => { live = false; };
  }, []);

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try { await work(); } catch (err: any) { setError(err.message || String(err)); } finally { setBusy(false); }
  };

  const connect = (event: React.FormEvent) => {
    event.preventDefault();
    if (!url.trim() || !code.trim()) { setError('Enter the server address and the enrollment code.'); return; }
    void run(async () => {
      const next = await connectCentral(url.trim(), code.trim(), name.trim() || undefined);
      setStatus(next);
      setCode('');
      setNotice('Connected. Add a proxy source with the provider Central server on the Proxies page to lease proxies.');
    });
  };

  const disconnect = async () => {
    const ok = await showConfirm('Disconnect this PC from the central server? Proxies already leased stay in the pool and keep working until the server ends their leases. Connecting again needs a new enrollment code.',
      { title: 'Disconnect from the central server', confirmLabel: 'Disconnect', variant: 'danger' });
    if (!ok) return;
    void run(async () => { setStatus(await disconnectCentral()); });
  };

  /** Points Gemini at the server and makes this PC's device token the only key, so the server picks the Google keys. */
  const useForGemini = () => void run(async () => {
    const { base_url, token } = await fetchCentralGemini();
    const current = loadAISettings();
    const saved = saveAISettings({ ...current, gemini_base_url: base_url, gemini_keys: [newKeyRow(GEMINI_LABEL, token)] });
    onGeminiLinked(saved);
    setNotice('Gemini calls now go through the central server. Your own Google keys were replaced on this PC.');
  });

  /** Sends the report now, so the server's Users & devices page is current without waiting 5 minutes. */
  const reportNow = () => void run(async () => {
    try {
      const report = await reportCentralNow();
      setNotice(`Report sent: ${reportText(report)}.`);
    } finally {
      // The status carries the last report, failed or not.
      setStatus(await fetchCentralStatus());
    }
  });

  const geminiLinked = !!status?.connected && loadAISettings().gemini_base_url === status.url;

  if (!status) {
    return <div className="flex items-center gap-2 text-xs text-zinc-500">
      {error ? <><CircleAlert className="h-4 w-4 text-red-400" /><span className="text-red-400">{error}</span></> : <><Loader2 className="h-4 w-4 animate-spin" />Loading…</>}
    </div>;
  }

  return <div className="max-w-xl space-y-5">
    {status.connected ? <>
      <div className={card}>
        <div className="flex items-start gap-3">
          <Server className="mt-0.5 h-4 w-4 text-emerald-400" />
          <div className="min-w-0 flex-1 space-y-1 text-xs">
            <p className="font-semibold text-zinc-100">Connected</p>
            <p className="truncate text-zinc-400">{status.url}</p>
            <p className="text-zinc-500">User <span className="text-zinc-200">{status.user?.name ?? '—'}</span> · This PC <span className="text-zinc-200">{status.device?.name ?? '—'}</span></p>
          </div>
        </div>
        {status.error && <p role="alert" className="flex items-start gap-1.5 text-xs text-amber-300"><CircleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />{status.error}</p>}
      </div>
      <div className={card}>
        <div>
          <p className="text-xs font-semibold text-zinc-100">Proxies</p>
          <p className="mt-1 text-[11px] leading-5 text-zinc-500">On the Proxies page, add a source with the provider Central server, then use Get proxies. Each proxy is leased to your user only and reached through the server's relay; deleting it gives it back.</p>
        </div>
      </div>
      <div className={card}>
        <div className="flex items-start justify-between gap-3">
          <div>
            <p className="text-xs font-semibold text-zinc-100">Report to the server</p>
            <p className="mt-1 text-[11px] leading-5 text-zinc-500">This PC tells the server about the accounts that use its proxies, the phones they run on, and their health. It reports every 5 minutes, and after leasing or syncing.</p>
          </div>
          <button type="button" disabled={busy} onClick={reportNow}
            className="flex shrink-0 items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-2 text-xs text-zinc-200 hover:bg-zinc-800 disabled:opacity-50">
            <RefreshCw className={`h-3.5 w-3.5 ${busy ? 'animate-spin' : ''}`} />Send report now
          </button>
        </div>
        {status.last_report
          ? <p className={`text-[11px] ${status.last_report.ok ? 'text-zinc-400' : 'text-amber-300'}`}>
              Last report {ago(status.last_report.at)}: {status.last_report.ok ? reportText(status.last_report) : `failed. ${status.last_report.error ?? ''}`}
            </p>
          : <p className="text-[11px] text-zinc-500">No report sent since the app started.</p>}
      </div>
      <div className={card}>
        <div>
          <p className="text-xs font-semibold text-zinc-100">Gemini</p>
          <p className="mt-1 text-[11px] leading-5 text-zinc-500">Send this app's Gemini calls through the server, which picks among its own keys. This replaces the keys saved under AI models on this PC.</p>
        </div>
        {geminiLinked
          ? <p className="flex items-center gap-1.5 text-xs text-emerald-400"><Check className="h-3.5 w-3.5" />Gemini uses the central server.</p>
          : <button type="button" disabled={busy} onClick={useForGemini}
              className="rounded-lg border border-zinc-700 px-3 py-2 text-xs text-zinc-200 hover:bg-zinc-800 disabled:opacity-50">Use the server for Gemini</button>}
      </div>
      <div className="flex justify-end">
        <button type="button" disabled={busy} onClick={() => void disconnect()} className="text-xs text-red-300 hover:text-red-200 disabled:opacity-50">Disconnect this PC</button>
      </div>
    </> : <form onSubmit={connect} className={card}>
      <div>
        <p className="text-xs font-semibold text-zinc-100">Connect this PC</p>
        <p className="mt-1 text-[11px] leading-5 text-zinc-500">Ask the server's admin for an enrollment code (Users &amp; devices → Enrollment code). A code works once, for one PC.</p>
      </div>
      <label className="block space-y-1.5 text-xs text-zinc-400">
        <span>Server address</span>
        <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://your-server.example" autoComplete="off" spellCheck={false} className={input} />
      </label>
      <label className="block space-y-1.5 text-xs text-zinc-400">
        <span>Enrollment code</span>
        <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="en-…" autoComplete="off" spellCheck={false} className={`${input} font-mono`} />
      </label>
      <label className="block space-y-1.5 text-xs text-zinc-400">
        <span>Name for this PC (optional)</span>
        <input value={name} maxLength={100} onChange={(e) => setName(e.target.value)} placeholder="This computer's name" className={input} />
      </label>
      <div className="flex justify-end">
        <button type="submit" disabled={busy} className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-500 disabled:opacity-50">
          {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}{busy ? 'Connecting…' : 'Connect'}
        </button>
      </div>
    </form>}
    {error && <p role="alert" className="text-xs text-red-400">{error}</p>}
    {notice && <p role="status" className="text-xs text-emerald-400">{notice}</p>}
  </div>;
};
