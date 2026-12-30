import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { DraftWord } from './DraftWord';
import { focusableTarget } from './focusHandoff';
import { PencilRing } from './TitleStrip';
import { WordRing } from './PenRing';
import { VolumeNumber } from './VolumeNumber';

export type MenuSection = 'worldline' | 'connections' | 'sound' | 'character' | 'data' | 'usage' | 'about';

export const MENU_SECTIONS: { key: MenuSection; zh: string; en: string }[] = [
  { key: 'worldline', zh: '世界线', en: 'WORLDLINE' },
  { key: 'connections', zh: '连接', en: 'CONNECTIONS' },
  { key: 'sound', zh: '声音', en: 'SOUND' },
  { key: 'character', zh: '角色与对话', en: 'CHARACTER' },
  { key: 'data', zh: '数据', en: 'DATA' },
  { key: 'usage', zh: '用量', en: 'USAGE' },
  { key: 'about', zh: '关于', en: 'ABOUT' },
];

type SystemMenuContextValue = {
  open: boolean;
  section: MenuSection;
  openSeq: number;
  visited: ReadonlySet<MenuSection>;
};

const SystemMenuContext = createContext<SystemMenuContextValue | null>(null);

/**
 * Increments once per new menu open session when `section` becomes visible after its initial mount.
 * Switching between sections within the same open session keeps the key steady (zero refetch/flash).
 */
export function useSystemMenuRefreshKey(section: MenuSection): number {
  const ctx = useContext(SystemMenuContext);
  const [state, setState] = useState(() => ({
    seenOpenSeq: ctx ? ctx.openSeq : 0,
    refreshKey: 0,
  }));
  if (ctx && ctx.open && ctx.section === section && ctx.openSeq !== state.seenOpenSeq) {
    setState({
      seenOpenSeq: ctx.openSeq,
      refreshKey: state.refreshKey + 1,
    });
  }
  return state.refreshKey;
}

/** Whether `section` is currently visible inside an open SystemMenu. Defaults to `true` when rendered standalone. */
export function useSystemMenuSectionActive(section: MenuSection): boolean {
  const ctx = useContext(SystemMenuContext);
  if (!ctx) return true;
  return ctx.open && ctx.section === section;
}

/** Lazily mounts a system menu section on first visit and keeps it mounted across section switches. */
function SystemMenuPane({ section, children }: { section: MenuSection; children: ReactNode }) {
  const ctx = useContext(SystemMenuContext);
  if (!ctx || !ctx.visited.has(section)) return null;
  const active = ctx.section === section;
  return (
    <div className="ws2-sys-pane" data-section={section} hidden={!active}>
      {children}
    </div>
  );
}

/** The system page: an index of its sections on the left (the current one's number ringed in pencil), the section's
 *  form on the right. The conversation stays mounted underneath. */
function SystemMenuBase({
  open, section, onSection, onClose, returnFocusRef, marks, children,
}: {
  open: boolean;
  /** A pencil dot by a section that has news (a new version under 关于), with words for screen readers. */
  marks?: Partial<Record<MenuSection, string>>;
  section: MenuSection;
  onSection: (s: MenuSection) => void;
  onClose: () => void;
  returnFocusRef?: React.RefObject<HTMLButtonElement | null>;
  children: ReactNode;
}) {
  const cur = Math.max(0, MENU_SECTIONS.findIndex((s) => s.key === section));
  const title = MENU_SECTIONS[cur];
  const menuRef = useRef<HTMLDivElement>(null);
  const navRef = useRef<HTMLElement>(null);
  const bodyRef = useRef<HTMLElement>(null);
  const prevOpenRef = useRef(false);
  const openerRef = useRef<HTMLElement | null>(null);

  const [navState, setNavState] = useState(() => ({
    wasOpen: open,
    lastSection: section,
    openSeq: open ? 1 : 0,
    switchedInOpen: false,
    animPhase: 'a' as 'a' | 'b',
    visited: open ? new Set<MenuSection>([section]) : new Set<MenuSection>(),
  }));

  if (
    open !== navState.wasOpen
    || section !== navState.lastSection
    || (open && !navState.visited.has(section))
  ) {
    const justOpened = open && !navState.wasOpen;
    const sectionChangedWhileOpen = open && navState.wasOpen && section !== navState.lastSection;
    const nextVisited = open && !navState.visited.has(section)
      ? new Set(navState.visited).add(section)
      : navState.visited;
    setNavState({
      wasOpen: open,
      lastSection: section,
      openSeq: justOpened ? navState.openSeq + 1 : navState.openSeq,
      switchedInOpen: justOpened ? false : sectionChangedWhileOpen ? true : navState.switchedInOpen,
      animPhase: justOpened || sectionChangedWhileOpen
        ? (navState.animPhase === 'a' ? 'b' : 'a')
        : navState.animPhase,
      visited: nextVisited,
    });
  }

  const step = navState.switchedInOpen ? 45 : 70;

  useLayoutEffect(() => {
    const wasOpen = prevOpenRef.current;
    prevOpenRef.current = open;
    const menu = menuRef.current;
    if (open && !wasOpen) {
      const active = document.activeElement;
      openerRef.current = active instanceof HTMLElement && active !== document.body && !menu?.contains(active)
        ? active
        : null;
      if (menu && !menu.contains(active)) {
        const activeItem = navRef.current?.querySelector<HTMLButtonElement>('.ws2-sys-item[aria-current="page"]');
        const firstItem = navRef.current?.querySelector<HTMLButtonElement>('.ws2-sys-item');
        focusableTarget([activeItem, firstItem])?.focus({ preventScroll: true });
      }
    } else if (!open && wasOpen) {
      const active = document.activeElement;
      if (!active || active === document.body || Boolean(menu?.contains(active))) {
        focusableTarget([returnFocusRef?.current, openerRef.current])?.focus({ preventScroll: true });
      }
    }
  }, [open, returnFocusRef]);

  useEffect(() => {
    if (open && bodyRef.current) bodyRef.current.scrollTop = 0;
  }, [open, section]);

  useEffect(() => {
    if (!open) return;
    const k = (e: KeyboardEvent) => {
      if (e.isComposing || e.keyCode === 229 || e.defaultPrevented) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
        focusableTarget([returnFocusRef?.current, openerRef.current])?.focus({ preventScroll: true });
      }
    };
    window.addEventListener('keydown', k);
    return () => window.removeEventListener('keydown', k);
  }, [open, onClose, returnFocusRef]);

  return (
    <SystemMenuContext.Provider
      value={{ open, section, openSeq: navState.openSeq, visited: navState.visited }}
    >
      <div
        ref={menuRef}
        className={`ws2-sysmenu${open ? ' open' : ''}`}
        data-surface="system"
        data-reduced-fade="transition"
        aria-hidden={!open}
        inert={!open}
        style={{ '--cur': cur } as CSSProperties}
      >
        <nav ref={navRef} className="ws2-sys-index" aria-label="系统菜单">
          {MENU_SECTIONS.map((s, i) => (
            <button
              key={s.key}
              type="button"
              className={`ws2-sys-item${i === cur ? ' on' : ''}`}
              data-reduced-fade="transition"
              style={{ '--i': i } as CSSProperties}
              aria-current={i === cur ? 'page' : undefined}
              onClick={() => onSection(s.key)}
              onKeyDown={(e) => {
                if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
                e.preventDefault();
                const next = MENU_SECTIONS[(i + (e.key === 'ArrowDown' ? 1 : -1) + MENU_SECTIONS.length) % MENU_SECTIONS.length];
                onSection(next.key);
                (e.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('.ws2-sys-item')[MENU_SECTIONS.indexOf(next)])?.focus({ preventScroll: true });
              }}
            >
              <span className="no" aria-hidden="true">
                {String(i + 1).padStart(2, '0')}
                {i === cur && open ? <PencilRing key={s.key} seed={`system-${s.key}`} rx={16} ry={11.5} /> : null}
              </span>
              <span className="lbl"><span className="zh">{s.zh}</span><span className="tryring"><WordRing seed={`word-${s.key}`} on={i === cur && open} /></span></span>
              {marks?.[s.key] ? <span className="ws2-news"><span className="ws2-sr-only">（{marks[s.key]}）</span></span> : null}
            </button>
          ))}
          <button
            type="button"
            className="ws2-sys-item back"
            data-reduced-fade="transition"
            style={{ '--i': MENU_SECTIONS.length } as CSSProperties}
            onClick={() => {
              onClose();
              focusableTarget([returnFocusRef?.current, openerRef.current])?.focus({ preventScroll: true });
            }}
          >
            <span className="no" aria-hidden="true" />
            <span className="lbl"><span className="zh">返回对话</span><span className="en">ESC</span></span>
          </button>
        </nav>
        <section className="ws2-sys-body" ref={bodyRef} data-reduced-fade="transition">
          <header
            key={`${navState.openSeq}:${section}`}
            className={navState.switchedInOpen ? 'is-turned' : undefined}
            style={{ '--glyphs': title.zh.length, '--letters': title.en.length, '--step': `${step}ms` } as CSSProperties}
          >
            <span className="no">{String(cur + 1).padStart(2, '0')}</span>
            <h2>{open ? <DraftWord text={title.zh} step={step} /> : title.zh}</h2>
            <span className="en">{title.en}</span>
          </header>
          <div
            className="ws2-sys-content"
            data-section={section}
            data-anim-phase={navState.animPhase}
            data-reduced-fade="section"
          >
            {children}
          </div>
        </section>
      </div>
    </SystemMenuContext.Provider>
  );
}

export const SystemMenu = Object.assign(SystemMenuBase, { Pane: SystemMenuPane });

function Ruler({ value, onChange, disabled, label }: { value: number; onChange: (v: number) => void; disabled?: boolean; label: string }) {
  return (
    <div className={`ws2-ruler${disabled ? ' off' : ''}`}>
      <input type="range" min={0} max={100} value={value} disabled={disabled} aria-label={label}
        onChange={(e) => onChange(Number(e.target.value))} style={{ '--val': `${value}%` } as CSSProperties} />
      <div className="ticks" aria-hidden="true">{Array.from({ length: 11 }, (_, i) => <i key={i} className={i % 5 === 0 ? 'major' : ''} />)}</div>
    </div>
  );
}

/** Channel volumes are 0..1 in state; shown and typed as 0..100. */
export function SoundChannel({ name, hint, volume, onVolume, enabled, onEnabled }: {
  name: string; hint: string; volume: number; onVolume: (v: number) => void; enabled?: boolean; onEnabled?: (v: boolean) => void;
}) {
  const on = enabled !== false;
  const muted = !on;
  const pct = Math.round(volume * 100);
  return (
    <div className={`ws2-m-row ws2-channel${muted ? ' muted' : ''}`}>
      <div className="ws2-m-label"><b>{name}</b><small>{hint}</small></div>
      {onEnabled
        ? <button type="button" className={`ws2-led${on ? ' on' : ''}`} aria-pressed={on} aria-label={`启用${name}`} onClick={() => onEnabled(!on)}><i />开启</button>
        : <span className="ws2-led-slot" />}
      <Ruler value={pct} onChange={(v) => onVolume(v / 100)} disabled={muted} label={`${name}音量`} />
      <VolumeNumber className="ws2-m-val" value={pct} onChange={(v) => onVolume(v / 100)} disabled={muted} label={`${name}音量（0–100）`} />
    </div>
  );
}
