import { AndroidDevice } from '../types/device';

/** How a phone reads in a picker: its name, its serial (phones of one model look alike), whether it
 * is connected, and its root state, so a rooted phone is never picked by mistake. */
export function phoneOptionLabel(device: AndroidDevice): string {
  const parts = [device.label, device.serial];
  const online = device.state === 'device';
  if (!online) parts.push('offline');
  if (online && device.health?.adb_root) parts.push('ADB root: accounts paused');
  else if (device.health?.root?.rooted) parts.push('Rooted');
  return parts.join(' · ');
}

export const phoneOptions = (devices: AndroidDevice[]) =>
  devices.map(device => ({ value: device.serial, label: phoneOptionLabel(device) }));
