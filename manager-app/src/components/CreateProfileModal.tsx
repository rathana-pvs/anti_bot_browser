import { ProfileGroupField } from './ProfileGroupField';
import { ProxySpeedTest } from './ProxySpeedTest';
import React, { useEffect, useRef, useState } from 'react';
import { ChevronDown, Cpu, Globe, Loader2, Monitor, Shield, Smartphone, X } from 'lucide-react';
import { fetchProfileDefaults } from '../services/api';
import { BehaviorMode, ProfileCreateRequest, ReelTemplateSelection, RequestedEnvironment, ResourceLimits } from '../types/profile';
import { formatProxyGeography, freeProxies, isPoorProxy, proxyOptionLabel, ProxyItem, usableOn } from '../types/proxy';
import { useProxySourceFilter } from './ProxySourceFilter';
import { centralAutoCity, isCentralAuto, useCentralAuto } from './centralAuto';

/** Free proxies a PC account may use: its source must allow PC accounts. */
const pcProxies = (proxies: ProxyItem[]) => freeProxies(proxies.filter(proxy => usableOn(proxy, 'pc')));
import { SavedProxyCheck } from './SavedProxyCheck';
import { RESOLUTION_OPTIONS, getHostTimezone } from '../services/fingerprintPool';
import { Select } from './ui/Select';
import { useProxyLocationFilter } from './ProxyLocationFilter';
import { useTimezoneConfirmation } from './TimezoneConfirmationDialog';
import { AndroidDevice } from '../types/device';
import { PhoneAccountForm, PhoneAccountRequest } from './devices/PhoneAccountForm';
import { cn } from './ui/cn';

interface CreateProfileModalProps {
  isOpen: boolean;
  onClose: () => void;
  onCreate: (request: ProfileCreateRequest) => Promise<void>;
  existingCount: number;
  /** Names of every existing account, used to block duplicates. */
  existingNames?: string[];
  proxies?: ProxyItem[];
  groups?: string[];
  devices?: AndroidDevice[];
  /** Opens on the phone side with this Android user chosen, as Devices → Create account does. */
  phonePreset?: { serial: string; userId: number } | null;
  onCreatePhone: (serial: string, userId: number | null, request: PhoneAccountRequest) => Promise<void>;
  /** Reloads proxies after a retest saved new results. */
  onProxiesChanged: () => Promise<void> | void;
}

const fallbackEnvironment = (): RequestedEnvironment => ({
  screen_resolution: '1920x1080',
  timezone_policy: 'host',
  timezone: getHostTimezone(),
  language: 'en-US',
  user_agent_policy: 'browser_default',
  user_agent: null,
  rendering_mode: 'host_gpu',
});

export const CreateProfileModal: React.FC<CreateProfileModalProps> = ({
  isOpen, onClose, onCreate, existingCount, existingNames = [], proxies = [], groups = [], devices = [], phonePreset = null, onCreatePhone, onProxiesChanged,
}) => {
  // An account lives on one device for good, so this is the first choice in the dialog.
  const [where, setWhere] = useState<'pc' | 'phone'>('pc');
  const { confirmTimezone, timezoneDialog, awaitingTimezoneConfirmation } = useTimezoneConfirmation();
  const [name, setName] = useState('');
  const [group, setGroup] = useState('');
  const [environment, setEnvironment] = useState<RequestedEnvironment>(fallbackEnvironment);
  const [resources, setResources] = useState<ResourceLimits>({ cpu_limit: 4, memory_mb: 4096 });
  // Not shown when creating: new accounts take the server's defaults, editable later in Settings.
  const [behaviorMode, setBehaviorMode] = useState<BehaviorMode>('medium');
  const [reelTemplate, setReelTemplate] = useState<ReelTemplateSelection>('auto');
  const [cpuOptions, setCpuOptions] = useState([1, 2, 4, 6, 8]);
  const [memoryOptions, setMemoryOptions] = useState([1024, 2048, 3072, 4096, 6144, 8192]);
  const [resolutions, setResolutions] = useState(RESOLUTION_OPTIONS.map((item) => item.value));
  const [networkChoice, setNetworkChoice] = useState(() => pcProxies(proxies).find((proxy) => !isPoorProxy(proxy))?.id || 'direct');
  const networkChoiceRef = useRef(networkChoice);
  const networkTouched = useRef(false);
  const proxiesRef = useRef(proxies);
  proxiesRef.current = proxies;
  const existingCountRef = useRef(existingCount);
  existingCountRef.current = existingCount;
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [customHost, setCustomHost] = useState('');
  const [customPort, setCustomPort] = useState('1080');
  const [customUser, setCustomUser] = useState('');
  const [customPassword, setCustomPassword] = useState('');
  const [isSaving, setIsSaving] = useState(false);
  const [creationStage, setCreationStage] = useState<'timezone' | 'saving'>('timezone');
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    setWhere(phonePreset ? 'phone' : 'pc');
    setName(`Account ${existingCountRef.current + 1}`);
    setGroup('');
    networkTouched.current = false;
    const defaultChoice = pcProxies(proxiesRef.current).find((proxy) => !isPoorProxy(proxy))?.id || 'direct';
    networkChoiceRef.current = defaultChoice;
    setNetworkChoice(defaultChoice);
    setAdvancedOpen(false);
    setCustomHost('');
    setCustomPort('1080');
    setCustomUser('');
    setCustomPassword('');
    setBehaviorMode('medium');
    setReelTemplate('auto');
    setError(null);
    let cancelled = false;
    fetchProfileDefaults()
      .then((defaults) => {
        if (cancelled) return;
        const choice = networkChoiceRef.current;
        const proxy = proxiesRef.current.find((item) => item.id === choice);
        setEnvironment(choice === 'direct' ? defaults.default_environment : {
          ...defaults.default_environment, timezone_policy: 'proxy', timezone: proxy?.timezone || null,
        });
        setResources(defaults.default_resources);
        setBehaviorMode(defaults.default_behavior_mode);
        setReelTemplate(defaults.default_automation.reel_template);
        setCpuOptions(defaults.resource_options.cpu_limits.filter((value) => value <= defaults.resource_options.host_cpu_threads));
        setMemoryOptions(defaults.resource_options.memory_mb.filter((value) => value <= defaults.resource_options.host_memory_mb));
        setResolutions(defaults.supported_resolutions);
      })
      .catch(() => {
        if (cancelled) return;
        setEnvironment({
          ...fallbackEnvironment(),
          ...(networkChoiceRef.current !== 'direct' ? { timezone_policy: 'proxy' as const, timezone: null } : {}),
        });
      });
    return () => { cancelled = true; };
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen || isSaving || networkTouched.current) return;
    const firstAvailable = pcProxies(proxies).find((proxy) => !isPoorProxy(proxy));
    const choice = firstAvailable?.id || 'direct';
    if (choice === networkChoiceRef.current) return;
    networkChoiceRef.current = choice;
    setNetworkChoice(choice);
    setEnvironment((current) => ({
      ...current,
      timezone_policy: choice === 'direct' ? 'host' : 'proxy',
      timezone: choice === 'direct' ? getHostTimezone() : firstAvailable?.timezone || null,
    }));
  }, [isOpen, proxies, isSaving]);

  // The central server's cities, offered even when this PC holds no free proxy from it.
  const central = useCentralAuto('pc', isOpen);
  // Choosing a source moves the choice to that source's best free proxy (or, for the central server, a new one).
  const sourceFilter = useProxySourceFilter(pcProxies(proxies), networkChoice, (inSource, sourceId) => {
    const best = inSource.find((proxy) => !isPoorProxy(proxy)) ?? inSource[0];
    if (!best && sourceId && sourceId === central.source?.id && central.options[0]) { handleNetworkChange(central.options[0].value); return; }
    if (best && !inSource.some((proxy) => proxy.id === networkChoiceRef.current)) handleNetworkChange(best.id);
  }, central.source);
  const autoOptions = !sourceFilter.source || sourceFilter.source === central.source?.id ? central.options : [];
  const location = useProxyLocationFilter(sourceFilter.filtered, networkChoice);

  if (!isOpen) return null;

  // Names are matched case-insensitively and trimmed, so "Account 1" and " account 1 " collide.
  const takenNames = new Set(existingNames.map((value) => value.trim().toLowerCase()));
  const nameExists = name.trim() !== '' && takenNames.has(name.trim().toLowerCase());

  const availableProxies = pcProxies(proxies);
  const selectedProxy = availableProxies.find((proxy) => proxy.id === networkChoice);

  const speedTestNetwork = networkChoice === 'custom'
    ? { mode: 'custom' as const, host: customHost.trim(), port: Number(customPort), username: customUser.trim(), password: customPassword }
    : networkChoice === 'direct'
      ? { mode: 'direct' as const }
      : { mode: 'pool' as const, proxy_id: networkChoice };

  const handleNetworkChange = (choice: string) => {
    networkTouched.current = true;
    networkChoiceRef.current = choice;
    setNetworkChoice(choice);
    if (choice === 'direct') {
      setEnvironment((current) => ({
        ...current, timezone_policy: 'host', timezone: getHostTimezone(),
      }));
    } else if (choice === 'custom') {
      setEnvironment((current) => ({
        ...current, timezone_policy: 'proxy', timezone: null,
      }));
      setCustomHost('');
      setCustomPort('1080');
      setCustomUser('');
      setCustomPassword('');
    } else {
      const proxy = availableProxies.find((item) => item.id === choice);
      setEnvironment((current) => ({
        ...current, timezone_policy: 'proxy', timezone: proxy?.timezone || null,
      }));
    }
  };

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (isSaving) return;
    setError(null);
    if (nameExists) {
      setError(`An account named “${name.trim()}” already exists. Choose a different name.`);
      return;
    }
    setCreationStage('timezone');
    setIsSaving(true);
    try {
      let poolChoice = networkChoice;
      if (isCentralAuto(poolChoice)) {
        // Lease it now; keep it chosen, so trying again after an error uses this proxy instead of leasing another.
        poolChoice = await central.resolve(poolChoice);
        networkChoiceRef.current = poolChoice;
        setNetworkChoice(poolChoice);
      }
      const network: ProfileCreateRequest['network'] = networkChoice === 'direct'
        ? { mode: 'direct' }
        : networkChoice === 'custom'
          ? {
              mode: 'custom', host: customHost.trim(), port: Number(customPort),
              username: customUser.trim(), password: customPassword,
            }
          : { mode: 'pool', proxy_id: poolChoice };
      const confirmedEnvironment = await confirmTimezone(environment, network);
      if (!confirmedEnvironment) return;
      setEnvironment(confirmedEnvironment);
      setCreationStage('saving');
      await onCreate({
        name: name.trim(), group: group.trim(), network, requested_environment: confirmedEnvironment, resources,
        behavior_mode: behaviorMode,
        automation: { reel_template: reelTemplate },
      });
      onClose();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not create profile');
    } finally {
      setIsSaving(false);
    }
  };

  // A pool proxy checked on the Proxies page is not tested again; only its saved result is used.
  const savedCheck = selectedProxy?.geo_source === 'proxy_exit_lookup';
  const quick = networkChoice === 'direct' || savedCheck;
  const progressMessage = awaitingTimezoneConfirmation
    ? 'Waiting for timezone confirmation…'
    : creationStage === 'timezone'
      ? networkChoice === 'direct' ? 'Detecting your computer’s timezone…' : savedCheck ? 'Using the proxy’s saved check…' : 'Detecting timezone from the proxy’s exit IP…'
      : quick ? 'Creating account…' : 'Checking the proxy and creating account…';

  return (
    <>
    {timezoneDialog}
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm">
      <div className="flex max-h-[90vh] w-full max-w-lg flex-col overflow-hidden rounded-xl border border-border bg-surface shadow-2xl">
        <div className="flex items-center justify-between border-b border-border px-5 py-4">
          <div>
            <h2 className="text-sm font-semibold text-zinc-100">New account</h2>
            <p className="mt-0.5 text-[11px] text-zinc-500">One account, one device, one proxy.</p>
          </div>
          <button type="button" disabled={isSaving} onClick={onClose} aria-label="Close create profile" className="text-zinc-400 hover:text-white disabled:opacity-40"><X className="h-4 w-4" /></button>
        </div>

        <div className="space-y-1.5 border-b border-border px-5 py-3 text-xs">
          <p className="font-medium text-zinc-400">Where does this account live?</p>
          <div role="radiogroup" aria-label="Device" className="grid grid-cols-2 gap-2">
            {([
              { value: 'pc' as const, icon: Monitor, label: 'This PC', hint: 'Browser container', tone: 'text-violet-300' },
              { value: 'phone' as const, icon: Smartphone, label: 'Phone', hint: 'An Android user', tone: 'text-teal-300' },
            ]).map(option => <button key={option.value} type="button" role="radio" aria-checked={where === option.value} disabled={isSaving}
              onClick={() => setWhere(option.value)}
              className={cn('flex items-center gap-2 rounded-lg border p-2.5 text-left transition-colors disabled:opacity-50',
                where === option.value ? 'border-blue-600 bg-blue-950/30' : 'border-zinc-800 hover:border-zinc-700')}>
              <option.icon className={cn('h-4 w-4 shrink-0', option.tone)} aria-hidden="true" />
              <span><span className="block font-medium text-zinc-100">{option.label}</span><span className="block text-[11px] text-zinc-500">{option.hint}</span></span>
            </button>)}
          </div>
          <p className="text-[11px] text-zinc-500">This can’t be changed later. Moving means a new account and a fresh login.</p>
        </div>

        {where === 'phone'
          ? <PhoneAccountForm key={phonePreset ? `${phonePreset.serial}:${phonePreset.userId}` : 'phone'} devices={devices} preset={phonePreset}
            proxies={proxies} groups={groups} existingNames={existingNames} onCancel={onClose} onProxiesChanged={onProxiesChanged}
            onCreate={async (serial, userId, request) => { await onCreatePhone(serial, userId, request); onClose(); }} />
          :

        <form onSubmit={submit} aria-busy={isSaving && !awaitingTimezoneConfirmation} className="flex min-h-0 flex-1 flex-col">
          <div className="flex-1 space-y-4 overflow-y-auto p-5 text-xs">
            <fieldset disabled={isSaving} className="contents space-y-4">
            <label className="block text-zinc-400">
              <span className="mb-1.5 block font-medium">Account name</span>
              <input required value={name} onChange={(e) => setName(e.target.value)} aria-invalid={nameExists}
                className={cn('w-full rounded-md border bg-zinc-950 px-3 py-2 text-zinc-100 focus:outline-none',
                  nameExists ? 'border-red-800 focus:border-red-600' : 'border-zinc-800 focus:border-zinc-600')} />
              {nameExists && <span className="mt-1.5 block text-[11px] text-red-300">This name is already used by another account. Pick a unique name.</span>}
            </label>

            <ProfileGroupField value={group} onChange={setGroup} groups={groups} />
          {networkChoice === 'direct' && environment.timezone_policy === 'manual' && (
            <label className="block text-xs text-zinc-400">Confirmed timezone
              <input required value={environment.timezone || ''}
                onChange={(event) => setEnvironment({ ...environment, timezone: event.target.value })}
                className="mt-1 w-full rounded border border-zinc-800 bg-zinc-900 px-2.5 py-2 text-zinc-100" />
            </label>
          )}
            <div className="space-y-3 rounded-lg border border-zinc-800 bg-zinc-950 p-3">
              <div className="flex items-center gap-1.5 font-medium text-zinc-300"><Globe className="h-3.5 w-3.5" />Network</div>
              {sourceFilter.controls({ icon: true })}
              {location.controls({ icon: true })}
              <Select value={networkChoice} onValueChange={handleNetworkChange}
                ariaLabel="Network connection"
                options={[
                  ...location.filtered.map((proxy) => ({ value: proxy.id, label: proxyOptionLabel(proxy) })),
                  ...autoOptions,
                  { value: 'custom', label: 'Custom proxy' },
                  { value: 'direct', label: 'Direct connection' },
                ]} />
              {selectedProxy && (
                <p className="text-[11px] text-zinc-400">{formatProxyGeography(selectedProxy)}</p>
              )}
              {isCentralAuto(networkChoice) && (
                <p className="text-[11px] text-zinc-400">When you create the account, the app gets a free {centralAutoCity(networkChoice)} proxy from the central server and uses it. The time zone comes from that proxy.</p>
              )}
              {selectedProxy && isPoorProxy(selectedProxy) && (
                <p className="text-[11px] text-amber-300">This proxy failed its last speed check (below 1 Mbps or the test failed). Pick a Good one if you can.</p>
              )}
              {networkChoice === 'custom' && (
                <div className="grid grid-cols-3 gap-2">
                  <input required value={customHost} onChange={(e) => setCustomHost(e.target.value)} placeholder="Proxy host"
                    className="col-span-2 rounded border border-zinc-800 bg-zinc-900 px-2.5 py-2 text-zinc-100" />
                  <input required type="number" min={1} max={65535} value={customPort} onChange={(e) => setCustomPort(e.target.value)}
                    className="rounded border border-zinc-800 bg-zinc-900 px-2.5 py-2 text-zinc-100" />
                  <input value={customUser} onChange={(e) => setCustomUser(e.target.value)} placeholder="Username"
                    className="rounded border border-zinc-800 bg-zinc-900 px-2.5 py-2 text-zinc-100" />
                  <input type="password" value={customPassword} onChange={(e) => setCustomPassword(e.target.value)} placeholder="Password"
                    className="rounded border border-zinc-800 bg-zinc-900 px-2.5 py-2 text-zinc-100" />
                </div>
              )}
              {selectedProxy && <SavedProxyCheck proxy={selectedProxy} disabled={isSaving} onRetested={onProxiesChanged} />}
              {networkChoice === 'custom' && <ProxySpeedTest key={JSON.stringify(speedTestNetwork)} network={speedTestNetwork} disabled={isSaving} />}
            </div>

            <div className="overflow-hidden rounded-lg border border-zinc-800 bg-zinc-950">
              <button type="button" onClick={() => setAdvancedOpen((open) => !open)}
                aria-expanded={advancedOpen} aria-controls="create-profile-advanced"
                className="flex w-full items-center justify-between gap-3 px-3 py-3 text-left text-zinc-300 hover:bg-zinc-900 disabled:opacity-50">
                <span>
                  <span className="block font-medium">Advanced settings</span>
                  <span className="mt-1 block text-[11px] text-zinc-500">Resources and browser environment</span>
                </span>
                <ChevronDown aria-hidden="true" className={`h-4 w-4 shrink-0 transition-transform ${advancedOpen ? 'rotate-180' : ''}`} />
              </button>
              <div id="create-profile-advanced" hidden={!advancedOpen} className="space-y-3 border-t border-zinc-800 p-3">
                <div className="space-y-3 rounded-lg border border-zinc-800 bg-zinc-950 p-3">
                  <div className="flex items-center gap-1.5 font-medium text-zinc-300"><Cpu className="h-3.5 w-3.5" />Container resource limits</div>
                  <div className="grid grid-cols-2 gap-2">
                    <label className="text-zinc-500">CPU quota
                      <Select value={String(resources.cpu_limit)} onValueChange={(value) => setResources((current) => ({ ...current, cpu_limit: Number(value) }))}
                        ariaLabel="CPU quota" className="mt-1 min-h-8 py-1.5"
                        options={cpuOptions.map((value) => ({ value: String(value), label: `${value} vCPU` }))} />
                    </label>
                    <label className="text-zinc-500">Memory ceiling
                      <Select value={String(resources.memory_mb)} onValueChange={(value) => setResources((current) => ({ ...current, memory_mb: Number(value) }))}
                        ariaLabel="Memory ceiling" className="mt-1 min-h-8 py-1.5"
                        options={memoryOptions.map((value) => ({ value: String(value), label: `${value / 1024} GiB` }))} />
                    </label>
                  </div>
                  <p className="text-[10px] leading-relaxed text-zinc-500">Limits are maximums, not reserved resources. Default: 4 vCPU and 4 GiB.</p>
                </div>

                <div className="space-y-3 rounded-lg border border-zinc-800 bg-zinc-950 p-3">
                  <div className="flex items-center gap-1.5 font-medium text-zinc-300"><Monitor className="h-3.5 w-3.5" />Browser environment</div>
                  <div className="grid grid-cols-2 gap-2">
                    <label className="text-zinc-500">Display resolution
                      <Select value={environment.screen_resolution}
                        onValueChange={(value) => setEnvironment((current) => ({ ...current, screen_resolution: value }))}
                        ariaLabel="Display resolution" className="mt-1 min-h-8 py-1.5"
                        options={resolutions.map((resolution) => ({ value: resolution, label: resolution }))} />
                    </label>
                    <label className="text-zinc-500">Language
                      <input value={environment.language}
                        onChange={(e) => setEnvironment((current) => ({ ...current, language: e.target.value }))}
                        className="mt-1 w-full rounded border border-zinc-800 bg-zinc-900 px-2 py-1.5 text-zinc-200" />
                    </label>
                    <label className="text-zinc-500">User agent
                      <div className="mt-1 rounded border border-zinc-800 bg-zinc-900 px-2 py-1.5 text-zinc-300">Browser managed</div>
                    </label>
                    <label className="text-zinc-500">Rendering
                      <Select value={environment.rendering_mode}
                        onValueChange={(value) => setEnvironment((current) => ({ ...current, rendering_mode: value as RequestedEnvironment['rendering_mode'] }))}
                        ariaLabel="Rendering mode" className="mt-1 min-h-8 py-1.5"
                        options={[{ value: 'host_gpu', label: 'Host GPU' }, { value: 'software', label: 'Software rendering' }]} />
                    </label>
                  </div>
                  <p className="flex gap-1.5 text-[10px] leading-relaxed text-zinc-500">
                    <Shield className="mt-0.5 h-3 w-3 shrink-0" />Only settings applied at container startup are configurable here. Runtime measurements appear separately in the inspector.
                  </p>
                </div>
              </div>
            </div>
            {error && <p className="rounded border border-red-900/50 bg-red-950/30 p-2 text-red-300">{error}</p>}
            </fieldset>
          </div>
          <div className="space-y-3 border-t border-border px-5 py-3">
            {isSaving && (
              <div role="status" aria-live="polite" className="flex items-start gap-2 rounded-lg border border-blue-900/60 bg-blue-950/30 p-3 text-xs text-blue-200">
                {!awaitingTimezoneConfirmation && <Loader2 aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 animate-spin" />}
                <div>
                  <p className="font-medium">{progressMessage}</p>
                  {!awaitingTimezoneConfirmation && <p className="mt-1 text-[11px] text-blue-200/70">{quick ? 'Please wait while the account is prepared.' : 'Please wait. Proxy checks may take a few moments.'}</p>}
                </div>
              </div>
            )}
            <div className="flex justify-end gap-2">
              <button type="button" disabled={isSaving} onClick={onClose} className="rounded border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-zinc-300 disabled:opacity-40">Cancel</button>
              <button disabled={isSaving || nameExists} type="submit" className="flex items-center gap-2 rounded bg-white px-4 py-1.5 font-semibold text-zinc-950 disabled:opacity-50">
                {isSaving && !awaitingTimezoneConfirmation && <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />}
                {isSaving ? awaitingTimezoneConfirmation ? 'Confirm timezone…' : creationStage === 'timezone' ? 'Checking timezone…' : 'Creating…' : 'Create account'}
              </button>
            </div>
          </div>
        </form>}
      </div>
    </div>
    </>
  );
};
