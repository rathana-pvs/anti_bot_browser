import { useEffect, useState } from 'react';
import { Copy } from 'lucide-react';
import { IdentityCredentials, fetchIdentityCredentials } from '../../services/phoneManager';
import { Alert } from '../../components/ui/Alert';
import { Button } from '../../components/ui/Button';
import { Dialog } from '../../components/ui/Dialog';
import { Spinner } from '../../components/ui/Spinner';
import { useAppDialog } from '../../components/ui/AppDialogProvider';

const errorText = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;

/** One identity's saved password and 2FA secret from Phone Manager, read only when opened. */
export function CredentialsDialog({ identity, onClose }: { identity: { uid: string; name: string | null }; onClose: () => void }) {
  const { showToast } = useAppDialog();
  const [values, setValues] = useState<IdentityCredentials | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    fetchIdentityCredentials(identity.uid)
      .then(result => { if (current) setValues(result); })
      .catch(reason => { if (current) setError(errorText(reason, 'Could not load the saved login')); });
    return () => { current = false; };
  }, [identity.uid]);
  const copy = async (label: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      showToast(`${label} copied`, 'info');
    } catch {
      showToast('Could not copy', 'warning');
    }
  };
  const row = (label: string, value: string) => <div className="flex items-center gap-2">
    <span className="w-20 shrink-0 text-zinc-500">{label}</span>
    <code className="min-w-0 flex-1 select-text break-all rounded bg-zinc-900 px-2 py-1 text-zinc-100">{value || '—'}</code>
    {value && <Button size="sm" variant="ghost" onClick={() => void copy(label, value)} aria-label={`Copy ${label}`}><Copy className="h-3.5 w-3.5" /></Button>}
  </div>;
  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title="Saved login"
    description={`${identity.name ?? 'Name unknown'} · UID ${identity.uid}`}>
    <div className="space-y-2 text-xs">
      {error && <Alert variant="warning">{error}</Alert>}
      {!values && !error && <Spinner label="Loading" />}
      {values && <>{row('Password', values.password)}{row('2FA secret', values.secret)}</>}
    </div>
  </Dialog>;
}
