import React, { useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { fetchCentralCities, fetchCentralNames, leaseCentralProxies, type CentralLeaseResult } from '../services/api';
import type { ProxySource } from '../types/proxy';
import { Dialog } from './ui/Dialog';

const MAX = 50;
const inputClass = 'w-full rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-xs text-zinc-200 outline-none focus:border-blue-500';
type City = { city: string; free: number };
type Name = { name: string; city: string; yours: boolean; down: boolean };

/**
 * Leases proxies from the central server into a Central server source. The server names its proxies by city
 * (NY-2): pick a city and take any free names there (auto), or pick names. It never gives another city instead.
 * A server without names gets the older form: how many, and an optional country.
 */
export const CentralLeaseDialog: React.FC<{
  source: ProxySource;
  onClose: () => void;
  onLeased: (result: CentralLeaseResult) => void;
}> = ({ source, onClose, onLeased }) => {
  const [cities, setCities] = useState<City[] | null>(null);
  // False: an older server without names, which gets the how-many-and-country form.
  const [named, setNamed] = useState(true);
  const [city, setCity] = useState('');
  const [mode, setMode] = useState<'auto' | 'pick'>('auto');
  const [names, setNames] = useState<Name[] | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [count, setCount] = useState('1');
  const [country, setCountry] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchCentralCities().then(({ named: hasNames, cities: list }) => {
      setNamed(hasNames);
      setCities(list);
      const first = list.find(c => c.free > 0) ?? list[0];
      if (first) setCity(first.city);
    }).catch((err) => { setCities([]); setError(err.message || String(err)); });
  }, []);
  useEffect(() => {
    if (mode !== 'pick' || !city) return;
    setNames(null);
    setPicked(new Set());
    fetchCentralNames(city).then(setNames).catch((err) => { setNames([]); setError(err.message || String(err)); });
  }, [mode, city]);

  const free = cities?.find(c => c.city === city)?.free ?? 0;

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (saving) return;
    setError(null);
    let request;
    if (named && !cities?.length) { setError('The central server has no named proxies yet. Ask its admin to add some.'); return; }
    if (named && mode === 'pick') {
      if (!picked.size) { setError('Pick at least one name.'); return; }
      request = { names: [...picked] };
    } else {
      const n = Number(count);
      if (!Number.isInteger(n) || n < 1 || n > MAX) { setError(`Ask for 1 to ${MAX} proxies at a time.`); return; }
      if (named) request = { count: n, city };
      else {
        const code = country.trim().toUpperCase();
        if (code && !/^[A-Z]{2}$/.test(code)) { setError('Use a two-letter country code, such as US or DE, or leave it empty.'); return; }
        request = { count: n, ...(code ? { country: code } : {}) };
      }
    }
    setSaving(true);
    try {
      onLeased(await leaseCentralProxies(source.id, request));
      onClose();
    } catch (err: any) {
      setError(err.message || String(err));
    } finally {
      setSaving(false);
    }
  };

  const choosable = (names ?? []).filter(n => !n.yours && !n.down);

  return <Dialog open onOpenChange={open => { if (!open && !saving) onClose(); }} title={`Get proxies · ${source.name}`}
    description="The central server leases each proxy to your user only and shows it by name, such as NY-2. Deleting a proxy here gives it back.">
    <form onSubmit={submit} className="space-y-3 text-xs">
      {cities === null ? <p className="flex items-center gap-2 text-zinc-400"><Loader2 className="h-3.5 w-3.5 animate-spin" />Loading cities…</p>
        : named && !cities.length ? <p className="text-zinc-400">The central server has no named proxies yet. Ask its admin to add proxies for your city.</p>
        : named ? <>
          <div className="grid grid-cols-2 gap-2">
            <label className="block space-y-1.5">
              <span className="text-zinc-400">City</span>
              <select autoFocus value={city} onChange={e => setCity(e.target.value)} aria-label="City" className={inputClass}>
                {cities.map(c => <option key={c.city} value={c.city}>{c.city} · {c.free} free</option>)}
              </select>
            </label>
            <div className="space-y-1.5">
              <span className="text-zinc-400">Choose</span>
              <div role="radiogroup" aria-label="How to choose" className="flex rounded-lg border border-zinc-800 p-0.5">
                {(['auto', 'pick'] as const).map(m => <button key={m} type="button" role="radio" aria-checked={mode === m} onClick={() => setMode(m)}
                  className={`flex-1 rounded-md px-2 py-1.5 ${mode === m ? 'bg-zinc-800 text-zinc-100' : 'text-zinc-400 hover:text-zinc-200'}`}>
                  {m === 'auto' ? 'Any free' : 'Pick names'}</button>)}
              </div>
            </div>
          </div>
          {mode === 'auto'
            ? <label className="block space-y-1.5">
                <span className="text-zinc-400">How many</span>
                <input type="number" min={1} max={MAX} value={count} onChange={e => setCount(e.target.value)} aria-label="How many proxies" className={inputClass} />
                <small className="block text-zinc-500">{free ? `${free} free in ${city}. ` : `No free names in ${city} right now. `}Only {city} names are given, never another city.</small>
              </label>
            : <div className="space-y-1.5">
                <span className="text-zinc-400">Names in {city}</span>
                {names === null ? <p className="flex items-center gap-2 text-zinc-400"><Loader2 className="h-3.5 w-3.5 animate-spin" />Loading…</p>
                  : !choosable.length ? <p className="text-zinc-500">No free names in {city} right now.</p>
                  : <div className="flex max-h-40 flex-wrap gap-1.5 overflow-y-auto">
                      {choosable.map(n => {
                        const on = picked.has(n.name);
                        return <button key={n.name} type="button" aria-pressed={on} onClick={() => setPicked(prev => {
                          const next = new Set(prev); on ? next.delete(n.name) : next.add(n.name); return next;
                        })} className={`rounded-md border px-2 py-1 font-mono ${on ? 'border-blue-500 bg-blue-500/15 text-blue-200' : 'border-zinc-800 text-zinc-300 hover:bg-zinc-800'}`}>{n.name}</button>;
                      })}
                    </div>}
                {!!names?.some(n => n.yours) && <small className="block text-zinc-500">Yours already: {names.filter(n => n.yours).map(n => n.name).join(', ')}</small>}
              </div>}
        </>
        : <div className="grid grid-cols-2 gap-2">
            <label className="block space-y-1.5">
              <span className="text-zinc-400">How many</span>
              <input autoFocus type="number" min={1} max={MAX} value={count} onChange={e => setCount(e.target.value)} aria-label="How many proxies" className={inputClass} />
            </label>
            <label className="block space-y-1.5">
              <span className="text-zinc-400">Country (optional)</span>
              <input value={country} maxLength={2} onChange={e => setCountry(e.target.value)} placeholder="Any" aria-label="Country code" className={`${inputClass} uppercase`} />
            </label>
          </div>}
      {error && <p role="alert" className="text-red-400">{error}</p>}
      <div className="flex items-center justify-end gap-2 border-t border-zinc-800 pt-3">
        <button type="button" disabled={saving} onClick={onClose}
          className="rounded-md border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-zinc-300 hover:bg-zinc-800">Cancel</button>
        <button type="submit" disabled={saving || cities === null}
          className="flex items-center gap-1.5 rounded-md bg-white px-4 py-1.5 font-semibold text-zinc-950 hover:bg-zinc-200 disabled:opacity-50">
          {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}{saving ? 'Leasing…' : 'Get proxies'}
        </button>
      </div>
    </form>
  </Dialog>;
};
