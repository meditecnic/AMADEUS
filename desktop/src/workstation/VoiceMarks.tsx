import type { CSSProperties } from 'react';
import { DROP_AFTER_MS, type KeepState } from './keptVoices';
import type { ReplayStatus } from './MessageMenu';
import { Tip } from './Tip';

const KEEP_TIP: Record<KeepState, string> = {
  open: '存下这段语音', keeping: '存下这段语音', kept: '已存下，点一下取消', leaving: '已取消，再点一下放回去',
};

/** The end of her Japanese line: a ribbon that keeps her voice, and a mark that plays it again. */
export function VoiceMarks({ replay, speaking, stored, keep, disabled, onKeep, onPlay, onStop }: {
  /** This line's own replay, while it runs. */
  replay: ReplayStatus | null;
  /** She is saying it for the first time. */
  speaking: boolean;
  /** The line is in the history, so its voice can be kept. */
  stored: boolean;
  keep: KeepState;
  disabled: boolean;
  onKeep: () => void;
  onPlay: () => void;
  onStop: () => void;
}) {
  const stop = replay ? '停止' : speaking ? '停止本句' : null;
  return (
    <span className="ws2-voice-marks" data-keep={keep} data-heard={replay?.phase ?? (speaking ? 'playing' : undefined)} lang="zh-CN"
      style={{ '--drop-after': `${DROP_AFTER_MS}ms` } as CSSProperties}>
      <span>
        {stored && <Tip label={KEEP_TIP[keep]} side="top">
          <button type="button" className="ws2-keep" aria-label="存下这句语音" aria-pressed={keep === 'kept'}
            aria-busy={keep === 'keeping'} disabled={disabled || keep === 'keeping'} onClick={onKeep}>
            <svg width="11" height="15" viewBox="0 0 11 15" aria-hidden="true">
              <path className="fill" d="M1 1h9v13l-4.5-3.6L1 14z" />
              <path className="line" d="M1 1h9v13l-4.5-3.6L1 14z" />
            </svg>
          </button>
        </Tip>}
        {stop ? (
          <Tip label={replay?.source === 'synthesized' ? '停止（补合成的声音）' : stop} side="top">
            <button type="button" className="ws2-hear" aria-label={stop} onClick={onStop}>
              <svg width="13" height="13" viewBox="0 0 13 13" aria-hidden="true"><path d="M3 3h7v7H3z" /></svg>
            </button>
          </Tip>
        ) : (
          <Tip label="重播" side="top">
            <button type="button" className="ws2-hear" aria-label="重播" disabled={disabled} onClick={onPlay}>
              <svg width="13" height="13" viewBox="0 0 13 13" aria-hidden="true"><path d="M3.5 2 11 6.5 3.5 11z" /></svg>
            </button>
          </Tip>
        )}
        {replay && (
          <span role="status" className="ws2-sr-only" data-testid="replay-status-bar">
            {replay.phase === 'loading' ? '正在准备语音…' : `正在重播${replay.source === 'synthesized' ? '（补合成）' : ''}`}
          </span>
        )}
      </span>
    </span>
  );
}
