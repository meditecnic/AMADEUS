import { useId, useState } from 'react';
import type { LookupMiss } from '../../hooks/amadeusWS/types';
import { DEEPSEEK_SENDS, KEYLESS_SENDS, sourcesToOpen } from '../stage2/searchPool';
import type { SearchPoolChange } from '../stage2/types';
import { useSearchSettingsContext } from '../useSearchSettings';

const NO_SOURCE = new Set(['add_search_key', 'enable_deepseek_search']);
const FALLBACK = '这次没查成，回复里没有用到网上的内容。';

export function LookupMissNote({ missed }: { missed: LookupMiss[] }) {
  const pool = useSearchSettingsContext()?.pool ?? null;
  const noSource = missed.some((miss) => NO_SOURCE.has(miss.reason));
  const open = noSource && pool ? sourcesToOpen(pool) : [];
  const [turnedOn, setTurnedOn] = useState(false);
  const done = () => setTurnedOn(true);
  if (turnedOn) {
    return <div className="ws2-lookup-miss" role="note"><p>已经开启，再问她一次就会去查。</p></div>;
  }
  return (
    <div className="ws2-lookup-miss" role="note">
      <p>{noSource ? '这次没能联网：没有能用的搜索服务。' : FALLBACK}</p>
      {open.includes('keyless') ? (
        <SourceSwitch onDone={done} change={{ keyless_fallback: true }} label="开启 Tavily 免密钥搜索" terms={`免费，次数有限。${KEYLESS_SENDS}`} />
      ) : null}
      {open.includes('deepseek') ? (
        <SourceSwitch onDone={done} change={{ deepseek_fallback: true }} label="开启 DeepSeek 搜索" terms={DEEPSEEK_SENDS} />
      ) : null}
      {noSource ? <p>{open.length ? '也可以' : '可以'}在「02 连接 · 联网搜索」里填一个搜索密钥。</p> : null}
    </div>
  );
}

/** Turns one source on from under the reply. What it costs and where the words go stands beside the button. */
function SourceSwitch({ change, label, terms, onDone }: {
  change: SearchPoolChange; label: string; terms: string; onDone: () => void;
}) {
  const update = useSearchSettingsContext()?.updatePool;
  const termsId = useId();
  const [state, setState] = useState<'idle' | 'busy' | 'failed'>('idle');
  const turnOn = async () => {
    setState('busy');
    if (await update?.(change).catch(() => false)) onDone();
    else setState('failed');
  };
  return (
    <p>
      <button type="button" className="ws2-m-link" aria-describedby={termsId} disabled={state === 'busy'}
        onClick={() => { void turnOn(); }}>{label}</button>
      {' '}<span id={termsId}>{terms}</span>
      {state === 'failed' ? <span role="alert"> 没有成功，稍后再试。</span> : null}
    </p>
  );
}
