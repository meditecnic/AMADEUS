import type { RefObject } from 'react';
import type { DeskSheet } from './stage2/types';
import type { Desk, ShelfRow } from './working/estimate';
import { DraftWord } from './DraftWord';
import { DIVERGENCE, Nixie, WORLDLINE_NAME, type TubeState } from './Nixie';
import { SheetIndex } from './sheets/SheetDesk';
import { MENU_SECTIONS, type MenuSection } from './SystemMenu';
import { Engram, GearDial, OpenSwitch, PencilRing } from './TitleStrip';
import { Tip } from './Tip';

export function WorkstationHeader({
  worldline,
  inked,
  dateLabel,
  dayLabel,
  menuOpen,
  menuSection,
  onBack,
  sideCollapsed,
  onToggleSide,
  sideToggleRef,
  title,
  titleNo,
  sheets,
  canPinSheet,
  onJumpSheet,
  onPinSheet,
  shelf,
  score,
  onAskSheet,
  onBringSheet,
  memoryOpen,
  relocating,
  onMemory,
  eggNote,
  meter,
  onMeter,
  online,
  awaitingWorldline,
  linkPending,
  linkStatus,
  connectionLabel,
  updateMark,
  updateVersion,
  onSystem,
  systemButtonRef,
  onUnplug,
}: {
  worldline: 'steins_gate' | 'beta';
  inked: boolean;
  dateLabel: string;
  dayLabel: string;
  menuOpen: boolean;
  menuSection: MenuSection;
  onBack: () => void;
  sideCollapsed: boolean;
  onToggleSide: () => void;
  sideToggleRef: RefObject<HTMLButtonElement | null>;
  title: string | undefined;
  titleNo: string | undefined;
  sheets: DeskSheet[];
  canPinSheet: boolean;
  onJumpSheet: (sheet: DeskSheet) => void;
  onPinSheet: (sheet: DeskSheet) => void;
  shelf: ShelfRow[];
  score: Desk['score'];
  onAskSheet: () => void;
  onBringSheet: (row: ShelfRow) => void;
  memoryOpen: boolean;
  relocating: boolean;
  onMemory: () => void;
  eggNote: boolean;
  meter: TubeState;
  onMeter: () => void;
  online: boolean;
  awaitingWorldline: boolean;
  linkPending: boolean;
  linkStatus: string;
  connectionLabel: string;
  updateMark: boolean;
  updateVersion: string | undefined;
  onSystem: () => void;
  systemButtonRef: RefObject<HTMLButtonElement | null>;
  onUnplug: () => void;
}) {
  return (
    <header className="ws2-top" inert={memoryOpen || undefined}>
      {menuOpen ? (
        <Tip label="回到对话（Esc）" side="bottom" align="start">
        <button type="button" className="ws2-icon-btn ws2-back" onClick={onBack} aria-label="回到对话">
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M13 8H3.5M7.5 3.8 3.3 8l4.2 4.2" fill="none" stroke="currentColor" strokeWidth="1.2" /></svg>
        </button>
        </Tip>
      ) : (
      <button
        type="button"
        ref={sideToggleRef}
        className="ws2-icon-btn"
        onClick={onToggleSide}
        aria-label={sideCollapsed ? '展开会话列表' : '收起会话列表'}
        aria-expanded={!sideCollapsed}
      >
        <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><rect x="2" y="2.5" width="12" height="11" fill="none" stroke="currentColor" strokeWidth="1.2" /><path d="M6 2.5v11" stroke="currentColor" strokeWidth="1.2" /></svg>
      </button>
      )}
      <div className="ws2-wordmark" aria-label="AMADEUS"><DraftWord key={worldline} text="AMADEUS" step={90} className={inked ? 'is-inked' : ''} /></div>
      <span className="ws2-date">
        <span className="d">{dateLabel}</span><span className="dow">({dayLabel})</span>
      </span>
      <span className="ws2-title">
        {menuOpen ? (
          <span className="ws2-crumb" key={menuSection}>
            <span className="root">系统</span>
            <i aria-hidden="true">/</i>
            <span className="no">{String(Math.max(0, MENU_SECTIONS.findIndex((s) => s.key === menuSection)) + 1).padStart(2, '0')}</span>
            <span className="here">{MENU_SECTIONS.find((s) => s.key === menuSection)?.zh}</span>
          </span>
        ) : title ? (
          <>
            {titleNo ? <span className="no">{titleNo}</span> : null}
            <span className="t">{title}</span>
          </>
        ) : null}
        {menuOpen ? null : (
            <SheetIndex
              sheets={sheets}
              canPin={canPinSheet}
              onJump={onJumpSheet}
              onPin={onPinSheet}
              shelf={shelf}
              score={score}
              onAsk={onAskSheet}
              onBring={onBringSheet}
            />
        )}
      </span>

      <div className="ws2-top-right">
        <Tip label={memoryOpen ? '回到对话（Esc）' : '记忆'}>
        <button
          type="button"
          className={`ws2-tool is-memory${memoryOpen ? ' is-on' : ''}`}
          aria-label="MEMORY"
          aria-pressed={memoryOpen}
          disabled={!memoryOpen && relocating}
          onClick={onMemory}
        >
          <span className="glyph"><Engram />{memoryOpen ? <PencilRing seed="memory" /> : null}</span>
          <span className="word" aria-hidden="true">记忆</span>
        </button>
        </Tip>
        <div className="ws2-booth-mid">
          {eggNote ? <span className="ws2-egg-note" aria-hidden="true">Gott würfelt nicht.</span> : null}
          <Tip
            className="is-meter"
            side="bottom"
            // Clears the ONLINE line under the meter, as the old plate did.
            sideOffset={21}
            label={(
              <>
                <b>{worldline === 'beta' ? 'β WORLDLINE' : 'STEINS;GATE'}</b>
                <span>{DIVERGENCE[worldline]}%</span>
                <small>打开世界线面板</small>
              </>
            )}
          >
          <button
            type="button"
            className="ws2-meter"
            aria-label={`世界线 ${WORLDLINE_NAME[worldline]} · ${DIVERGENCE[worldline]}%`}
            aria-expanded={menuOpen && menuSection === 'worldline'}
            onClick={onMeter}
          >
            <span className="ws2-wl-tag" aria-hidden="true">{worldline === 'beta' ? 'β WORLDLINE' : 'STEINS;GATE'}</span>
            <Nixie value={meter.text} state={meter} label={DIVERGENCE[worldline]} size="sm" />
          </button>
          </Tip>
          <div
            className={`ws2-online${online ? ' is-online' : ''}${awaitingWorldline ? ' is-sync' : linkPending ? ' is-pending' : ''}`}
            role="status"
            data-status={linkStatus}
          >
            <span className="ws2-online-dot" aria-hidden="true" />{connectionLabel}
          </div>
        </div>
        <div className="ws2-booth-end">
        <Tip label={menuOpen ? '回到对话（Esc）' : updateVersion ? `系统设置 · 新版本 ${updateVersion}` : '系统设置'}>
        <button
          type="button"
          ref={systemButtonRef}
          className={`ws2-tool is-system${menuOpen ? ' is-on' : ''}`}
          onClick={onSystem}
          aria-label={updateMark ? '系统设置（有新版本）' : '系统设置'}
          aria-expanded={menuOpen}
        >
          <span className="glyph"><GearDial />{menuOpen ? <PencilRing seed="system" /> : null}{updateMark ? <i className="ws2-news" aria-hidden="true" /> : null}</span>
          <span className="word" aria-hidden="true">系统</span>
        </button>
        </Tip>
        <Tip label="断开连接">
        <button type="button" className="ws2-icon-btn ws2-unplug" onClick={onUnplug} aria-label="断开连接" aria-haspopup="dialog">
          <OpenSwitch />
        </button>
        </Tip>
        </div>
      </div>
    </header>
  );
}
