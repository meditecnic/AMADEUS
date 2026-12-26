// The memory page: the workstation turned to its past. The same three columns stay where they were — the days where
// the conversation list was, a page of what was said where the conversation was, the shape of time where her figure
// stood — so going in and coming back never moves the lines you were looking at.
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type RefObject } from 'react';
import './archive.css';
import './memory.css';

import { PresencePopover } from '../design-system/PresencePopover';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { PencilRing } from '../workstation/TitleStrip';
import { ArchiveView } from './ArchiveView';
import { createArchiveModule, type ArchiveModule } from './archiveState';
import { copy } from './copy';
import { chartScopeKey, type ChartScope } from './scope';
import type { IdentityMode, Worldline } from './types';
import { VoicesView, type VoicePlayer } from './VoicesView';
import { Words, type WordsControl } from './Words';

/** Opened from a chat mark: the records it names (`select` first), and when the turn that referenced them ran. */
export type MemoryLink = {
  select: readonly string[];
  mark: readonly string[];
  hintAt: number | null;
};

export type MemorySpaceProps = {
  sessionId: string;
  chatWorldline: Worldline;
  chatIdentityMode: IdentityMode;
  onClose: () => void;
  /** Lets the header's memory key leave through the same unsaved-draft guard as Esc. */
  controlRef?: RefObject<MemorySpaceControl | null>;
  link?: MemoryLink | null;
  voice?: VoicePlayer;
  /** Kept for the slot's signature; a return visit opens on the page it left, so there is no separate entrance. */
  revisit?: boolean;
};

export type MemorySpaceControl = { requestClose: () => void };

export type MemorySpaceMode = 'words' | 'archive' | 'voices';

const SCOPES: Array<{ worldline: Worldline; identityMode: IdentityMode }> = [
  { identityMode: 'self', worldline: 'steins_gate' }, { identityMode: 'okabe', worldline: 'steins_gate' },
  { identityMode: 'self', worldline: 'beta' }, { identityMode: 'okabe', worldline: 'beta' },
];

const noopSubscribe = () => () => undefined;
const NO_PLAYER: VoicePlayer = { keptId: null, heard: false, play: () => undefined, stop: () => undefined };
const scopeLabel = (worldline: Worldline, identityMode: IdentityMode) => `${copy.identity(identityMode)} · ${copy.wl(worldline)}`;

export function MemorySpace({ sessionId, chatWorldline, chatIdentityMode, onClose, controlRef, link, voice = NO_PLAYER }: MemorySpaceProps) {
  const reducedMotion = useReducedMotion();
  const [worldline, setWorldline] = useState<Worldline>(chatWorldline);
  const [identityMode, setIdentityMode] = useState<IdentityMode>(chatIdentityMode);
  const scope: ChartScope = useMemo(() => ({ sessionId, worldline, identityMode }), [sessionId, worldline, identityMode]);
  const scopeKey = chartScopeKey(scope);
  const label = scopeLabel(worldline, identityMode);
  const [scopeMenu, setScopeMenu] = useState(false);

  const linked = Boolean(link && (link.select.length || link.mark.length));
  const [mode, setMode] = useState<MemorySpaceMode>(linked ? 'archive' : 'words');
  const [archiveSeen, setArchiveSeen] = useState(mode === 'archive');
  if (mode === 'archive' && !archiveSeen) setArchiveSeen(true);
  const [voicesSeen, setVoicesSeen] = useState(false);
  if (mode === 'voices' && !voicesSeen) setVoicesSeen(true);

  const sheetRef = useRef<HTMLElement | null>(null);
  const wordsRef = useRef<WordsControl | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const afterArchive = useRef<MemorySpaceMode>('words');
  const archiveRef = useRef<ArchiveModule | null>(null);
  const archiveOpenedRef = useRef<string | null>(null);
  const scopeKeyRef = useRef(scopeKey);
  scopeKeyRef.current = scopeKey;
  if (!archiveRef.current) {
    archiveRef.current = createArchiveModule({
      onExitArchive: () => setMode(afterArchive.current),
      onCloseMemory: () => onCloseRef.current(),
      onScopeChangeSettled: () => { archiveOpenedRef.current = scopeKeyRef.current; },
    });
  }
  const archive = archiveRef.current;
  useSyncExternalStore(mode === 'archive' ? archive.subscribe : noopSubscribe, archive.snapshot);
  useEffect(() => () => { archiveRef.current?.dispose(); archiveOpenedRef.current = null; }, []);

  // A chat mark opens the records it names, in the archive, by themselves.
  const linkRef = useRef(linked ? link : null);
  useEffect(() => {
    const opening = linkRef.current;
    if (!opening) return;
    linkRef.current = null;
    archiveOpenedRef.current = scopeKey;
    const ids = opening.select.length ? [...opening.select, ...opening.mark] : [...opening.mark];
    if (archive.open(scope, { restore: true })) {
      archive.dispatch({ type: 'set-within', within: { label: opening.hintAt !== null ? copy.linkRefs : copy.linkRecorded, ids: [...new Set(ids)] }, topicId: null });
    }
    // Once, on the scope the page opened with.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (mode !== 'archive' || archiveOpenedRef.current === scopeKey) return;
    if (!archive.open(scope, { restore: true })) return;
    archiveOpenedRef.current = scopeKey;
  }, [archive, mode, scope, scopeKey]);

  // Opening moves focus off the header onto the page; closing hands it back (the door decides where).
  useEffect(() => { sheetRef.current?.focus({ preventScroll: true }); }, []);

  const requestClose = useCallback(() => {
    setScopeMenu(false);
    if (archive.handleCloseRequest()) onCloseRef.current();
  }, [archive]);
  useLayoutEffect(() => {
    if (!controlRef) return undefined;
    controlRef.current = { requestClose };
    return () => { controlRef.current = null; };
  });

  const show = (next: MemorySpaceMode) => {
    setScopeMenu(false);
    if (next === mode) return;
    if (mode === 'archive') { afterArchive.current = next; if (!archive.handleExitRequest()) return; }
    setMode(next);
  };

  const [said, setSaid] = useState('');
  const announce = useCallback((text: string) => setSaid(text), []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.isComposing || event.keyCode === 229 || event.defaultPrevented) return;
      if (event.key === 'Escape') {
        if (scopeMenu) { setScopeMenu(false); return; }
        if (mode === 'archive') { if (!archive.handleBack()) requestClose(); return; }
        if (mode === 'words' && wordsRef.current?.unwind()) return;
        requestClose();
        return;
      }
      const target = event.target instanceof Element ? event.target : null;
      if (event.key === '/' && !target?.closest('input, textarea, select, [contenteditable="true"]')) {
        event.preventDefault();
        // The archive has its own search. Elsewhere it is the words': at once when they are showing, so the very
        // next key lands in the field, or once the page has come back from the voices.
        if (mode === 'archive') sheetRef.current?.querySelector<HTMLInputElement>('[data-testid="archive-query"]')?.focus();
        else if (mode === 'words') wordsRef.current?.focusFind();
        else { show('words'); window.requestAnimationFrame(() => wordsRef.current?.focusFind()); }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  return (
    <section
      ref={sheetRef}
      className="memory-space"
      data-testid="memory-space"
      data-worldline={worldline}
      data-mode={mode}
      data-reduced-motion={String(reducedMotion)}
      aria-label={copy.sheet}
      tabIndex={-1}
    >
      <div className="m-ground" aria-hidden="true" />
      <header className="m-band">
        <div className="m-band-cell">
          <button type="button" className="m-key m-back" data-testid="memory-back" onClick={requestClose}>
            <svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" aria-hidden="true"><path d="M8.5 2.5 4 7l4.5 4.5M4 7h9" /></svg>
            <span>{copy.back}</span>
            <kbd aria-hidden="true">{copy.backHint}</kbd>
          </button>
        </div>
        <div className="m-band-cell m-tabs" role="tablist" aria-label={copy.sheet}>
          {(['words', 'archive', 'voices'] as const).map((key) => (
            <button key={key} type="button" role="tab" aria-selected={mode === key} data-testid={`memory-tab-${key}`} onClick={() => show(key)}>
              <span className="word">
                {key === 'words' ? copy.words : key === 'archive' ? copy.archive : copy.voices}
                {mode === key ? <PencilRing seed={`memory-${key}`} rx={27} ry={12.5} /> : null}
              </span>
            </button>
          ))}
        </div>
        <div className="m-band-cell m-band-end">
          <button type="button" className="m-scope" data-testid="memory-scope" aria-haspopup="listbox" aria-expanded={scopeMenu}
            aria-label={`${copy.scope}：${label}`} onClick={() => setScopeMenu((open) => !open)}>
            {label}<span aria-hidden="true"> ▾</span>
          </button>
          <PresencePopover open={scopeMenu}>
            {({ presenceProps, leaving }) => (
              <div {...presenceProps} className={`m-scope-menu ${presenceProps.className}`} data-testid={leaving ? undefined : 'memory-scope-menu'}>
                <ul role="listbox" aria-label={copy.scope}>
                  {SCOPES.map((option) => {
                    const on = option.worldline === worldline && option.identityMode === identityMode;
                    const pick = () => { setWorldline(option.worldline); setIdentityMode(option.identityMode); setScopeMenu(false); };
                    return (
                      <li key={`${option.identityMode}-${option.worldline}`} role="option" aria-selected={on} tabIndex={leaving ? -1 : 0}
                        onClick={leaving ? undefined : pick}
                        onKeyDown={(event) => {
                          if (leaving || (event.key !== 'Enter' && event.key !== ' ')) return;
                          event.preventDefault();
                          pick();
                        }}>
                        {scopeLabel(option.worldline, option.identityMode)}
                      </li>
                    );
                  })}
                </ul>
                <p>{copy.scopeNote}</p>
              </div>
            )}
          </PresencePopover>
        </div>
      </header>

      <div className="m-pane" data-testid="memory-pane-words" data-shown={mode === 'words'} inert={mode !== 'words' || undefined}>
        <Words key={scopeKey} ref={wordsRef} scope={scope} scopeKey={scopeKey} scopeLabel={label} reducedMotion={reducedMotion}
          shown={mode === 'words'} announce={announce} />
      </div>
      {archiveSeen ? (
        <div className="m-pane m-pane-aside" data-testid="memory-pane-archive" data-shown={mode === 'archive'} inert={mode !== 'archive' || undefined}>
          <ArchiveView module={archive} scope={scope} reducedMotion={reducedMotion} hidden={mode !== 'archive'} />
        </div>
      ) : null}
      {voicesSeen ? (
        <div className="m-pane m-pane-aside" data-testid="memory-pane-voices" data-shown={mode === 'voices'} inert={mode !== 'voices' || undefined}>
          <VoicesView scope={scope} scopeKey={scopeKey} shown={mode === 'voices'} player={voice} />
        </div>
      ) : null}
      <p className="sr" role="status" aria-live="polite">{said}</p>
    </section>
  );
}
