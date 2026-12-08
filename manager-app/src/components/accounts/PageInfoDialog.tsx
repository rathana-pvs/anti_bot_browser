import React, { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, FolderOpen, Loader2, Sparkles, Wand2, X } from 'lucide-react';
import type { Profile } from '../../types/profile';
import { configuredAI } from '../../services/aiSettings';
import {
  FIELD_LABEL, PAGE_FIELDS, PageField, PageInfoKit, PagePlan, PageTopic,
  editPagePlan, fetchPageInfoKit, fetchPagePlans, makePagePlans, pickFolder, runPageInfo, savePageInfoKit,
} from '../../services/pageInfo';
import { isDesktopApp } from '../../services/desktopEnvironment';
import { Button } from '../ui/Button';
import { Checkbox } from '../ui/Checkbox';
import { Input } from '../ui/Input';
import { Select } from '../ui/Select';
import { Textarea } from '../ui/Textarea';
import { isAndroid } from './accountModel';
import { doneOnAll, groupRun } from './pageInfoResult';

const TOPICS: { value: PageTopic; label: string }[] = [
  { value: 'usa_world', label: 'USA and world news' }, { value: 'usa', label: 'USA news' }, { value: 'world', label: 'World news' },
];

const STATUS: Record<PagePlan['status'], { label: string; tone: string }> = {
  none: { label: 'No plan', tone: 'text-zinc-500' },
  planned: { label: 'Planned', tone: 'text-blue-300' },
  queued: { label: 'Queued', tone: 'text-amber-300' },
  done: { label: 'Done', tone: 'text-emerald-300' },
  partial: { label: 'Partly done', tone: 'text-amber-300' },
  failed: { label: 'Failed', tone: 'text-red-300' },
};

const fileName = (path?: string | null) => path ? path.split(/[\\/]/).pop() : '';

const names = (fields: PageField[]) => fields.map(f => FIELD_LABEL[f]).join(', ');

/** The last run in one line: filled, already set, and (in red) still missing. */
function RunSummary({ record }: { record: PagePlan }) {
  const { filled, replaced, alreadySet, missing } = groupRun(PAGE_FIELDS, record.last_run?.fields ?? {});
  const parts = [
    filled.length > 0 && <span key="f" className="text-emerald-300/90">Filled: {names(filled)}</span>,
    replaced.length > 0 && <span key="r" className="text-sky-300/90">Replaced: {names(replaced)}</span>,
    alreadySet.length > 0 && <span key="a" className="text-zinc-400">Already set: {names(alreadySet)}</span>,
    missing.length > 0 && <span key="m" className="text-red-300">Missing: {names(missing.map(m => m.field))}</span>,
  ].filter(Boolean) as React.ReactElement[];
  return <>{parts.flatMap((part, i) => i ? [<span key={`s${i}`} className="text-zinc-600"> · </span>, part] : [part])}</>;
}

/** Fill Page info: the saved kit, a plan for each chosen account (phone or PC), then one queued run each. */
export const PageInfoDialog: React.FC<{ profiles: Profile[]; onClose: () => void; onQueued: (message: string) => void }> = ({ profiles, onClose, onQueued }) => {
  const phones = profiles;
  const pcCount = useMemo(() => profiles.filter(p => !isAndroid(p)).length, [profiles]);
  const ids = useMemo(() => phones.map(p => p.id), [phones]);
  const [kit, setKit] = useState<PageInfoKit | null>(null);
  const [websites, setWebsites] = useState('');
  const [plans, setPlans] = useState<Record<string, PagePlan>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<'' | 'saving' | 'planning' | 'running'>('');
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    Promise.all([fetchPageInfoKit(), ids.length ? fetchPagePlans(ids) : Promise.resolve([])])
      .then(([savedKit, saved]) => {
        if (!live) return;
        setKit(savedKit);
        setWebsites(savedKit.websites.join('\n'));
        setPlans(Object.fromEntries(saved.map(p => [p.profile_id, p])));
      })
      .catch(err => live && setError(err.message || String(err)));
    return () => { live = false; };
  }, [ids]);

  const current = (): PageInfoKit | null => kit && { ...kit, websites: websites.split(/[\s,]+/).map(w => w.trim()).filter(Boolean) };

  const saveKit = async (): Promise<PageInfoKit | null> => {
    const next = current();
    if (!next) return null;
    const saved = await savePageInfoKit(next);
    setKit(saved);
    setWebsites(saved.websites.join('\n'));
    return saved;
  };

  const act = async (kind: typeof busy, work: () => Promise<void>) => {
    setBusy(kind);
    setError(null);
    try { await work(); } catch (err: any) { setError(err.message || String(err)); } finally { setBusy(''); }
  };

  const browse = (key: 'profile_folder' | 'cover_folder') => act('saving', async () => {
    const folder = await pickFolder(key === 'profile_folder' ? 'Choose the profile photos folder' : 'Choose the cover photos folder');
    if (folder && kit) setKit({ ...kit, [key]: folder });
  });

  const makePlans = () => act('planning', async () => {
    await saveKit();
    const result = await makePagePlans(ids, configuredAI());
    setPlans(prev => ({ ...prev, ...Object.fromEntries(result.plans.map(p => [p.profile_id, p])) }));
    setErrors(result.errors);
  });

  const run = () => act('running', async () => {
    // The run reads the saved settings (Overwrite, the ticked fields): save what is on screen first.
    if (!await saveKit()) return;
    const ready = ids.filter(id => plans[id]?.plan);
    const result = await runPageInfo(ready);
    setErrors(result.errors);
    const fresh = await fetchPagePlans(ids);
    setPlans(Object.fromEntries(fresh.map(p => [p.profile_id, p])));
    const count = Object.keys(result.queued).length;
    if (count) onQueued(`Fill Page info queued for ${count} account${count === 1 ? '' : 's'}. Each runs when its phone is free.`);
    if (count && !Object.keys(result.errors).length) onClose();
  });

  const saveEdit = (id: string, changes: Parameters<typeof editPagePlan>[1]) => act('saving', async () => {
    const saved = await editPagePlan(id, changes);
    setPlans(prev => ({ ...prev, [id]: saved }));
  });

  const planned = ids.filter(id => plans[id]?.plan).length;
  const setField = (field: PageField, on: boolean) => kit && setKit({ ...kit, fields: { ...kit.fields, [field]: on } });

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm">
      <div role="dialog" aria-modal="true" aria-label="Fill Page info"
        className="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-2xl">
        <div className="flex items-center justify-between border-b border-border px-5 py-4">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-zinc-100"><Wand2 className="h-4 w-4 text-zinc-400" />
            Fill Page info · {phones.length} account{phones.length === 1 ? '' : 's'}</h2>
          <button onClick={onClose} disabled={!!busy} aria-label="Close" className="rounded p-1 text-zinc-400 hover:text-zinc-200"><X className="h-4 w-4" /></button>
        </div>
        <div className="min-h-0 flex-1 space-y-4 overflow-auto p-5 text-xs">
          {!kit && !error && <p className="flex items-center gap-2 text-zinc-400"><Loader2 className="h-3.5 w-3.5 animate-spin" />Loading…</p>}
          {pcCount > 0 && <p className="text-zinc-400">On PC accounts the website and address are only checked, not added yet; the other fields are filled in the account's browser.</p>}
          {kit && <section className="space-y-3 rounded-lg border border-zinc-800 bg-zinc-950 p-4">
            <p className="text-[10px] uppercase tracking-wide text-zinc-500">Saved for next time</p>
            <label className="block space-y-1">
              <span className="text-zinc-300">Websites, one per line</span>
              <Textarea value={websites} onChange={e => setWebsites(e.target.value)} rows={3} placeholder={'asiandot.com\nglobdot.com'} />
              <span className="block text-[11px] text-zinc-500">Each account gets one at random. Its email is a first name at that website, e.g. rathana@asiandot.com.</span>
            </label>
            {(['profile_folder', 'cover_folder'] as const).map(key => {
              const count = key === 'profile_folder' ? kit.profile_photos : kit.cover_photos;
              return <label key={key} className="block space-y-1">
                <span className="text-zinc-300">{key === 'profile_folder' ? 'Profile photos folder' : 'Cover photos folder'}</span>
                <span className="flex gap-2">
                  <Input value={kit[key]} onChange={e => setKit({ ...kit, [key]: e.target.value })} placeholder="/home/you/Pictures/profile" />
                  {isDesktopApp() && <Button size="sm" variant="outline" onClick={() => void browse(key)} disabled={!!busy}><FolderOpen className="mr-1 h-3.5 w-3.5" />Browse…</Button>}
                </span>
                {count && kit[key] && <span className="block text-[11px] text-zinc-500">{count.total} JPEG or PNG photos, {count.unused} not used by any account yet.</span>}
              </label>;
            })}
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="block space-y-1">
                <span className="text-zinc-300">Bio topic</span>
                <Select value={kit.topic} options={TOPICS} onValueChange={value => setKit({ ...kit, topic: value as PageTopic })} ariaLabel="Bio topic" />
              </label>
              <div className="space-y-1">
                <span className="text-zinc-300">Fill</span>
                <div className="grid grid-cols-2 gap-1.5">
                  {PAGE_FIELDS.map(field => {
                    // Done on every chosen Page: the run skips it, so it shows unticked (unless overwriting).
                    const done = !kit.overwrite && doneOnAll(field, phones.map(p => plans[p.id]?.last_run?.fields));
                    return <label key={field} className={`flex items-center gap-2 ${done ? 'text-zinc-500' : 'text-zinc-300'}`}>
                      <Checkbox checked={kit.fields[field] && !done} disabled={done} onCheckedChange={on => setField(field, on)} ariaLabel={FIELD_LABEL[field]} />
                      {FIELD_LABEL[field]}{done && <span className="text-[11px] text-emerald-400/80">done</span>}
                    </label>;
                  })}
                </div>
                <label className="flex items-center gap-2 pt-1 text-zinc-300">
                  <Checkbox checked={!!kit.overwrite} onCheckedChange={on => setKit({ ...kit, overwrite: on })} ariaLabel="Overwrite" />
                  Overwrite<span className="text-[11px] text-zinc-500">replace what is already on the Page</span>
                </label>
              </div>
            </div>
            <p className="text-[11px] text-zinc-500">The address is in or near the city of each account's proxy exit. A US Page's phone is that city's area code with a 555-01xx number, a range kept for fiction that no real line uses; Pages outside the US get no phone. {kit.overwrite
              ? 'Overwrite is on: every ticked field is replaced with the plan, except one that already reads the same. On phone accounts only empty fields are filled for now.'
              : "Only empty fields are filled; nothing already on a Page is replaced, and a field a run already filled or found set is not checked again."}</p>
          </section>}

          {kit && <section className="overflow-hidden rounded-lg border border-zinc-800">
            {phones.length === 0 && <p className="p-4 text-center text-zinc-500">Select accounts first.</p>}
            {phones.map(profile => {
              const record = plans[profile.id];
              const plan = record?.plan;
              const status = STATUS[record?.status ?? 'none'];
              const expanded = open === profile.id;
              return <div key={profile.id} className="border-b border-zinc-800/70 last:border-b-0">
                <button onClick={() => setOpen(expanded ? null : profile.id)} disabled={!plan}
                  className="flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-zinc-900/60 disabled:cursor-default">
                  {plan ? (expanded ? <ChevronDown className="h-3.5 w-3.5 text-zinc-500" /> : <ChevronRight className="h-3.5 w-3.5 text-zinc-500" />) : <span className="w-3.5" />}
                  <span className="w-40 truncate font-medium text-zinc-200">{profile.name}</span>
                  <span className={`w-20 shrink-0 ${status.tone}`}>{status.label}</span>
                  <span className="min-w-0 flex-1 truncate text-zinc-500">
                    {errors[profile.id] ? <span className="text-red-300">{errors[profile.id]}</span>
                      : record?.last_run?.fields && ['done', 'partial', 'failed'].includes(record.status) ? <RunSummary record={record} />
                      : plan ? [plan.website, plan.address?.city && `${plan.address.city}, ${plan.address.region}`, plan.bio].filter(Boolean).join(' · ') : 'Make a plan to see what will be filled.'}
                  </span>
                </button>
                {expanded && plan && <PlanEditor record={record!} disabled={!!busy} onSave={changes => void saveEdit(profile.id, changes)} />}
              </div>;
            })}
          </section>}
          {error && <p role="alert" className="text-red-400">{error}</p>}
        </div>
        <div className="flex items-center justify-between gap-2 border-t border-border px-5 py-3 text-xs">
          <span className="text-zinc-500">{planned}/{phones.length} planned</span>
          <span className="flex gap-2">
            <Button variant="outline" size="sm" onClick={() => void act('saving', async () => { await saveKit(); })} disabled={!kit || !!busy}>Save settings</Button>
            <Button variant="outline" size="sm" onClick={() => void makePlans()} disabled={!kit || !phones.length || !!busy}>
              {busy === 'planning' ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : <Sparkles className="mr-1 h-3.5 w-3.5" />}
              {planned ? 'Make new plans' : 'Make plans'}
            </Button>
            <Button size="sm" onClick={() => void run()} disabled={!planned || !!busy}>
              {busy === 'running' && <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />}Fill {planned} Page{planned === 1 ? '' : 's'}
            </Button>
          </span>
        </div>
      </div>
    </div>
  );
};

function PlanEditor({ record, disabled, onSave }: { record: PagePlan; disabled: boolean; onSave: (changes: Parameters<typeof editPagePlan>[1]) => void }) {
  const plan = record.plan!;
  const [bio, setBio] = useState(plan.bio);
  const [website, setWebsite] = useState(plan.website);
  const [email, setEmail] = useState(plan.email);
  const [phone, setPhone] = useState(plan.phone ?? '');
  const [city, setCity] = useState(plan.address?.city ?? '');
  const [region, setRegion] = useState(plan.address?.region ?? '');
  const [zip, setZip] = useState(plan.address?.zip ?? '');
  const results = record.last_run?.fields ?? {};
  return (
    <div className="space-y-2 bg-zinc-950/60 px-9 pb-3 pt-1">
      <label className="block space-y-1"><span className="text-zinc-400">Bio ({bio.length}/255)</span>
        <Textarea value={bio} onChange={e => setBio(e.target.value)} rows={2} maxLength={255} /></label>
      <div className="grid gap-2 sm:grid-cols-2">
        <label className="block space-y-1"><span className="text-zinc-400">Website</span><Input value={website} onChange={e => setWebsite(e.target.value)} /></label>
        <label className="block space-y-1"><span className="text-zinc-400">Email</span><Input value={email} onChange={e => setEmail(e.target.value)} /></label>
        <label className="block space-y-1"><span className="text-zinc-400">Phone</span><Input value={phone} onChange={e => setPhone(e.target.value)} placeholder="No phone outside the US" /></label>
        <label className="block space-y-1"><span className="text-zinc-400">City, state</span>
          <span className="flex gap-2"><Input value={city} onChange={e => setCity(e.target.value)} /><Input value={region} onChange={e => setRegion(e.target.value)} /></span></label>
        <label className="block space-y-1"><span className="text-zinc-400">ZIP</span><Input value={zip} onChange={e => setZip(e.target.value)} /></label>
      </div>
      <p className="text-[11px] text-zinc-500">
        Profile photo: {fileName(plan.profile_photo) || '—'} · Cover photo: {fileName(plan.cover_photo) || '—'}
        {record.location?.city && ` · Proxy exit: ${[record.location.city, record.location.region].filter(Boolean).join(', ')}`}
      </p>
      {Object.keys(results).length > 0 && <div className="space-y-0.5 text-[11px]">
        <p className="text-zinc-400">Last run{record.last_run?.at ? ` (${new Date(record.last_run.at).toLocaleString()})` : ''}: <RunSummary record={record} /></p>
        {groupRun(PAGE_FIELDS, results).missing.map(({ field, reason }) =>
          <p key={field} className="text-red-300/90">{FIELD_LABEL[field]}: {reason}</p>)}
      </div>}
      <Button size="sm" variant="outline" disabled={disabled}
        onClick={() => onSave({ bio, website, email, phone, address: { street: city, city, region, zip } })}>Save changes</Button>
    </div>
  );
}
