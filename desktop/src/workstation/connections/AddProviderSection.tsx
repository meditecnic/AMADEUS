import { useState } from 'react';
import {
  baseUrlOf,
  canConnect,
  CATALOG,
  CUSTOM_ENTRY,
  GROUP_LABEL,
  GROUP_SHORT,
  GROUPS,
  searchCatalog,
  type CatalogEntry,
  type CatalogGroup,
} from '../providerCatalog';
import { ProviderMark } from '../ProviderMark';
import { WordRing } from '../PenRing';

function entryTag(entry: CatalogEntry): { text: string; tone: 'ok' | 'warn' | 'off' } | null {
  if (entry.waiting) return { text: '暂时接不了', tone: 'off' };
  if (entry.plan?.fit === 'coding') return { text: '面向编程', tone: 'warn' };
  if (entry.plan?.fit === 'ok') return { text: '可在这里用', tone: 'ok' };
  return null;
}

export function AddProviderSection({
  addable,
  relocating,
  onConnect,
  onOpenCatalog,
}: {
  addable: CatalogEntry[];
  relocating?: boolean;
  onConnect: (entry: CatalogEntry) => void;
  onOpenCatalog: (group: CatalogGroup | 'all') => void;
}) {
  return (
    <section className="ws2-m-sec" aria-labelledby="ws2-cx-add">
      <div className="ws2-m-group" id="ws2-cx-add">添加</div>
      <ul className="ws2-cx-add">
        {addable.map((entry) => (
          <li key={entry.id}>
            <button
              type="button"
              className="ws2-cx-entry"
              data-provider-id={entry.builtin}
              disabled={relocating}
              onClick={() => onConnect(entry)}
            >
              <ProviderMark provider={{ id: entry.builtin ?? entry.id, display_name: entry.name, base_url: baseUrlOf(entry) }} />
              <span className="txt"><b>{entry.name}</b><small>{entry.blurb}</small></span>
              <span className="go" aria-hidden="true">接入</span>
            </button>
          </li>
        ))}
      </ul>
      <div className="ws2-m-foot">
        <p className="ws2-m-note">密钥仅存本机，只在请求对应服务商时发送。</p>
        <span className="ws2-m-acts">
          <button type="button" className="ws2-m-link" disabled={relocating} onClick={() => onConnect(CUSTOM_ENTRY)}>
            其他 OpenAI 兼容服务
          </button>
          <button type="button" className="ws2-m-link" disabled={relocating} onClick={() => onOpenCatalog('plan')}>
            用订阅套餐
          </button>
          <button type="button" className="ws2-m-btn" disabled={relocating} onClick={() => onOpenCatalog('all')}>
            全部服务商（{CATALOG.length}）
          </button>
        </span>
      </div>
    </section>
  );
}

export function CatalogList({
  taken,
  initial,
  onPick,
}: {
  taken: Set<string | undefined>;
  initial: CatalogGroup | 'all';
  onPick: (entry: CatalogEntry) => void;
}) {
  const [query, setQuery] = useState('');
  const [only, setOnly] = useState<CatalogGroup | 'all'>(initial);
  const searching = Boolean(query.trim());
  const found = searchCatalog(query);
  const groups = GROUPS
    .filter((group) => searching || only === 'all' || group === only)
    .map((group) => ({ group, entries: found.filter((entry) => entry.group === group) }))
    .filter((g) => g.entries.length);

  return (
    <div className="ws2-cx-catalog">
      <div className="head">
        <input
          type="search"
          className="ws2-cx-field ws2-cx-search"
          placeholder="搜索服务商，比如 kimi、千问、claude、coding plan"
          aria-label="搜索服务商"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          data-autofocus
        />
        <span className="ws2-choice" role="radiogroup" aria-label="只看">
          {(['all', ...GROUPS] as const).map((group) => (
            <button
              key={group}
              type="button"
              role="radio"
              aria-checked={!searching && only === group}
              className={!searching && only === group ? 'on' : undefined}
              onClick={() => { setOnly(group); setQuery(''); }}
            >
              {group === 'all' ? '全部' : GROUP_SHORT[group]}
              <WordRing seed={group} on={!searching && only === group} />
            </button>
          ))}
        </span>
      </div>
      <div className="groups">
        {groups.map(({ group, entries }) => (
          <section key={group} aria-label={GROUP_LABEL[group]}>
            <h4>{GROUP_LABEL[group]}</h4>
            <ul>
              {entries.map((entry) => {
                const tag = entryTag(entry);
                const open = canConnect(entry);
                return (
                  <li key={entry.id}>
                    <button type="button" className={`ws2-cx-entry${open ? '' : ' is-closed'}`} onClick={() => onPick(entry)}>
                      <ProviderMark provider={{ id: entry.builtin ?? entry.id, display_name: entry.name, base_url: baseUrlOf(entry) }} />
                      <span className="txt">
                        <b><span className="nm">{entry.name}</span>{tag ? <em className={`ws2-cx-fit is-${tag.tone}`}>{tag.text}</em> : null}</b>
                        <small>{entry.blurb}</small>
                      </span>
                      <span className={`go${taken.has(entry.id) || !open ? ' is-taken' : ''}`} aria-hidden="true">
                        {!open ? '说明' : taken.has(entry.id) ? '已接入' : '接入'}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </section>
        ))}
        {!groups.length ? (
          <p className="ws2-m-note">没找到「{query}」。它多半也支持 OpenAI 兼容接口，可以用「其他 OpenAI 兼容服务」接入。</p>
        ) : null}
        <button type="button" className="ws2-cx-entry is-custom" onClick={() => onPick(CUSTOM_ENTRY)}>
          <ProviderMark provider={{ id: 'custom', display_name: '+' }} />
          <span className="txt"><b>{CUSTOM_ENTRY.name}</b><small>{CUSTOM_ENTRY.blurb}</small></span>
          <span className="go" aria-hidden="true">接入</span>
        </button>
      </div>
    </div>
  );
}
