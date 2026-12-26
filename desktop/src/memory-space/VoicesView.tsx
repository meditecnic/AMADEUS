import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { listKeptVoices, removeKeptVoice, type KeptVoice } from '../workstation/keptVoices';
import { hm, md } from './chartFormat';
import { parseMs } from './chartTime';
import type { ChartScope } from './fetchChart';
import { readShapes, shapeKey, type VoiceShape } from './voiceShape';
import './VoicesView.css';

/** The workstation's one player, as this page uses it. */
export interface VoicePlayer {
  /** The kept line being fetched or played. */
  keptId: string | null;
  /** It can be heard now. */
  heard: boolean;
  play: (voice: KeptVoice, onFault: (text: string) => void) => void;
  stop: () => void;
}

const BAR = 3;
const HIGH = 26;
const MID = HIGH / 2;

/** SG prints the line as strokes on a chart, β as one continuous trace. */
function wavePath(bars: readonly number[], trace: boolean): string {
  if (!trace) return bars.map((level, i) => { const h = .6 + level * (MID - 1.6); return `M${i * BAR + .5} ${MID - h}V${MID + h}`; }).join('');
  return `M0 ${MID}${bars.map((level, i) => `L${i * BAR + 1.5} ${(MID - (i % 2 ? -1 : 1) * level * (MID - 1.5)).toFixed(1)}`).join('')}L${bars.length * BAR} ${MID}`;
}

function Wave({ shape, trace, heard }: { shape: VoiceShape | null | undefined; trace: boolean; heard: boolean }) {
  const bars = shape?.bars ?? new Array<number>(24).fill(0);
  const width = bars.length * BAR;
  const path = wavePath(bars, trace);
  return (
    <span className="v-wave" data-heard={heard || undefined} data-read={shape !== undefined || undefined} aria-hidden="true"
      style={{ width, '--v-run': `${shape?.seconds ?? 0}s` } as CSSProperties}>
      <svg width={width} height={HIGH}><path d={path} /></svg>
      {heard && shape ? <span className="v-lit"><svg width={width} height={HIGH}><path d={path} /></svg></span> : null}
    </span>
  );
}

type Shelf = { key: string; voices: KeptVoice[] | null };

export function VoicesView({ scope, scopeKey, shown, player, canGo, onGoToLine, onPoint, onDropped }: {
  scope: ChartScope;
  scopeKey: string;
  shown: boolean;
  player: VoicePlayer;
  /** The conversation it was said in is still there. */
  canGo?: (voice: KeptVoice) => boolean;
  onGoToLine?: (voice: KeptVoice) => void;
  /** The line the pointer or the keyboard is on. */
  onPoint?: (voice: KeptVoice | null) => void;
  onDropped?: (voice: KeptVoice) => void;
}) {
  const { sessionId, worldline, identityMode } = scope;
  const [shelf, setShelf] = useState<Shelf | null>(null);
  const [tick, setTick] = useState(0);
  const [shapes, setShapes] = useState<Record<string, VoiceShape | null>>({});
  const [asking, setAsking] = useState<string | null>(null);
  const [dropping, setDropping] = useState<string | null>(null);
  const [leaving, setLeaving] = useState<string | null>(null);
  const [fault, setFault] = useState<{ id: string; text: string } | null>(null);
  const listRef = useRef<HTMLUListElement | null>(null);

  useEffect(() => {
    if (!shown) { setAsking(null); setFault(null); return undefined; }
    const reading = new AbortController();
    listKeptVoices({ sessionId, worldline }, reading.signal).then((items) => {
      const voices = items.filter((item) => item.identity_mode === identityMode);
      setShelf({ key: scopeKey, voices });
      return readShapes({ sessionId, worldline }, voices, reading.signal, (key, shape) => setShapes((current) => (key in current ? current : { ...current, [key]: shape })));
    }).catch(() => { if (!reading.signal.aborted) setShelf({ key: scopeKey, voices: null }); });
    return () => reading.abort();
  }, [shown, sessionId, worldline, identityMode, scopeKey, tick]);

  const focusIn = (id: string, what: string) => window.requestAnimationFrame(() => (
    listRef.current?.querySelector<HTMLElement>(`[data-voice="${CSS.escape(id)}"] ${what}`)?.focus({ preventScroll: true })
  ));
  const ask = (id: string) => { setFault(null); setAsking(id); focusIn(id, '.v-stay'); };
  const stay = (id: string) => { setAsking(null); setFault(null); focusIn(id, '.v-drop'); };
  const play = (voice: KeptVoice) => {
    setFault(null);
    if (player.keptId === voice.id) player.stop();
    else player.play(voice, (text) => setFault({ id: voice.id, text }));
  };
  const drop = async (voice: KeptVoice) => {
    if (dropping) return;
    setFault(null);
    setDropping(voice.id);
    try {
      await removeKeptVoice({ sessionId, worldline: voice.worldline }, voice.id);
      if (player.keptId === voice.id) player.stop();
    } catch (error) {
      if ((error as { code?: string }).code !== 'saved_voice_not_found') {
        setDropping(null);
        setFault({ id: voice.id, text: '没删掉，请再试一次。' });
        return;
      }
    }
    // The row folds shut (VoicesView.css), then leaves the list; focus goes to its neighbour.
    setLeaving(voice.id);
    onDropped?.(voice);
    window.setTimeout(() => {
      const voices = listed?.filter((item) => item.id !== voice.id) ?? [];
      const at = listed?.findIndex((item) => item.id === voice.id) ?? 0;
      setShelf((current) => (current?.voices ? { ...current, voices: current.voices.filter((item) => item.id !== voice.id) } : current));
      setLeaving(null);
      setDropping(null);
      setAsking(null);
      const next = voices[Math.min(at, voices.length - 1)];
      if (next) focusIn(next.id, '.v-play');
    }, 220);
  };

  const ready = shelf?.key === scopeKey ? shelf : null;
  const listed = ready?.voices ?? null;
  if (!ready) return null;
  if (!listed) {
    return (
      <div className="v-note" role="alert">
        <p>存下的语音没读出来。</p>
        <button type="button" className="m-btn" onClick={() => { setShelf(null); setTick((n) => n + 1); }}>重试</button>
      </div>
    );
  }
  if (!listed.length) {
    return (
      <div className="v-note">
        <svg width="22" height="30" viewBox="0 0 11 15" aria-hidden="true"><path d="M1 1h9v13l-4.5-3.6L1 14z" /></svg>
        <p>还没有存下的语音。</p>
        <p>她的声音开着时，每句日文末尾都有这枚书签。</p>
      </div>
    );
  }
  const thisYear = new Date().getFullYear();
  return (
    <ul ref={listRef} className="v-list" aria-label="存下的语音">
      {listed.map((voice) => {
        const mine = player.keptId === voice.id;
        const spoken = parseMs(voice.spoken_at);
        return (
          <li key={voice.id} data-voice={voice.id} data-playing={mine || undefined} data-asking={asking === voice.id || undefined}
            data-leaving={leaving === voice.id || undefined}
            onPointerEnter={() => onPoint?.(voice)} onPointerLeave={() => onPoint?.(null)} onFocus={() => onPoint?.(voice)} onBlur={() => onPoint?.(null)}>
            <div className="v-row">
              <button type="button" className="v-play" aria-label={mine ? '停止' : `听「${voice.ja}」`} aria-busy={mine && !player.heard} onClick={() => play(voice)}>
                <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d={mine ? 'M4 4h6v6H4z' : 'M5 3.4 10.6 7 5 10.6z'} /></svg>
              </button>
              <div className="v-words">
                <p lang="ja">{voice.ja}</p>
                {voice.zh ? <p>{voice.zh}</p> : null}
                {fault?.id === voice.id ? <p className="v-fault" role="alert">{fault.text}</p> : null}
              </div>
              <Wave shape={shapes[shapeKey(voice)]} trace={voice.worldline === 'beta'} heard={mine && player.heard} />
              {asking === voice.id ? (
                <div className="v-ask" role="group" aria-label="删掉这句语音"
                  onKeyDown={(event) => { if (event.key === 'Escape') { event.preventDefault(); stay(voice.id); } }}>
                  <span>删掉就听不到了</span>
                  <button type="button" className="v-gone" onClick={() => void drop(voice)}>删掉</button>
                  <button type="button" className="v-stay" onClick={() => stay(voice.id)}>留着</button>
                </div>
              ) : (
                <div className="v-from">
                  <span>
                    {Number.isNaN(spoken) ? null : <><b>{md(spoken)}</b><small>{new Date(spoken).getFullYear() === thisYear ? '' : `${new Date(spoken).getFullYear()} `}{hm(spoken)}</small></>}
                    {voice.source === 'synthesized' ? <small>补合成</small> : null}
                  </span>
                  {onGoToLine && canGo?.(voice)
                    ? <button type="button" className="v-go" title={voice.conversation_title} onClick={() => onGoToLine(voice)}>{voice.conversation_title}<span aria-hidden="true"> ↗</span></button>
                    : <span title={voice.conversation_title}>{voice.conversation_title}</span>}
                </div>
              )}
            </div>
            {asking === voice.id ? null : (
              <button type="button" className="v-drop" aria-label="删掉这句语音" onClick={() => ask(voice.id)}>
                <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 2.5l7 7M9.5 2.5l-7 7" /></svg>
              </button>
            )}
          </li>
        );
      })}
    </ul>
  );
}
