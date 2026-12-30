import { useState } from 'react';
import type { WebSearchProviderId } from '../../components/SettingsModal';
import { ApiError } from '../dataApi';
import { WordRing } from '../PenRing';
import { openExternal } from '../shell';
import type { SearchGroupBinding } from '../useSearchSettings';

export function SearchFallbackSection({
  active,
  providers,
  onSelect,
  onSaveKey,
  onClear,
  relocating,
  onRelocating,
}: SearchGroupBinding & { relocating?: boolean; onRelocating?: () => void }) {
  const ids: WebSearchProviderId[] = ['tavily', 'firecrawl'];
  const info = providers[active];
  const [key, setKey] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ bad?: boolean; text: string } | null>(null);

  const run = async (work: () => Promise<void>, done?: string) => {
    setBusy(true);
    setNote(null);
    try {
      await work();
      if (done) setNote({ text: done });
      return true;
    } catch (failure) {
      if (failure instanceof ApiError && failure.code === 'data_relocating') {
        onRelocating?.();
        setNote({ bad: true, text: '数据已迁移至新位置，需立即重启 AMADEUS 完成切换。' });
        return false;
      }
      setNote({ bad: true, text: '没有成功，稍后再试。' });
      return false;
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="ws2-m-sec" aria-labelledby="ws2-cx-search">
      <div className="ws2-m-group" id="ws2-cx-search">联网搜索</div>
      <p className="ws2-m-note">可选，供她查资料时使用。</p>
      <div className="ws2-m-row">
        <div className="ws2-m-label"><b>搜索服务</b><small>{info?.configured ? '密钥已保存' : '还没有密钥'}</small></div>
        <span className="ws2-choice" role="radiogroup" aria-label="搜索服务">
          {ids.map((id) => (
            <button
              key={id}
              type="button"
              role="radio"
              aria-checked={active === id}
              className={active === id ? 'on' : undefined}
              disabled={busy || relocating}
              onClick={() => { if (id !== active) void run(() => onSelect(id)); }}
            >
              {providers[id]?.label ?? id}{providers[id]?.configured ? ' ·' : ''}
              <WordRing seed={id} on={active === id} />
            </button>
          ))}
        </span>
      </div>
      {info?.hint ? <p className="ws2-m-note">{info.hint}</p> : null}
      <div className="ws2-m-row">
        <div className="ws2-m-label"><b>{info?.label ?? active} 密钥</b><small>{info?.configured ? '已保存 · 不回显' : '粘贴后保存'}</small></div>
        {key === null ? (
          <span className="ws2-m-acts">
            {info?.docs_url ? (
              <button type="button" className="ws2-m-link" onClick={() => { void openExternal(info.docs_url!).catch(() => undefined); }}>
                去获取 ↗
              </button>
            ) : null}
            {info?.configured ? (
              <button
                type="button"
                className="ws2-m-link is-danger"
                disabled={busy || relocating}
                onClick={() => { void run(() => onClear(active), '密钥已清除。'); }}
              >
                清除
              </button>
            ) : null}
            <button type="button" className="ws2-m-btn" disabled={relocating} onClick={() => setKey('')}>
              {info?.configured ? '更换' : '填写'}
            </button>
          </span>
        ) : (
          <form
            className="ws2-cx-inline"
            onSubmit={(e) => {
              e.preventDefault();
              const value = key.trim();
              if (value && !busy && !relocating) {
                void run(() => onSaveKey(active, value), '密钥已保存。').then((ok) => { if (ok) setKey(null); });
              }
            }}
          >
            <input
              type="password"
              className="ws2-cx-field"
              value={key}
              autoFocus
              autoComplete="new-password"
              spellCheck={false}
              placeholder={`粘贴 ${info?.label ?? active} 密钥`}
              aria-label={`${info?.label ?? active} 密钥`}
              data-testid="web-search-credential-input"
              onChange={(e) => setKey(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); setKey(null); } }}
            />
            <button type="button" className="ws2-m-link" onClick={() => setKey(null)}>取消</button>
            <button type="submit" className="ws2-m-btn" disabled={busy || relocating || !key.trim()}>{busy ? '保存中…' : '保存'}</button>
          </form>
        )}
      </div>
      {note ? <p className={`ws2-m-note${note.bad ? ' is-bad' : ''}`} role={note.bad ? 'alert' : 'status'}>{note.text}</p> : null}
    </section>
  );
}
