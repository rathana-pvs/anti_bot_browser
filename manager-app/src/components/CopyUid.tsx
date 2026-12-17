import { useEffect, useState } from 'react';
import { Check, Copy } from 'lucide-react';
import { writeHostClipboardText } from '../services/clipboard';
import { useAppDialog } from './ui/AppDialogProvider';
import { cn } from './ui/cn';

/** A Facebook UID with a button that copies it. The click stays inside, so a clickable row around it
 *  is not opened. `bare` shows the number alone, for a column already headed "UID". */
export function CopyUid({ uid, bare = false, className }: { uid: string; bare?: boolean; className?: string }) {
  const { showToast } = useAppDialog();
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 1500);
    return () => window.clearTimeout(timer);
  }, [copied]);

  const copy = async (event: React.MouseEvent) => {
    event.stopPropagation();
    try {
      await writeHostClipboardText(uid);
      setCopied(true);
    } catch {
      showToast('Couldn’t copy the UID', 'error');
    }
  };

  return <span className={cn('inline-flex items-center gap-1 font-mono text-[11px] text-zinc-400', className)}>
    <span className="select-text">{bare ? uid : `UID ${uid}`}</span>
    <button type="button" onClick={event => void copy(event)} title={copied ? 'Copied' : 'Copy UID'}
      aria-label={copied ? `UID ${uid} copied` : `Copy UID ${uid}`}
      className="rounded p-0.5 text-zinc-500 hover:bg-zinc-800 hover:text-zinc-100 focus-visible:outline focus-visible:outline-1 focus-visible:outline-zinc-500">
      {copied ? <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" /> : <Copy className="h-3 w-3" aria-hidden="true" />}
    </button>
  </span>;
}
