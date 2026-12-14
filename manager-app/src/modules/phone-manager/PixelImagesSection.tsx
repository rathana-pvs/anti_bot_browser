import { useEffect, useRef, useState } from 'react';
import { AndroidDevice } from '../../types/device';
import { fetchPixelImages, matchPixelImages, PixelImageMatch, PixelImagePair } from '../../services/phoneManager';
import { Alert } from '../../components/ui/Alert';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { EmptyState } from '../../components/ui/EmptyState';
import { Field } from '../../components/ui/Field';
import { Select } from '../../components/ui/Select';
import { Spinner } from '../../components/ui/Spinner';

export function PixelImagesSection({ phones, refreshKey }: { phones: AndroidDevice[]; refreshKey: number }) {
  const [pairs, setPairs] = useState<PixelImagePair[] | null>(null);
  const [serial, setSerial] = useState('');
  const [match, setMatch] = useState<PixelImageMatch | null>(null);
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(false);
  const request = useRef(0);
  const connected = phones.filter(phone => phone.state === 'device');

  useEffect(() => {
    let current = true;
    setError('');
    fetchPixelImages().then(rows => { if (current) setPairs(rows); })
      .catch(reason => { if (current) setError(String(reason.message || reason)); });
    return () => { current = false; };
  }, [refreshKey]);

  useEffect(() => {
    if (!connected.some(phone => phone.serial === serial)) setSerial(connected[0]?.serial ?? '');
    // A refresh or phone change invalidates the last live check.
    request.current += 1;
    setMatch(null);
    setChecking(false);
  }, [serial, refreshKey, phones]);

  useEffect(() => () => { request.current += 1; }, []);

  const check = async () => {
    const id = ++request.current;
    setChecking(true);
    setError('');
    setMatch(null);
    try {
      const result = await matchPixelImages(serial);
      if (request.current === id) setMatch(result);
    } catch (reason) {
      if (request.current === id) setError(reason instanceof Error ? reason.message : 'Could not check the phone');
    } finally {
      if (request.current === id) setChecking(false);
    }
  };

  return <div className="space-y-4">
    <div>
      <h2 className="text-sm font-semibold text-zinc-100">Pixel boot images</h2>
      <p className="mt-1 text-xs text-zinc-400">Original and Magisk-patched images saved in this app. Match by Pixel model and exact firmware build.</p>
    </div>
    {error && <Alert variant="warning">{error}</Alert>}
    <div className="flex flex-wrap items-end gap-3 rounded-panel border border-border bg-surface p-4">
      <Field label="Connected phone" className="min-w-64 flex-1">
        <Select value={serial} onValueChange={setSerial} ariaLabel="Pixel to check" disabled={!connected.length || checking}
          placeholder="Connect a Pixel with USB debugging"
          options={connected.map(phone => ({ value: phone.serial, label: `${phone.label} · ${phone.serial}` }))} />
      </Field>
      <Button size="sm" variant="outline" onClick={() => void check()} loading={checking} disabled={!serial}>
        Check model and build
      </Button>
    </div>
    {match && <div className="space-y-2 rounded-panel border border-border p-4 text-xs text-zinc-300" aria-live="polite">
      <p className="font-medium">{match.device.product || 'Unknown Pixel'} · {match.device.build_id || 'Unknown build'} · Android {match.device.android_version || 'unknown'}</p>
      <p>{match.reason}</p>
      <p className="text-zinc-500">Slot: {match.device.slot || 'unknown'} · Bootloader: {match.device.flash_locked === '0' ? 'unlocked' : match.device.flash_locked === '1' ? 'locked' : 'unknown'}</p>
    </div>}
    <Alert variant="info">Matching checks compatibility only. Imported patches have not been verified against their original phone. Flashing is not enabled in this library.</Alert>
    {!pairs && !error && <Spinner label="Checking saved images" />}
    {pairs?.length === 0 && <EmptyState title="No Pixel image pairs yet" description="Import original and patched image pairs into this runtime with the Pixel image import script." />}
    {pairs && pairs.length > 0 && <p className="text-xs text-zinc-500">{pairs.length} image pairs · Pixel 6, 6 Pro, 7, 7 Pro and 8 Pro supported</p>}
    {pairs?.map(pair => <div key={pair.id} className="space-y-3 rounded-panel border border-border bg-surface p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-medium text-zinc-100">{pair.model}</h3>
        <span className="select-text text-xs text-zinc-400">{pair.build_id}</span>
        <Badge>{pair.partition}</Badge>
        <Badge variant={pair.integrity_ok ? 'success' : 'danger'}>{pair.integrity_ok ? 'Checksums verified' : 'Missing or changed image'}</Badge>
        {match?.matching_ids.includes(pair.id) && <Badge variant="info">Model and build match</Badge>}
      </div>
      {(['original', 'patched'] as const).map(kind => <div key={kind} className="min-w-0 text-xs">
        <p className="break-all text-zinc-300">{kind === 'original' ? 'Original' : 'Magisk patch'}: {pair[kind].filename} · {(pair[kind].size / 1024 ** 2).toFixed(0)} MiB</p>
        <p className="mt-1 select-text break-all font-mono text-[10px] text-zinc-500">SHA-256 {pair[kind].sha256}</p>
      </div>)}
    </div>)}
  </div>;
}
