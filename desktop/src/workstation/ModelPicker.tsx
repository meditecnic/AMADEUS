import { useEffect, useId, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { useReducedMotion } from '../design-system/useReducedMotion';
import { useExitPresence } from './useExitPresence';
import { Tip } from './Tip';
import { AbilityGlyph } from './composer/glyphs';

/** Options past this index enter together, so a long catalog finishes its cascade promptly. */
export const PICKER_CASCADE_CAP = 8;

/** `hint` is the request ID when it differs from the name: a weak second line, never part of the name. `marks` are what
 *  the model can do (v0.2 Stage 2 preview): engraved beside the name and read out with it — a capability, never a verdict
 *  on the model (U 12-08: the menu lists the vendor's models alike, nothing folded, nothing marked「未评估」). */
export interface PickerOption {
  value: string; label: string; triggerLabel?: string; disabled?: boolean; hint?: string;
  marks?: { vision: boolean; web: boolean; thinking: boolean };
}

export function marksDescription(marks: PickerOption['marks']): string | undefined {
  if (!marks) return undefined;
  const can = [marks.vision && '看图', marks.web && '联网', marks.thinking && '思考'].filter(Boolean);
  return can.length ? `能${can.join('、')}` : '只读文字';
}
/** Another connection. A ready one is listed as its own group with the model it would answer with; one without a
 *  key goes under「其他连接」and leads to the place where the key is filled in. */
export interface PickerSource { id: string; name: string; model?: string; mark?: ReactNode; needsKey?: boolean; locked?: boolean }
export interface PickerRefresh { onRefresh: () => void; loading: boolean; disabled: boolean; failure?: string | null }

/** The model key of the composer: the provider's mark, the model's name and ▾, hugging each other. It keeps the
 *  accessible contract of the old select (button「模型」→ listbox「模型」→ options named by label); the panel holds
 *  the search (with the catalog refresh at its end), the models of the current connection, the other connections
 *  that can answer, those still missing a key, and「管理连接…」. */
export function ModelPicker({
  value, options, onChange, disabled = false, sourceName, sourceMark, otherSources = [], onSource, onNeedsKey,
  onManage, title, refresh, head,
}: {
  value: string;
  options: PickerOption[];
  onChange: (value: string) => void;
  disabled?: boolean;
  sourceName: string;
  sourceMark?: ReactNode;
  otherSources?: PickerSource[];
  onSource?: (id: string) => void;
  onNeedsKey?: (id: string) => void;
  onManage?: () => void;
  title?: string;
  refresh?: PickerRefresh;
  /** Folded into the panel's top when the composer is narrow (the thinking level). */
  head?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  // Typing filters in place; only the opening plays the option cascade.
  const [typed, setTyped] = useState(false);
  const reducedMotion = useReducedMotion();
  // Selection and Esc commit at once; the panel only plays a shorter, inert exit after them.
  const presence = useExitPresence(open ? true : null, reducedMotion);
  const [active, setActive] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const listId = useId();
  const current = options.find((option) => option.value === value);
  const q = query.trim().toLocaleLowerCase();
  const shown = useMemo(() => options.filter((option) => !q || option.label.toLocaleLowerCase().includes(q) || option.value.toLocaleLowerCase().includes(q)), [options, q]);
  const sources = otherSources.filter((source) => !q
    || source.name.toLocaleLowerCase().includes(q) || (source.model ?? '').toLocaleLowerCase().includes(q));
  const ready = onSource ? sources.filter((source) => !source.needsKey) : [];
  const keyless = sources.filter((source) => source.needsKey && (onNeedsKey || onSource));

  const close = (focusTrigger = true) => {
    setOpen(false);
    if (focusTrigger) triggerRef.current?.focus({ preventScroll: true });
  };
  const openPicker = () => {
    setQuery('');
    setTyped(false);
    setOpen(true);
  };
  useEffect(() => {
    if (!open) return;
    const selected = Math.max(0, shown.findIndex((option) => option.value === value));
    setActive(selected);
    // The picker sits inside the clipped `.ws2` root; a plain focus() would scroll that root.
    searchRef.current?.focus({ preventScroll: true });
    const onDown = (event: MouseEvent) => { if (!rootRef.current?.contains(event.target as Node)) close(false); };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const choose = (option: PickerOption | undefined) => {
    if (!option || option.disabled) return;
    close();
    if (option.value !== value) onChange(option.value);
  };
  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) {
      if (event.key === 'Enter' || event.key === 'Escape') event.stopPropagation();
      return;
    }
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
    else if (event.key === 'ArrowDown') { event.preventDefault(); setActive((i) => Math.min(shown.length - 1, i + 1)); }
    else if (event.key === 'ArrowUp') { event.preventDefault(); setActive((i) => Math.max(0, i - 1)); }
    else if (event.key === 'Enter' && !(event.target instanceof HTMLButtonElement)) { event.preventDefault(); choose(shown[active]); }
  };

  return (
    <div className={`ws2-picker${open ? ' open' : ''}`} ref={rootRef}>
      <Tip label={open ? undefined : title} side="top" align="end">
      <button
        type="button"
        ref={triggerRef}
        className="ws2-picker-trigger"
        aria-label="模型"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-description={title}
        disabled={disabled}
        onClick={() => (open ? close() : openPicker())}
      >
        {sourceMark}
        <span className="name">{current?.triggerLabel ?? current?.label ?? (value || '选择模型')}</span>
        <span className="caret" aria-hidden="true">▾</span>
      </button>
      </Tip>
      {presence.shown && (
        <div
          className={`ws2-picker-pop${presence.leaving ? ' leaving' : ''}${typed ? '' : ' cascade'}`}
          onKeyDown={onKeyDown}
          inert={presence.leaving}
          aria-hidden={presence.leaving || undefined}
          onAnimationEnd={(e) => { if (presence.leaving && e.animationName === 'ws2-pick-out') presence.done(); }}
        >
          <div className="ws2-picker-searchrow">
            <input
              ref={searchRef}
              className="ws2-picker-search"
              aria-label="搜索模型"
              placeholder="搜索模型或连接"
              value={query}
              onChange={(e) => { setQuery(e.target.value); setTyped(true); setActive(0); }}
            />
            {refresh && (
              <Tip label={refresh.loading ? '正在刷新模型列表' : refresh.failure ?? '刷新模型列表'} side="top">
                <button
                  type="button"
                  className={`ws2-picker-refresh${refresh.loading ? ' is-loading' : ''}${refresh.failure ? ' is-failed' : ''}`}
                  aria-label="刷新模型列表"
                  disabled={refresh.disabled || refresh.loading}
                  onClick={refresh.onRefresh}
                >
                  <span aria-hidden="true">↻</span>
                </button>
              </Tip>
            )}
          </div>
          {refresh?.failure && <p className="ws2-picker-note" role="status">{refresh.failure}</p>}
          {head}
          <div className="ws2-picker-body">
            <div className="ws2-picker-group">{sourceMark}{sourceName}</div>
            <ul id={presence.leaving ? undefined : listId} role="listbox" aria-label="模型" className="ws2-picker-list" tabIndex={-1}>
              {shown.length === 0 && <li className="ws2-picker-empty" role="presentation">没有匹配的模型</li>}
              {shown.map((option, i) => (
                <li
                  key={option.value}
                  style={{ '--i': Math.min(i, PICKER_CASCADE_CAP) } as CSSProperties}
                  role="option"
                  aria-selected={option.value === value}
                  aria-disabled={option.disabled ? 'true' : undefined}
                  aria-description={[option.hint, marksDescription(option.marks)].filter(Boolean).join(' · ') || undefined}
                  className={`${i === active ? 'active' : ''}${option.disabled ? ' disabled' : ''}`}
                  onMouseEnter={() => setActive(i)}
                  onClick={() => choose(option)}
                >
                  <span className="label">{option.label}</span>
                  {option.marks && (
                    <span className="marks" aria-hidden="true">
                      <AbilityGlyph kind="vision" on={option.marks.vision} />
                      <AbilityGlyph kind="web" on={option.marks.web} />
                      <AbilityGlyph kind="thinking" on={option.marks.thinking} />
                    </span>
                  )}
                  {option.hint && <small className="hint" aria-hidden="true">{option.hint}</small>}
                  {option.value === value && <span className="check" aria-hidden="true" />}
                </li>
              ))}
            </ul>
            {ready.map((source) => (
              <div key={source.id} className="ws2-picker-sources">
                <div className="ws2-picker-group">{source.mark}{source.name}</div>
                <button
                  type="button"
                  disabled={source.locked}
                  aria-label={`${source.name} · ${source.model || '默认模型'}`}
                  className={source.locked ? 'is-locked' : undefined}
                  onClick={() => { if (source.locked) return; close(false); onSource?.(source.id); }}
                >
                  <span className="name">{source.model || '默认模型'}</span>
                  {source.locked && <small>回复中暂不可切换</small>}
                </button>
              </div>
            ))}
            {keyless.length > 0 && (
              <div className="ws2-picker-sources is-other">
                <div className="ws2-picker-group">其他连接</div>
                {keyless.map((source) => (
                  <button
                    key={source.id}
                    type="button"
                    className="needs-key"
                    onClick={() => { close(false); (onNeedsKey ?? onSource)?.(source.id); }}
                  >
                    {source.mark}
                    <span className="name">{source.name}</span>
                    <small>缺密钥 · 去填写</small>
                  </button>
                ))}
              </div>
            )}
          </div>
          {onManage && (
            <button type="button" className="ws2-picker-manage" onClick={() => { close(false); onManage(); }}>
              管理连接…
            </button>
          )}
        </div>
      )}
    </div>
  );
}
