/** "One item each": every selected account gets exactly one of the batch's items. */

export interface AssignableAccount {
  id: string;
  /** Accounts that share a network (a proxy, or a phone's own internet). Shared items go to different groups when possible. */
  group?: string;
}

/** Small seeded generator, so the same seed gives the same plan (the preview is what gets sent). */
function generator(seed: number) {
  let state = seed >>> 0 || 1;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function shuffled<T>(list: T[], random: () => number): T[] {
  const copy = [...list];
  for (let i = copy.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [copy[i], copy[j]] = [copy[j], copy[i]];
  }
  return copy;
}

/**
 * Which accounts each item goes to: item id → account ids.
 *
 * - As many items as accounts: one each, shuffled.
 * - Fewer items: shared as evenly as possible (25 accounts, 10 items: five items get 3, five get 2);
 *   which items get the extra one is random.
 * - More items: a random pick of as many items as there are accounts; the rest are not used.
 *
 * An item shared by several accounts goes to accounts on different networks when it can.
 */
export function assignOneEach(itemIds: string[], accounts: AssignableAccount[], seed: number): Record<string, string[]> {
  const result: Record<string, string[]> = {};
  if (!itemIds.length || !accounts.length) return result;
  const random = generator(seed);
  const items = shuffled(itemIds, random).slice(0, accounts.length);
  const base = Math.floor(accounts.length / items.length);
  const extra = accounts.length % items.length;
  const room = new Map(items.map((id, index) => [id, base + (index < extra ? 1 : 0)]));
  items.forEach(id => { result[id] = []; });

  const groups = new Map<string, string[]>();
  for (const account of shuffled(accounts, random)) {
    const key = account.group || `own:${account.id}`;
    groups.set(key, [...(groups.get(key) || []), account.id]);
  }
  // The biggest groups are the hardest to keep apart, so they choose first.
  const ordered = [...groups.values()].sort((a, b) => b.length - a.length);
  for (const members of ordered) {
    const fromGroup = new Map<string, number>();
    for (const accountId of members) {
      const open = shuffled(items.filter(id => (room.get(id) || 0) > 0), random);
      open.sort((a, b) => (fromGroup.get(a) || 0) - (fromGroup.get(b) || 0) || (room.get(b) || 0) - (room.get(a) || 0));
      const chosen = open[0];
      result[chosen].push(accountId);
      room.set(chosen, (room.get(chosen) || 0) - 1);
      fromGroup.set(chosen, (fromGroup.get(chosen) || 0) + 1);
    }
  }
  return result;
}

/** The network an account posts from, for keeping shared items apart. */
export function networkGroup(profile: {
  id: string;
  network?: { proxy_id?: string | null; proxy_host?: string; proxy_port?: number | null } | null;
  runtime?: { device_serial?: string } | null;
  android_network?: { mode?: string; exit_ip?: string | null } | null;
}): string | undefined {
  const network = profile.network;
  if (network?.proxy_id) return `proxy:${network.proxy_id}`;
  if (network?.proxy_host) return `proxy:${network.proxy_host}:${network.proxy_port ?? ''}`;
  if (profile.android_network?.exit_ip) return `ip:${profile.android_network.exit_ip}`;
  if (profile.runtime?.device_serial) return `phone:${profile.runtime.device_serial}`;
  return undefined;
}

/** A new random seed for a fresh plan. */
export function newAssignmentSeed(): number {
  return Math.floor(Math.random() * 2 ** 31) + 1;
}
