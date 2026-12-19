import { useState } from 'react';
import { saveIdentityNotes } from '../../services/phoneManager';
import { Alert } from '../../components/ui/Alert';
import { Button } from '../../components/ui/Button';
import { Dialog } from '../../components/ui/Dialog';
import { Textarea } from '../../components/ui/Textarea';
import { useAppDialog } from '../../components/ui/AppDialogProvider';

const MAX_NOTES = 2000;

/** Edits the note kept about a Facebook identity. The note is the person's, not one account's: it shows
 * on every backup of the identity and is copied to each account that is it, now and later. */
export function IdentityNoteDialog({ identity, onClose, onSaved }: {
  identity: { uid: string; name: string | null; notes: string };
  onClose: () => void; onSaved: (uid: string, notes: string) => void;
}) {
  const { showToast } = useAppDialog();
  const [notes, setNotes] = useState(identity.notes);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const save = async () => {
    setSaving(true);
    setError('');
    try {
      const result = await saveIdentityNotes(identity.uid, notes);
      onSaved(identity.uid, result.notes);
      showToast(result.notes ? 'Note saved' : 'Note removed', 'success');
      onClose();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not save the note');
      setSaving(false);
    }
  };
  return <Dialog open onOpenChange={open => { if (!open && !saving) onClose(); }} title="Account note"
    description={`${identity.name ?? 'Name unknown'} · UID ${identity.uid}`}
    footer={<>
      <Button size="sm" variant="ghost" onClick={onClose} disabled={saving}>Cancel</Button>
      <Button size="sm" onClick={() => void save()} loading={saving} disabled={notes.trim() === identity.notes.trim()}>Save note</Button>
    </>}>
    <div className="space-y-2 text-xs">
      <Textarea rows={5} value={notes} maxLength={MAX_NOTES} autoFocus aria-label="Note about this account"
        placeholder="What to remember about this account: why it was set aside, which SIM or email it uses…"
        onChange={event => setNotes(event.target.value)}
        onKeyDown={event => { if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) void save(); }} />
      <p className="text-[11px] text-zinc-500">Kept with this Facebook identity: every backup of it shows the note, and
        each account that is it (now or after a restore) gets it in its Notes.</p>
      {error && <Alert variant="warning">{error}</Alert>}
    </div>
  </Dialog>;
}
