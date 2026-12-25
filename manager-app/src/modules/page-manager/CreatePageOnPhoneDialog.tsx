import { useEffect, useMemo, useState } from 'react';
import { AccountChoice, CreateOnPhoneState, PageNameStyle, createOnPhone, fetchCreateOnPhoneStates, fetchPageAccounts, suggestPageNames } from '../../services/pageManager';
import { configuredAI } from '../../services/aiSettings';
import { Alert } from '../../components/ui/Alert';
import { Button } from '../../components/ui/Button';
import { Checkbox } from '../../components/ui/Checkbox';
import { Dialog } from '../../components/ui/Dialog';
import { Field } from '../../components/ui/Field';
import { Input } from '../../components/ui/Input';
import { Select } from '../../components/ui/Select';
import { Spinner } from '../../components/ui/Spinner';

const MAX_NAME = 75;
const MAX_CATEGORY = 80;
// Facebook's own label for the news and media category.
const DEFAULT_CATEGORY = 'News & media website';
const errorText = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;

const LAST_RUN: Partial<Record<CreateOnPhoneState['status'], string>> = {
  queued: 'A Create Page run is waiting in the queue.',
  running: 'A Create Page run is on the phone now.',
  created: 'Already created a Page here.',
  failed: 'The last run failed before Create; nothing was made.',
  rehearsed: 'The last run was a rehearsal; nothing was made.',
};

const NAME_STYLES: { value: PageNameStyle; label: string }[] = [
  { value: 'letters_word', label: 'Letters + word (NTN News)' },
  { value: 'letters', label: 'Letters only (NTN, SBL)' },
  { value: 'words', label: 'Words (Daily Lens News)' },
];

const isUnsure = (state?: CreateOnPhoneState) => state?.status === 'uncertain' || state?.status === 'unknown';

/** Queue phone accounts to each create a new Facebook Page and switch into it. Page Manager gets each Page once
 *  its run reports it made. Without `accounts` the person picks one phone account; with them (the phone page's
 *  ticked accounts) each gets its own Page name. */
export function CreatePageOnPhoneDialog({ accounts: given, onClose, onQueued }: {
  accounts?: { profile_id: string; name: string }[];
  onClose: () => void; onQueued: (message: string) => void;
}) {
  const [choices, setChoices] = useState<AccountChoice[] | null>(null);
  const [picked, setPicked] = useState('');
  const [states, setStates] = useState<Record<string, CreateOnPhoneState>>({});
  const [names, setNames] = useState<Record<string, string>>({});
  const [category, setCategory] = useState(DEFAULT_CATEGORY);
  const [checked, setChecked] = useState(false);
  const [rehearse, setRehearse] = useState(false);
  const [useGemini, setUseGemini] = useState(false);
  const [nameStyle, setNameStyle] = useState<PageNameStyle>('letters_word');
  const [topic, setTopic] = useState('news');
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState('');
  const [failures, setFailures] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (given) return;
    fetchPageAccounts().then(setChoices).catch(reason => setError(errorText(reason, 'Could not load accounts')));
  }, [given]);
  // Phone accounts that are not working as a Page: a personal profile creates the Page.
  const options = useMemo(() => (choices ?? []).filter(account => account.surface === 'phone' && !account.page_id)
    .map(account => ({ value: account.profile_id, label: `${account.name} · ${account.where}${account.state !== 'live' ? ` · ${account.state}` : ''}` })), [choices]);

  const rows = useMemo(() => given ?? (picked ? [{ profile_id: picked, name: choices?.find(account => account.profile_id === picked)?.name ?? picked }] : []),
    [given, picked, choices]);
  const rowsKey = rows.map(row => row.profile_id).join(',');
  useEffect(() => {
    setChecked(false);
    let live = true;
    const missing = rows.map(row => row.profile_id).filter(profileId => !states[profileId]);
    if (missing.length) {
      fetchCreateOnPhoneStates(missing).then(found => { if (live) setStates(current => ({ ...current, ...found })); })
        .catch(reason => { if (live) setError(errorText(reason, "Could not read the accounts' last runs")); });
    }
    return () => { live = false; };
  }, [rowsKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const loaded = rows.length > 0 && rows.every(row => states[row.profile_id]);
  const anyUnsure = rows.some(row => isUnsure(states[row.profile_id]));
  // Blocked unless the only reason is an unsure last run the person says they checked.
  const blockedReason = (profileId: string) => {
    const state = states[profileId];
    if (!state?.blocked_reason) return null;
    return isUnsure(state) && checked ? null : state.blocked_reason;
  };
  const runnable = rows.filter(row => !blockedReason(row.profile_id));
  const missingName = runnable.some(row => !(names[row.profile_id] ?? '').trim());
  const ready = loaded && runnable.length > 0 && !missingName && !!category.trim();

  // Gemini fills every name box that can run; the person can still edit each name.
  const generate = async () => {
    const targets = runnable;
    if (!targets.length) return;
    setGenerating(true);
    setError('');
    try {
      const keep = rows.filter(row => !targets.includes(row)).map(row => names[row.profile_id] ?? '').filter(Boolean);
      const { names: found } = await suggestPageNames({ ai: configuredAI(), count: targets.length, style: nameStyle, topic, avoid: keep });
      setNames(current => ({ ...current, ...Object.fromEntries(targets.slice(0, found.length).map((row, index) => [row.profile_id, found[index]])) }));
      if (found.length < targets.length) setError(`Gemini gave ${found.length} usable names for ${targets.length} accounts; generate again or type the rest.`);
    } catch (reason) {
      setError(errorText(reason, 'Could not get names from Gemini'));
    } finally {
      setGenerating(false);
    }
  };

  const save = async () => {
    setSaving(true);
    setError('');
    const failed: Record<string, string> = {};
    let queued = 0;
    for (const row of runnable) {
      try {
        await createOnPhone({ profile_id: row.profile_id, name: names[row.profile_id], category,
          confirm_retry: isUnsure(states[row.profile_id]) && checked, rehearse });
        queued += 1;
      } catch (reason) {
        failed[row.profile_id] = errorText(reason, 'Could not queue the Page');
      }
    }
    setSaving(false);
    const what = rehearse ? 'rehearsal' : 'Page';
    if (Object.keys(failed).length) {
      setFailures(failed);
      // Read each account again: the queued ones now say a run is waiting, so a second click skips them.
      const fresh = await fetchCreateOnPhoneStates(rows.map(row => row.profile_id)).catch(() => ({} as Record<string, CreateOnPhoneState>));
      setStates(current => ({ ...current, ...fresh }));
      setError(`Queued ${queued} of ${runnable.length}; the others say why below.`);
      return;
    }
    onQueued(queued === 1
      ? rehearse ? `Queued a rehearsal for “${names[runnable[0].profile_id]}”: it stops before Create, nothing is made.`
        : `Queued: ${runnable[0].name} creates “${names[runnable[0].profile_id].trim()}”. Page Manager lists it once it is made.`
      : `Queued ${queued} ${what}s.${rehearse ? ' They stop before Create; nothing is made.' : ' Page Manager lists each Page once it is made.'}`);
  };

  const many = rows.length > 1;
  return <Dialog open onOpenChange={open => { if (!open) onClose(); }} title={many ? `Create ${rows.length} Pages on phones` : 'Create a Page on a phone'}
    className={many ? 'max-w-2xl' : 'max-w-lg'}
    description="Each phone account makes a new Facebook Page, skips Facebook's optional setup steps and switches into it. Runs go through the queue like any phone job; Page Manager lists each Page once it is made."
    footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
      <Button onClick={() => void save()} loading={saving} disabled={!ready || saving}>
        {rehearse ? 'Rehearse' : 'Create Page'}{many && runnable.length ? ` (${runnable.length})` : ''}</Button></>}>
    <div className="space-y-3">
      {error && <Alert variant="warning">{error}</Alert>}
      {!given && (!choices && !error ? <Spinner label="Loading accounts" />
        : options.length === 0 ? <p className="text-xs text-zinc-500">No phone account is free to create a Page: every one already works as a Page.</p>
          : <Field label="Phone account" description="Only phone accounts that do not work as a Page yet.">
            <Select value={picked} options={options} onValueChange={setPicked} placeholder="Choose an account" ariaLabel="Phone account" />
          </Field>)}
      {rows.length > 0 && !loaded && !error && <Spinner label="Reading each account's last run" />}
      {loaded && anyUnsure && <Alert variant="warning">
        {many ? 'Some accounts’ last Create Page run' : 'The last Create Page run'} tapped Create but could not see the new Page, or ended without reporting back.
        It may have made the Page already: look on the phone first, as running again makes a second Page.
        <label className="mt-2 flex items-center gap-2 text-xs">
          <Checkbox checked={checked} onCheckedChange={setChecked} ariaLabel="I checked the phone and no Page was made" />
          I checked the phone and no Page was made
        </label>
      </Alert>}
      {loaded && <div className="space-y-2 rounded-control border border-zinc-800 p-3">
        <label className="flex items-center gap-2 text-xs text-zinc-300">
          <Checkbox checked={useGemini} onCheckedChange={setUseGemini} ariaLabel="Generate Page names with Gemini" />
          Generate Page names with Gemini
        </label>
        {useGemini && <>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Name style">
              <Select value={nameStyle} options={NAME_STYLES} onValueChange={value => setNameStyle(value as PageNameStyle)} ariaLabel="Name style" />
            </Field>
            <Field label="Topic" htmlFor="phone-page-topic">
              <Input id="phone-page-topic" value={topic} maxLength={80} onChange={event => setTopic(event.target.value)} placeholder="news" />
            </Field>
          </div>
          <div className="flex items-center gap-2">
            <Button size="sm" variant="outline" loading={generating} disabled={generating || !runnable.length} onClick={() => void generate()}>
              {Object.values(names).some(Boolean) ? 'Generate again' : 'Generate'}{many && runnable.length ? ` (${runnable.length})` : ''}</Button>
            <span className="text-[11px] text-zinc-500">Fills each name box; edit any name before creating. Never a real outlet’s name or letters (CNN, BBC…), never one already in Page Manager.</span>
          </div>
        </>}
      </div>}
      {loaded && <div className={many ? 'max-h-80 space-y-2 overflow-y-auto pr-1' : 'space-y-2'}>
        {rows.map(row => {
          const state = states[row.profile_id];
          const blocked = blockedReason(row.profile_id);
          const note = failures[row.profile_id] ?? blocked
            ?? (state && !isUnsure(state) && LAST_RUN[state.status] ? `${LAST_RUN[state.status]}${state.name ? ` (“${state.name}”)` : ''}` : null);
          return <Field key={row.profile_id} label={many ? `Page name for ${row.name}` : 'Page name'} htmlFor={`phone-page-name-${row.profile_id}`}
            error={failures[row.profile_id] ?? blocked ?? undefined}
            description={note ?? (many ? undefined : `At most ${MAX_NAME} characters. Facebook may refuse names it finds misleading.`)}>
            <Input id={`phone-page-name-${row.profile_id}`} value={names[row.profile_id] ?? ''} maxLength={MAX_NAME} disabled={!!blocked}
              placeholder={blocked ? 'Skipped' : undefined}
              onChange={event => { const value = event.target.value; setNames(current => ({ ...current, [row.profile_id]: value })); }} />
          </Field>;
        })}
      </div>}
      <Field label="Category" htmlFor="phone-page-category"
        description={`As Facebook lists it, News & media website unless you change it (others: Digital creator, Media/news company, Restaurant). The phone picks Facebook's suggestion that matches.${many ? ' Used for every Page here.' : ''}`}>
        <Input id="phone-page-category" value={category} maxLength={MAX_CATEGORY} onChange={event => setCategory(event.target.value)} />
      </Field>
      <label className="flex items-center gap-2 text-xs text-zinc-400">
        <Checkbox checked={rehearse} onCheckedChange={setRehearse} ariaLabel="Rehearse only" />
        Rehearse only: go through every screen up to Create, then back out. Nothing is made.
      </label>
    </div>
  </Dialog>;
}
