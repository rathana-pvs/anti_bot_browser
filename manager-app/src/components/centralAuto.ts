import { useEffect, useState } from 'react';
import { fetchCentralCities, fetchProxySources, leaseCentralProxies } from '../services/api';
import type { ProxyUse } from '../types/proxy';

/** A proxy choice meaning "get a new proxy of this city from the central server when the form is saved". */
export const CENTRAL_AUTO = 'central-auto:';
export const isCentralAuto = (choice: string | null | undefined): choice is string => !!choice?.startsWith(CENTRAL_AUTO);
export const centralAutoCity = (choice: string) => choice.slice(CENTRAL_AUTO.length);

/**
 * Proxy pickers can offer the central server's cities even when this PC holds no free proxy from it:
 * choosing "New NY proxy from the server" leases one when the form is saved (`resolve`), then uses it.
 * Nothing shows when no central source may serve this kind of account, or this PC isn't connected.
 */
export function useCentralAuto(surface: Exclude<ProxyUse, 'both'>, active = true) {
  const [source, setSource] = useState<{ id: string; name: string } | null>(null);
  const [cities, setCities] = useState<{ city: string; free: number }[]>([]);

  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    fetchProxySources().then(async (sources) => {
      const central = sources.find(s => s.provider === 'central' && (s.use_on === 'both' || s.use_on === surface));
      if (!central || cancelled) return;
      const out = await fetchCentralCities();
      if (cancelled || !out.named) return;
      setSource({ id: central.id, name: central.name });
      setCities(out.cities);
    }).catch(() => { /* not connected, or the server is unreachable: offer nothing */ });
    return () => { cancelled = true; };
  }, [active, surface]);

  const options = source ? cities.filter(c => c.free > 0).map(c => ({
    value: CENTRAL_AUTO + c.city, label: `New ${c.city} proxy from the server · ${c.free} free`,
  })) : [];

  /** The proxy id to save: the choice itself, or a proxy of its city leased now. */
  const resolve = async (choice: string): Promise<string> => {
    if (!isCentralAuto(choice)) return choice;
    if (!source) throw new Error('The central server is not available right now. Choose another proxy.');
    const city = centralAutoCity(choice);
    const out = await leaseCentralProxies(source.id, { count: 1, city });
    if (!out.added_ids?.length) throw new Error(out.stopped || `The central server has no free proxy in ${city} right now.`);
    return out.added_ids[0];
  };

  return { source, options, resolve };
}
