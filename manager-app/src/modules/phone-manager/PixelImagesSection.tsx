import { Check } from 'lucide-react';
import { setVisibleInterval } from '../../services/visibleInterval';
import { phoneOptions } from '../../utils/phoneOptions';
import { useEffect, useRef, useState } from 'react';
import { AndroidDevice } from '../../types/device';
import { BootloaderPhone, fetchBootloaderPhones, fetchMagiskApk, fetchPixelFlash, fetchPixelImages, flashPixelImage, importPixelImageFolder, MagiskApk, matchPixelImages, PixelFlashJob, PixelImageMatch, PixelImagePair, restoreFromBootloader, startGalleryFix } from '../../services/phoneManager';
import { pickFolder } from '../../services/pageInfo';
import { useAppDialog } from '../../components/ui/AppDialogProvider';
import { Alert } from '../../components/ui/Alert';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { EmptyState } from '../../components/ui/EmptyState';
import { Field } from '../../components/ui/Field';
import { Select } from '../../components/ui/Select';
import { Spinner } from '../../components/ui/Spinner';
import { galleryFixState } from './galleryFix';

export function PixelImagesSection({ phones, refreshKey }: { phones: AndroidDevice[]; refreshKey: number }) {
  const [pairs, setPairs] = useState<PixelImagePair[] | null>(null);
  const [serial, setSerial] = useState('');
  const [match, setMatch] = useState<PixelImageMatch | null>(null);
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(false);
  const request = useRef(0);
  const [importing, setImporting] = useState(false);
  const [reload, setReload] = useState(0);
  const { showAlert, showConfirm, showToast } = useAppDialog();
  const [flash, setFlash] = useState<PixelFlashJob | null>(null);
  const [inBootloader, setInBootloader] = useState<BootloaderPhone[]>([]);
  const [magisk, setMagisk] = useState<MagiskApk | null>(null);

  // Follow a running root/unroot; when it ends, read the phone again.
  useEffect(() => {
    if (!flash || flash.state !== 'running') return;
    const stopPolling = setVisibleInterval(() => {
      fetchPixelFlash(flash.id).then(next => {
        setFlash(next);
        if (next.state !== 'running') setReload(value => value + 1);
      }).catch(() => undefined);
    }, 1500);
    return () => stopPolling();
  }, [flash]);

  // Phones sitting in the bootloader (a flash that did not finish), checked every few seconds.
  useEffect(() => {
    let current = true;
    const read = () => fetchBootloaderPhones().then(rows => { if (current) setInBootloader(rows); }).catch(() => undefined);
    void read();
    const stopPolling = setVisibleInterval(read, 5000);
    return () => { current = false; stopPolling(); };
  }, [reload]);

  const startFlash = async (pair: PixelImagePair, action: 'root' | 'unroot') => {
    const madeHere = pair.made_on?.includes(serial);
    const ok = await showConfirm(action === 'root'
      ? `Root ${serial} with the Magisk patch for ${pair.model} ${pair.build_id}?\n\nThe phone restarts into its bootloader, `
        + `the patch is written to ${pair.partition} on its active slot only, and it restarts. Its data and accounts stay. `
        + (madeHere ? 'This patch was made on this phone.' : 'This patch was not made on this phone: Magisk recommends patching on the phone itself.')
        + (match?.magisk_app == null && apk ? `\n\nThe phone has no Magisk app: Magisk ${apk.version} is installed on it first.` : '')
        + '\n\nKeep the USB cable in until it is done. No job can use the phone meanwhile.'
      : `Unroot ${serial}?\n\nThe phone restarts into its bootloader, the untouched original ${pair.partition} for ${pair.build_id} `
        + 'is written to its active slot, and it restarts. Its data and accounts stay. Keep the USB cable in until it is done.',
    { title: action === 'root' ? 'Root this phone?' : 'Unroot this phone?', confirmLabel: action === 'root' ? 'Root' : 'Unroot', variant: 'warning' });
    if (!ok) return;
    try {
      setFlash(await flashPixelImage(serial, pair.id, action));
    } catch (reason) {
      await showAlert(reason instanceof Error ? reason.message : 'Could not start', { title: 'Nothing was flashed', variant: 'warning' });
    }
  };

  // The gallery fix: one setting, which only root may change. Roots only if the phone has no su, and unroots again.
  const fixGallery = async () => {
    if (!match) return;
    const ok = await showConfirm(match.magisk_root
      ? `Turn the gallery markers off on ${serial}?\n\nThe phone has su, so the setting is changed directly. Nothing is flashed.`
      : match.adb_root_possible
      ? `Turn the gallery markers off on ${serial}?\n\nADB restarts as root for this one setting, then restarts as the shell user `
        + 'so jobs can use the phone again. Nothing is flashed. A Wi-Fi debugging connection may need reconnecting.'
      : `Fix the gallery on ${serial}?\n\nOn a phone with many Android users, Android runs out of room for its per-user gallery `
        + 'markers and new photos, videos and screenshots fail for the newest users. One setting turns the markers off, and only root '
        + 'may change it, so the phone is rooted with the matching Magisk patch, the setting is changed, and the original is flashed '
        + 'back: it restarts twice and ends unrooted. Its data and accounts stay.'
        + (match.magisk_app == null && apk ? `\n\nThe phone has no Magisk app: Magisk ${apk.version} is installed on it first.` : '')
        + '\n\nKeep the USB cable in until it is done. No job can use the phone meanwhile.',
    { title: 'Fix the gallery?', confirmLabel: 'Fix gallery', variant: 'warning' });
    if (!ok) return;
    try {
      setFlash(await startGalleryFix(serial));
    } catch (reason) {
      await showAlert(reason instanceof Error ? reason.message : 'Could not start', { title: 'Nothing was changed', variant: 'warning' });
    }
  };

  const restore = async (phone: BootloaderPhone) => {
    const ok = await showConfirm(`Write the untouched original ${phone.pair?.partition} for ${phone.pair?.model} ${phone.pair?.build_id} `
      + `back to ${phone.serial} and restart it? This is the pair this app last flashed on it.`,
    { title: 'Flash the original back?', confirmLabel: 'Flash the original back', variant: 'warning' });
    if (!ok) return;
    try {
      setFlash(await restoreFromBootloader(phone.serial));
    } catch (reason) {
      await showAlert(reason instanceof Error ? reason.message : 'Could not start', { title: 'Nothing was flashed', variant: 'warning' });
    }
  };
  const connected = phones.filter(phone => phone.state === 'device');
  // The check saves a newer Magisk from the phone, so its answer is the freshest.
  const apk = match?.magisk_apk ?? magisk;
  const apkUsable = Boolean(apk?.intact);

  useEffect(() => {
    let current = true;
    setError('');
    fetchPixelImages().then(rows => { if (current) setPairs(rows); })
      .catch(reason => { if (current) setError(String(reason.message || reason)); });
    fetchMagiskApk().then(saved => { if (current) setMagisk(saved); }).catch(() => undefined);
    return () => { current = false; };
  }, [refreshKey, reload]);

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
      if (request.current !== id) return;
      setMatch(result);
      if (!result.matching_ids.length) void showAlert('Not found', { title: 'Not found', variant: 'warning' });
    } catch (reason) {
      if (request.current === id) setError(reason instanceof Error ? reason.message : 'Could not check the phone');
    } finally {
      if (request.current === id) setChecking(false);
    }
  };

  const importFolder = async () => {
    const folder = await pickFolder('Choose a folder with original and Magisk-patched images');
    if (!folder) return;  // cancelled, or not in the desktop app
    setImporting(true);
    try {
      const result = await importPixelImageFolder(folder);
      const plural = (count: number, word: string) => `${count} ${word}${count === 1 ? '' : 's'}`;
      const lines = [
        `${plural(result.imported.length, 'new pair')} imported, ${result.already.length} already saved.`,
        ...result.imported.map(pair => `• ${pair.model} ${pair.build_id} ${pair.partition}${pair.made_on?.length ? ` · made on ${pair.made_on.join(', ')}` : ''}`),
        ...(result.magisk?.kept_new ? [`Magisk app ${result.magisk.version} saved.`] : []),
      ];
      if (result.skipped.length) {
        await showAlert([...lines, '', 'Skipped:', ...result.skipped.slice(0, 20).map(item => `• ${item.file}: ${item.reason}`),
          ...(result.skipped.length > 20 ? [`…and ${result.skipped.length - 20} more`] : [])].join('\n'),
        { title: 'Some images were not imported', variant: 'warning' });
      } else {
        showToast(lines.filter(line => !line.startsWith('•')).join(' '), 'success');
      }
    } catch (reason) {
      await showAlert(reason instanceof Error ? reason.message : 'Could not import the images', { title: 'Not imported', variant: 'warning' });
    } finally {
      setImporting(false);
      setReload(value => value + 1);
    }
  };

  return <div className="space-y-4">
    <div className="flex flex-wrap items-start gap-3">
      <div className="min-w-0 flex-1">
        <h2 className="text-sm font-semibold text-zinc-100">Pixel boot images</h2>
        <p className="mt-1 text-xs text-zinc-400">Original and Magisk-patched images saved in this app. Match by Pixel model and build family, for example CP3A.261005.*.</p>
        <p className="mt-1 text-xs text-zinc-500" title="Root installs this on a phone that has no Magisk app. Put a Magisk APK in the folder you import, or check a phone that has Magisk: the newest one is kept.">
          {apk ? `Magisk app ${apk.version} saved${apk.origin.startsWith('phone ') ? ` from ${apk.origin.slice(6)}` : ''}${apk.intact ? '' : ' · missing or changed, import it again'}`
            : 'No Magisk app saved: put the Magisk APK in the folder you import, or check a phone that has Magisk.'}
        </p>
      </div>
      <Button size="sm" variant="outline" onClick={() => void importFolder()} loading={importing}
        title="Pick a folder: each Magisk patch in it is saved with the untouched original of the same model and build, read from the images themselves, and a Magisk APK in it is saved for Root to install">
        Import folder
      </Button>
    </div>
    {error && <Alert variant="warning">{error}</Alert>}
    <div className="flex flex-wrap items-end gap-3 rounded-panel border border-border bg-surface p-4">
      <Field label="Connected phone" className="min-w-64 flex-1">
        <Select value={serial} onValueChange={setSerial} ariaLabel="Pixel to check" disabled={!connected.length || checking}
          placeholder="Connect a Pixel with USB debugging"
          options={phoneOptions(connected)} />
      </Field>
      <Button size="sm" variant="outline" onClick={() => void check()} loading={checking} disabled={!serial}>
        Check model and build
      </Button>
    </div>
    {flash && <div className="space-y-2 rounded-panel border border-border bg-surface p-4 text-xs" aria-live="polite">
      <div className="flex items-center gap-2">
        {flash.state === 'running' && <Spinner label="Flashing" />}
        <p className="font-medium text-zinc-100">{flash.action === 'gallery' ? 'Fixing the gallery on' : flash.action === 'root' ? 'Rooting' : 'Unrooting'} {flash.phone}: {flash.step}</p>
        <Badge variant={flash.state === 'done' ? 'success' : flash.state === 'failed' ? 'danger' : 'info'}>{flash.state}</Badge>
      </div>
      <ol className="list-decimal space-y-0.5 pl-5 text-zinc-400">{flash.steps.map(step => <li key={step.at}>{step.text}</li>)}</ol>
      {flash.error && <Alert variant="warning">{flash.error}</Alert>}
      {flash.warning && <Alert variant="info">{flash.warning}</Alert>}
      {flash.state === 'done' && !flash.warning && <p className="text-emerald-400">{flash.action === 'gallery'
        ? 'Gallery fixed: new files and screenshots work for every Android user on this phone.'
        : flash.action === 'root' ? 'Rooted: su is on the phone.' : 'Unrooted: the phone runs the original image.'}</p>}
      {flash.state !== 'running' && <Button size="sm" variant="ghost" onClick={() => setFlash(null)}>Close</Button>}
    </div>}
    {inBootloader.map(phone => <Alert key={phone.serial} variant="warning">
      <div className="flex flex-wrap items-center gap-3">
        <span className="flex-1">{phone.serial} is in the bootloader.{phone.pair ? ` This app last wrote ${phone.last_flash?.action === 'root' ? 'the Magisk patch' : 'the original'} for ${phone.pair.model} ${phone.pair.build_id} to it.` : ' This app has not flashed it, so it can\'t restore it.'}</span>
        {phone.can_restore && <Button size="sm" variant="outline" onClick={() => void restore(phone)} disabled={flash?.state === 'running'}>Flash the original back</Button>}
      </div>
    </Alert>)}
    {match && <div className="space-y-2 rounded-panel border border-border p-4 text-xs text-zinc-300" aria-live="polite">
      <p className="font-medium">{match.device.product || 'Unknown Pixel'} · {match.device.build_id || 'Unknown build'} · Android {match.device.android_version || 'unknown'}</p>
      <p>{match.reason}</p>
      <GalleryFixRow match={match} serial={serial} busy={flash?.state === 'running'} canRoot={match.magisk_app != null || apkUsable}
        onFix={() => void fixGallery()} />
      <p className="text-zinc-500">Slot: {match.device.slot || 'unknown'} · Bootloader: {match.device.flash_locked === '0' ? 'unlocked' : match.device.flash_locked === '1' ? 'locked' : 'unknown'} · {match.magisk_root ? 'Rooted (su found)' : 'Not rooted'} · {match.magisk_app != null ? `Magisk app ${(match.magisk_app / 1000).toFixed(1)}` : 'No Magisk app'}{match.usb ? '' : ' · Not on USB'}</p>
    </div>}
    <Alert variant="info">Root and Unroot appear on a pair after Check model and build finds it matches the phone, with an unlocked bootloader, on USB. Only that pair's partition on the phone's active slot is written; data and accounts stay.</Alert>
    {!pairs && !error && <Spinner label="Checking saved images" />}
    {pairs?.length === 0 && <EmptyState title="No Pixel image pairs yet" description="Use Import folder and pick a folder holding the original images and their Magisk patches. Each image's model and build are read from the image itself." />}
    {pairs && pairs.length > 0 && <p className="text-xs text-zinc-500">{pairs.length} image pairs · Pixel 6, 6 Pro, 7, 7 Pro and 8 Pro supported</p>}
    {/* After a check, the pairs that match the phone come first. */}
    {pairs && [...pairs].sort((a, b) => Number(!!match?.matching_ids.includes(b.id)) - Number(!!match?.matching_ids.includes(a.id))).map(pair => <div key={pair.id} className="space-y-2 rounded-panel border border-border bg-surface px-4 py-2.5">
      {/* One line: model · build · partition · size and status. Files, checksums and where the patch
          was made show on hover. */}
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs" title={[
        `Original: ${pair.original.filename} · SHA-256 ${pair.original.sha256}`,
        `Magisk patch: ${pair.patched.filename} · SHA-256 ${pair.patched.sha256}`,
        pair.made_on?.length ? `Patch made on ${pair.made_on.join(', ')}` : '',
        pair.firmware_read ? 'Model and build read from the image' : '',
      ].filter(Boolean).join('\n')}>
        <h3 className="text-sm font-medium text-zinc-100">{pair.model}</h3>
        <span className="select-text text-zinc-400">{pair.build_id}</span>
        <Badge>{pair.partition}</Badge>
        <span className="text-zinc-500">{(pair.original.size / 1024 ** 2).toFixed(0)} MiB</span>
        {pair.integrity_ok
          ? <span className="inline-flex items-center gap-1 text-emerald-400"><Check className="h-3.5 w-3.5" aria-hidden="true" />Verified</span>
          : <Badge variant="danger">Missing or changed image</Badge>}
        {match?.matching_ids.includes(pair.id) && <Badge variant="info">Matches the phone</Badge>}
        {pair.made_on?.includes(serial) && <Badge variant="info">Patch made on this phone</Badge>}
      </div>
      {match && match.serial === serial && match.matching_ids.includes(pair.id) && <div className="flex flex-wrap gap-2">
        {/* One action, by what the phone is now: Root when it has no su, Unroot when it has. */}
        {match.magisk_root
          ? <Button size="sm" variant="outline" onClick={() => void startFlash(pair, 'unroot')} disabled={!match.flashing_available || !match.usb || flash?.state === 'running'}
            title="The phone is rooted: write the untouched original back">Unroot</Button>
          : <Button size="sm" onClick={() => void startFlash(pair, 'root')}
            disabled={!match.flashing_available || !match.usb || flash?.state === 'running' || (match.magisk_app == null && !apkUsable)}
            title={match.magisk_app == null ? 'The phone is not rooted: install the Magisk app, then write this Magisk patch' : 'The phone is not rooted: write this Magisk patch'}>Root</Button>}
        {!match.magisk_root && match.magisk_app == null && !apkUsable
          && <span className="text-xs text-amber-400">The phone has no Magisk app and none is saved: put the Magisk APK in a folder and use Import folder.</span>}
        {!match.usb && <span className="text-xs text-amber-400">Connect the phone with a USB cable to flash it.</span>}
        {!match.bootloader_unlocked && <span className="text-xs text-amber-400">The bootloader is locked; unlocking it wipes the phone, so it is never done here.</span>}
      </div>}
    </div>)}
  </div>;
}

/** Whether the gallery fix is in place on the checked phone, with its button when it is not. */
function GalleryFixRow({ match, serial, busy, canRoot, onFix }: {
  match: PixelImageMatch; serial: string; busy: boolean; canRoot: boolean; onFix: () => void;
}) {
  const state = galleryFixState(match, serial, canRoot);
  if (state.kind === 'hidden') return null;
  if (state.kind === 'fixed') {
    return <p className="inline-flex items-center gap-1 text-emerald-400"><Check className="h-3.5 w-3.5" aria-hidden="true" />Gallery fixed: markers off</p>;
  }
  return <div className="flex flex-wrap items-center gap-2">
    <span className="text-amber-300">Gallery not fixed: with many Android users, new files and screenshots can fail for the newest users.</span>
    <Button size="sm" variant="outline" onClick={onFix} disabled={!state.possible || busy} title={state.how}>Fix gallery</Button>
  </div>;
}
