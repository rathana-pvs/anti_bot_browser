import { useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, FileText, Paperclip, Play, Trash2, Users, X } from 'lucide-react';
import { ReadMorePanel } from './ReadMorePanel';
import type { ReadMoreDraft, ReelSource } from '../services/websites';
import { CaptionHookEditor, HookDraft } from './CaptionHookEditor';
import type { LightboxMedia } from './MediaLightbox';
import type { Profile } from '../types/profile';
import { getSharedMediaUrl } from '../services/api';
import { Checkbox } from './ui/Checkbox';
import { Select } from './ui/Select';
import { setIds, useRangeSelect } from '../hooks/useRangeSelect';
import { SharedText, captionOf, captionSource, commentOf } from './batchItems';

export interface DraftPostRow {
  id: string;
  type: 'photo' | 'reel' | 'live';
  media_file: string;
  media_name: string;
  preview_url?: string;
  title?: string;
  pinned_comment?: string;
  end_after_comment?: boolean;
  caption: string;
  first_comment: string;
  hook?: HookDraft;
  readMore?: ReadMoreDraft;
  reelSource?: ReelSource;
}

type Filter = 'all' | 'attention' | 'own' | 'unused';

interface BatchItemListProps {
  posts: DraftPostRow[];
  shared: SharedText;
  liveMode: boolean;
  oneEach: boolean;
  hasAccounts: boolean;
  assignment: Record<string, string[]>;
  profileName: (id: string) => string;
  targetProfiles: Profile[];
  isUploading: boolean;
  isSubmitting: boolean;
  /** What stops this item from going out as it is, or null. */
  issueOf: (post: DraftPostRow) => string | null;
  onUpdate: (id: string, updates: Partial<DraftPostRow>) => void;
  onUpdateMany: (ids: string[], updates: Partial<DraftPostRow>) => void;
  onRemove: (ids: string[]) => void;
  onRemoveMedia: (id: string) => void;
  onAttach: (id: string, file: File) => void;
  onPreview: (media: LightboxMedia) => void;
  /** Captions from a file, for these items (all of them when none are given). */
  onCaptionFile: (file: File, ids: string[]) => void;
}

const isVideo = (post: DraftPostRow) => post.type !== 'photo' || /\.(mp4|mov|webm)$/i.test(post.media_file);

/** A thumbnail that loads its media only once scrolled near, so a list of 100+ videos stays quick. */
function LazyThumb({ post, size, onOpen }: { post: DraftPostRow; size: 'sm' | 'md'; onOpen: () => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  const [near, setNear] = useState(false);
  useEffect(() => {
    if (near || !ref.current) return;
    if (typeof IntersectionObserver === 'undefined') { setNear(true); return; }
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) { setNear(true); observer.disconnect(); }
    }, { rootMargin: '300px' });
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, [near]);
  const url = post.preview_url || getSharedMediaUrl(post.media_file);
  const video = isVideo(post);
  return (
    <button ref={ref} type="button" onClick={onOpen} title="Preview"
      className={`relative shrink-0 overflow-hidden rounded-lg bg-black border ${video ? 'border-purple-800/70 hover:ring-purple-500' : 'border-blue-800/70 hover:ring-blue-500'} hover:ring-2 transition-all flex items-center justify-center ${size === 'sm' ? 'w-8 h-8' : 'w-16 h-16'}`}>
      {near && (video
        ? <video src={url} className="w-full h-full object-cover opacity-75" preload="metadata" muted />
        : <img src={url} alt="" loading="lazy" className="w-full h-full object-cover" onError={e => { (e.target as HTMLElement).style.display = 'none'; }} />)}
      {video && <span className="absolute inset-0 flex items-center justify-center bg-black/35"><Play className="w-3.5 h-3.5 text-white fill-white" /></span>}
    </button>
  );
}

export function BatchItemList(props: BatchItemListProps) {
  const { posts, shared, liveMode, oneEach, hasAccounts, assignment, profileName, issueOf } = props;
  const [filter, setFilter] = useState<Filter>('all');
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const captionFile = useRef<HTMLInputElement>(null);
  const fileTargets = useRef<string[]>([]);

  // Items removed elsewhere (Clear all, a created batch) leave the selection too.
  useEffect(() => {
    const ids = new Set(posts.map(p => p.id));
    setSelected(current => [...current].every(id => ids.has(id)) ? current : new Set([...current].filter(id => ids.has(id))));
  }, [posts]);

  const unused = (post: DraftPostRow) => oneEach && hasAccounts && !assignment[post.id]?.length;
  const issues = useMemo(() => new Map(posts.map(p => [p.id, issueOf(p)])), [posts, issueOf]);
  const attentionCount = posts.filter(p => issues.get(p.id)).length;
  const unusedCount = posts.filter(unused).length;
  const shown = posts.filter(post => filter === 'all' ? true
    : filter === 'attention' ? Boolean(issues.get(post.id))
    : filter === 'own' ? captionSource(post, shared) === 'own'
    : unused(post));
  const shownIds = shown.map(p => p.id);
  const pick = useRangeSelect(shownIds, (ids, on) => setSelected(current => setIds(current, ids, on)));
  const picked = posts.filter(p => selected.has(p.id)).map(p => p.id);
  const allShownPicked = shownIds.length > 0 && shownIds.every(id => selected.has(id));
  const someShownPicked = shownIds.some(id => selected.has(id));
  const toggleOpen = (id: string) => setOpen(current => setIds(current, [id], !current.has(id)));

  const chooseCaptionFile = (ids: string[]) => {
    fileTargets.current = ids;
    captionFile.current?.click();
  };
  const filterOptions = [
    { value: 'all', label: `All ${posts.length}` },
    { value: 'attention', label: `Need attention (${attentionCount})` },
    { value: 'own', label: 'Own caption' },
    ...(oneEach ? [{ value: 'unused', label: `Not used (${unusedCount})` }] : []),
  ];
  const preview = (post: DraftPostRow) => props.onPreview({
    url: post.preview_url || getSharedMediaUrl(post.media_file), type: isVideo(post) ? 'reel' : 'photo',
    name: post.media_name || post.media_file, caption: captionOf(post, shared), comment: commentOf(post, shared),
  });
  const accountsLabel = (post: DraftPostRow) => {
    if (!oneEach) return 'Every account';
    if (!hasAccounts) return '—';
    const ids = assignment[post.id] || [];
    if (!ids.length) return 'Not used';
    return ids.slice(0, 2).map(profileName).join(', ') + (ids.length > 2 ? ` +${ids.length - 2}` : '');
  };

  return (
    <div className="rounded-xl border border-zinc-800/80 bg-zinc-900/60">
      <input ref={captionFile} type="file" accept=".txt,.csv,text/plain,text/csv" className="hidden"
        onChange={e => { const file = e.currentTarget.files?.[0]; e.currentTarget.value = ''; if (file) props.onCaptionFile(file, fileTargets.current); }} />

      {/* Toolbar, or what to do with the selected items */}
      <div className="flex flex-wrap items-center gap-2 border-b border-zinc-800/80 px-3 py-1.5">
        <Checkbox ariaLabel="Select all shown items" checked={allShownPicked ? true : someShownPicked ? 'indeterminate' : false}
          onCheckedChange={on => setSelected(current => setIds(current, shownIds, on))} />
        {picked.length ? <>
          <span className="text-xs text-blue-300">{picked.length} selected</span>
          {!liveMode && <Select value="" placeholder="Set type" ariaLabel="Set the type of the selected items" className="w-28 min-h-7 text-xs"
            options={[{ value: 'reel', label: 'Reel' }, { value: 'photo', label: 'Feed post' }]}
            onValueChange={value => props.onUpdateMany(picked, { type: value as DraftPostRow['type'] })} />}
          {!liveMode && <>
            <button type="button" onClick={() => props.onUpdateMany(picked, { caption: '' })} className="rounded-lg border border-zinc-700 px-2 py-1 text-xs text-zinc-300 hover:bg-zinc-800">Use caption for all</button>
            <button type="button" onClick={() => props.onUpdateMany(picked, { first_comment: '' })} className="rounded-lg border border-zinc-700 px-2 py-1 text-xs text-zinc-300 hover:bg-zinc-800">Use comment for all</button>
            <button type="button" onClick={() => chooseCaptionFile(picked)} className="rounded-lg border border-zinc-700 px-2 py-1 text-xs text-zinc-300 hover:bg-zinc-800 flex items-center gap-1"><FileText className="w-3.5 h-3.5" />Captions from file</button>
          </>}
          <button type="button" onClick={() => { props.onRemove(picked); setSelected(new Set()); }} className="rounded-lg border border-red-900/70 px-2 py-1 text-xs text-red-300 hover:bg-red-950/50 flex items-center gap-1"><Trash2 className="w-3.5 h-3.5" />Remove</button>
          <button type="button" onClick={() => setSelected(new Set())} aria-label="Clear the selection" className="ml-auto p-1 text-zinc-500 hover:text-zinc-200"><X className="w-4 h-4" /></button>
        </> : <>
          <span className="text-xs text-zinc-400">
            {posts.length} {posts.length === 1 ? 'item' : 'items'}
            {attentionCount > 0 && <span className="text-amber-300"> · {attentionCount} need attention</span>}
            {unusedCount > 0 && <span className="text-zinc-500"> · {unusedCount} not used</span>}
          </span>
          <div className="ml-auto flex items-center gap-2">
            {!liveMode && <button type="button" onClick={() => chooseCaptionFile([])} title="A .txt file with one caption per line (or captions between --- lines), or a CSV with file and caption columns"
              className="rounded-lg border border-zinc-700 px-2 py-1 text-xs text-zinc-300 hover:bg-zinc-800 flex items-center gap-1"><FileText className="w-3.5 h-3.5" />Captions from file</button>}
            <Select value={filter} ariaLabel="Show items" className="w-44 min-h-7 text-xs" options={filterOptions} onValueChange={value => setFilter(value as Filter)} />
          </div>
        </>}
      </div>

      {shown.length === 0 && <p className="px-3 py-6 text-center text-xs text-zinc-500">No items match this filter.</p>}
      {/* Only the list scrolls, so the toolbar and the settings above stay in view. */}
      <ul className="max-h-[60vh] overflow-y-auto overscroll-contain">
        {shown.map(post => {
          const index = posts.indexOf(post);
          const source = captionSource(post, shared);
          const issue = issues.get(post.id);
          const expanded = open.has(post.id);
          return (
            <li key={post.id} className="border-b border-zinc-800/60 last:border-b-0">
              <div className={`flex items-center gap-2.5 px-3 py-1 ${selected.has(post.id) ? 'bg-blue-500/5' : 'hover:bg-zinc-800/30'}`}>
                <Checkbox ariaLabel={`Select item ${index + 1}`} checked={selected.has(post.id)} onCheckedChange={(on, change) => pick(post.id, on, change.shiftKey)} />
                <span className="w-7 shrink-0 text-right font-mono text-[10px] text-zinc-500">{index + 1}</span>
                {post.media_file ? <LazyThumb post={post} size="sm" onOpen={() => preview(post)} />
                  : <span className="w-8 h-8 shrink-0 rounded-lg border border-dashed border-zinc-700" />}
                <button type="button" onClick={() => toggleOpen(post.id)} aria-expanded={expanded} className="min-w-[8rem] flex-1 text-left">
                  <span className="block truncate text-xs text-zinc-200">{post.type === 'live' ? (post.title || post.media_name || 'Live video') : post.media_name || post.media_file || 'Text post'}</span>
                  <span className="block truncate text-[11px] text-zinc-500">
                    {post.type === 'live' ? 'Live' : post.type === 'reel' ? 'Reel' : 'Feed post'} · {source === 'own' ? captionOf(post, shared) : source === 'shared' ? 'Caption for all' : 'No caption'}
                  </span>
                </button>
                <span className="hidden xl:flex w-36 shrink-0 items-center gap-1 truncate text-[11px] text-zinc-400"><Users className="w-3 h-3 shrink-0 text-blue-400" /><span className="truncate">{accountsLabel(post)}</span></span>
                <span className={`hidden lg:inline-block w-14 shrink-0 text-[11px] ${source === 'own' ? 'text-blue-300' : source === 'shared' ? 'text-zinc-400' : 'text-zinc-600'}`}>
                  {source === 'own' ? 'Own' : source === 'shared' ? 'Shared' : '—'}
                </span>
                <span title={issue || undefined} className={`w-20 shrink-0 truncate text-right text-[11px] ${issue ? 'text-amber-300' : unused(post) ? 'text-zinc-500' : 'text-emerald-400'}`}>
                  {issue ? 'Needs attention' : unused(post) ? 'Not used' : 'Ready'}
                </span>
                <button type="button" onClick={() => toggleOpen(post.id)} aria-label={expanded ? 'Close the editor' : 'Edit this item'} className="p-1 text-zinc-500 hover:text-zinc-200">
                  {expanded ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                </button>
                <button type="button" onClick={() => props.onRemove([post.id])} aria-label="Remove this item" className="p-1 text-zinc-500 hover:text-red-400"><Trash2 className="w-4 h-4" /></button>
              </div>
              {expanded && <ItemEditor {...props} post={post} index={index} issue={issue} preview={() => preview(post)} />}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function ItemEditor({ post, index, issue, preview, posts, shared, liveMode, oneEach, isUploading, isSubmitting, targetProfiles, onUpdate, onRemoveMedia, onAttach }:
  BatchItemListProps & { post: DraftPostRow; index: number; issue: string | null | undefined; preview: () => void }) {
  const caption = captionOf(post, shared);
  const sharedCaption = post.type !== 'live' && shared.caption.trim();
  return (
    <div className="space-y-3 border-t border-zinc-800/60 bg-zinc-950/30 px-3 py-3 sm:pl-12">
      {issue && <p className="text-[11px] text-amber-300">{issue}</p>}
      <div className="flex items-center gap-2">
        <Select value={post.type} ariaLabel={`Item ${index + 1} type`} className="w-28 min-h-7 text-xs"
          disabled={liveMode} options={liveMode ? [{ value: 'live', label: 'Live' }] : [{ value: 'photo', label: 'Feed post' }, { value: 'reel', label: 'Reel' }]}
          onValueChange={value => onUpdate(post.id, { type: value as DraftPostRow['type'], ...(value === 'live' ? { caption: '', first_comment: '' } : {}) })} />
        {post.media_file
          ? <span className="truncate font-mono text-[11px] text-zinc-400">{post.media_name || post.media_file}</span>
          : <span className="text-[11px] font-medium text-amber-400/90">No media attached</span>}
      </div>
      <div className="flex gap-3">
        <div className="shrink-0">
          {post.media_file ? (
            <div className="relative">
              <LazyThumb post={post} size="md" onOpen={preview} />
              <button type="button" onClick={() => onRemoveMedia(post.id)} title="Remove attached media"
                className="absolute -top-1.5 -right-1.5 w-4 h-4 rounded-full bg-red-600 hover:bg-red-500 text-white flex items-center justify-center text-[10px] shadow">×</button>
            </div>
          ) : (
            <label className="w-16 h-16 rounded-xl border border-dashed border-zinc-700 hover:border-blue-500 bg-zinc-950/60 hover:bg-zinc-800 text-zinc-400 hover:text-zinc-200 cursor-pointer flex flex-col items-center justify-center transition-all p-1 text-center">
              <Paperclip className="w-4 h-4 text-blue-400 mb-0.5" />
              <span className="text-[9px] font-medium leading-tight">Attach</span>
              <input type="file" accept={liveMode ? '.mp4,.mov,.webm' : 'image/*,video/mp4,video/quicktime,video/webm'} className="hidden" disabled={isUploading}
                onChange={e => e.target.files?.[0] && onAttach(post.id, e.target.files[0])} />
            </label>
          )}
        </div>

        {post.type === 'live' ? <div className="flex-1 space-y-2">
          <input aria-label="Live title" value={post.title || ''} maxLength={255}
            onChange={e => onUpdate(post.id, { title: e.target.value })} placeholder="Live title"
            className="w-full px-3 py-2 text-xs rounded-lg bg-zinc-950 border border-zinc-800 text-white focus:outline-none focus:border-rose-500" />
          <textarea aria-label="Live caption" value={post.caption} maxLength={5000} rows={3}
            onChange={e => onUpdate(post.id, { caption: e.target.value })} placeholder="Live caption"
            className="w-full px-3 py-2 text-xs rounded-lg bg-zinc-950 border border-zinc-800 text-white focus:outline-none focus:border-rose-500 resize-none" />
          <details className="text-xs text-zinc-400">
            <summary className="cursor-pointer">Comment after Live (optional)</summary>
            <textarea aria-label="Comment after Live" value={post.pinned_comment || ''} maxLength={1000} rows={2}
              onChange={e => onUpdate(post.id, { pinned_comment: e.target.value, ...(!e.target.value.trim() ? { end_after_comment: false } : {}) })} placeholder="Comment to post after Live ends"
              className="mt-2 w-full px-3 py-2 rounded-lg bg-zinc-950 border border-zinc-800 text-white focus:outline-none focus:border-rose-500 resize-none" />
            <p className="mt-1 text-[11px] text-zinc-500">Live ends first, then the comment is posted and checked. The container closes before the job succeeds.</p>
          </details>
          <p className="text-xs text-zinc-500">Added to Facebook before streaming. Choose the broadcast destination in Live Producer.</p>
        </div> : <div className="flex-1 space-y-2">
          <textarea value={post.caption} aria-label={`Item ${index + 1} caption`} rows={2}
            onChange={e => onUpdate(post.id, { caption: e.target.value })}
            placeholder={sharedCaption ? `Uses the caption for all: ${caption.slice(0, 120)}` : post.type === 'reel' ? 'Reel caption & hashtags (#reels #viral)...' : "Post caption: What's on your mind?..."}
            className="w-full px-3 py-2 text-xs rounded-lg bg-zinc-950 border border-zinc-800 text-white placeholder-zinc-500 focus:outline-none focus:border-blue-500 resize-none font-sans" />
          {/* These do not apply with their replacements on; a hook already on stays visible so it can be turned off. */}
          {(post.hook?.enabled || !(post.readMore?.enabled || post.readMore?.uniqueCaptions)) && <CaptionHookEditor caption={caption} media={post.media_file} type={post.type}
            value={post.hook} recentHooks={posts.filter(p => p.id !== post.id && p.hook?.approval).map(p => p.hook?.selected || '')}
            onChange={hook => onUpdate(post.id, { hook })} />}
          {!post.readMore?.enabled && <div className="flex items-center gap-2">
            <span className="text-[11px] text-zinc-500 whitespace-nowrap">1st Comment Link:</span>
            <input type="url" value={post.first_comment} aria-label={`Item ${index + 1} first comment`}
              onChange={e => onUpdate(post.id, { first_comment: e.target.value })}
              placeholder={shared.comment.trim() ? `Uses the comment for all: ${shared.comment.trim()}` : 'https://example.com/guide (optional destination link)'}
              className="flex-1 px-2.5 py-1 text-[11px] rounded bg-zinc-950 border border-zinc-800 text-zinc-300 placeholder-zinc-600 focus:outline-none focus:border-blue-500" />
          </div>}
        </div>}
      </div>
      {/* With One item each, a Read more already on stays visible so it can be turned off. */}
      {(!oneEach || post.readMore?.enabled || post.readMore?.uniqueCaptions) && <ReadMorePanel value={post.readMore} onChange={readMore => onUpdate(post.id, { readMore })}
        type={post.type} media={post.media_file} caption={caption} disabled={isSubmitting} reelSource={post.reelSource}
        profiles={targetProfiles} />}
    </div>
  );
}
