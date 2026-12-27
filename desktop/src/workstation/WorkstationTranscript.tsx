import { memo, useState } from 'react';
import type { MemoryFailure } from '../protocol.generated';
import { retryFailedJob } from '../memory-space/archiveApi';
import { BilingualMessage } from '../components/BilingualMessage';
import type { Message } from '../hooks/useAmadeusWS';
import { RecordedMarks, ReferencedMarks, type MemoryOpenRequest } from '../memory-space/ChatMarks';
import { ActStatus, type Act } from './ActGlyph';
import type { SentenceArrivals } from './arrivalMemory';
import { ChalkNote } from './ChalkNote';
import { EMPTY_INVITE } from './copy';
import { SentExtras, onlyAttachments, type ThumbnailScope } from './composer/SentExtras';
import { ErrorText } from './logParts';
import { MessageMenu, type ReplayStatus, type TruncateTarget } from './MessageMenu';
import { ReplyEndNote, type EndingActions } from './ReplyEndNote';
import { SheetSlip } from './sheets/SheetSlip';
import { LookupMissNote } from './sheets/LookupMissNote';
import { SourcesNote } from './sheets/SourcesNote';
import type { KeepState } from './keptVoices';
import type { Sheet, TextSheet, TurnExtras } from './stage2/types';
import { VoiceMarks } from './VoiceMarks';

type Worldline = 'steins_gate' | 'beta';

/**
 * User message language tag: only when content includes real Japanese kana.
 * Hiragana / Katakana (incl. halfwidth). Han-only CJK (e.g. Chinese) must NOT
 * force lang="ja" — document root is zh-CN.
 */
export function contentHasJapaneseKana(text: string): boolean {
  return /[぀-ゟ゠-ヿｦ-ﾝ]/.test(text);
}

/** An empty conversation. Once she can be spoken to, SG has an invitation chalked on the sheet; β one line set where the
 *  composer's text starts, its full stop an ember, above the butterfly on the composer's edge (RestingButterfly).
 *  Before that both say what is missing. */
export function EmptyNote({
  worldline, kind, setupPending, usable, connecting, needsApiKey, access, message, canReconnect,
  onOpenConnections, onReconnect,
}: {
  worldline: Worldline;
  kind: string;
  setupPending: boolean;
  usable: boolean;
  connecting: boolean;
  needsApiKey: boolean;
  /** What gives the connection its access: 填写密钥, or 登录. */
  access: string;
  message: string;
  canReconnect: boolean;
  onOpenConnections: (at: 'key' | 'list') => void;
  onReconnect: () => void;
}) {
  const ready = usable && !needsApiKey;
  const head = setupPending ? '尚未接通' : usable ? EMPTY_INVITE[worldline] : connecting ? '正在接通' : '暂时无法接通';
  const said = message.replace(/^>\s*/, '');
  const actions = (
    <>
      {needsApiKey && (
        <div className="ws2-empty-actions">
          <button type="button" className="ws2-empty-action" onClick={() => onOpenConnections('key')}>
            {access}
          </button>
          <button type="button" className="ws2-empty-action is-quiet" onClick={() => onOpenConnections('list')}>
            换一个接入
          </button>
        </div>
      )}
      {canReconnect && (
        <div className="ws2-empty-actions">
          <button type="button" className="ws2-empty-action" onClick={onReconnect}>重新连接</button>
        </div>
      )}
    </>
  );
  if (worldline === 'steins_gate') {
    return (
      <div className="ws2-empty">
        <ChalkNote head={head} kind={kind} pointing={ready}>
          {!ready && <p className="ws2-empty-msg">{said}</p>}
          {actions}
        </ChalkNote>
      </div>
    );
  }
  return (
    <div className="ws2-empty">
      {ready ? <EmberLine line={head} /> : (
        <div className={`ws2-empty-note ${kind}`}>
          <h2 className="ws2-empty-head">{head}</h2>
          <p className="ws2-empty-msg">{said}</p>
          {actions}
        </div>
      )}
    </div>
  );
}

/** β's opening, set upright in her margin. The point that runs the stage's attractor writes the line: each word comes
 *  up hot behind it and cools, and the point stays on as its full stop, an ember breathing light onto the sheet. The
 *  heading is named by the whole line; the hot copy and the point are only drawn. */
function EmberLine({ line }: { line: string }) {
  const words = line.replace(/。$/, '');
  return (
    <h2 className="ws2-ember-line" aria-label={line}>
      <span className="ink" aria-hidden="true">{words}</span>
      <span className="heat" aria-hidden="true">{words}</span>
      <span className="point" aria-hidden="true"><i /></span>
    </h2>
  );
}

export interface WaysOut {
  onReconnect: () => void;
  onOpenConnections: (at: 'key' | 'list') => void;
}

/** `waysOut`: nothing can be said until the line is up again, and this is the last thing on the page. */
export function ErrorLine({ message, waysOut }: { message: Message; waysOut?: WaysOut }) {
  return (
    <article className="ws2-line ws2-line-error">
      <p className="system-error-content" role="alert"><ErrorText content={message.content} /></p>
      {waysOut && (
        <div className="ws2-ending">
          <button type="button" onClick={waysOut.onReconnect}>重新连接</button>
          <button type="button" onClick={() => waysOut.onOpenConnections('list')}>打开连接</button>
        </div>
      )}
    </article>
  );
}

function MemoryRetry({ failure, scope }: { failure: MemoryFailure; scope: ThumbnailScope }) {
  const [attempt, setAttempt] = useState<{ failure: MemoryFailure; state: 'sending' | 'sent' | 'error' }>();
  const state = attempt?.failure === failure ? attempt.state : undefined;
  if (state === 'sent') return null;

  const retry = async () => {
    if (scope.worldline !== 'steins_gate' && scope.worldline !== 'beta') return;
    setAttempt({ failure, state: 'sending' });
    const result = await retryFailedJob({
      sessionId: scope.sessionId, worldline: scope.worldline, identityMode: failure.identity_mode,
    }, failure.job_id);
    const sent = result.type === 'ok' && result.payload.job_id === failure.job_id
      && ['pending', 'processing', 'completed'].includes(String(result.payload.state));
    setAttempt({ failure, state: sent ? 'sent' : 'error' });
  };

  return (
    <div className="ws2-replay-bar">
      <span role="status">{state === 'error' ? '没能重试，请稍后再试。' : '这句没记下来'}</span>
      {failure.retryable && (
        <button type="button" disabled={state === 'sending'} onClick={retry}>
          {state === 'sending' ? '正在重试…' : '再试'}
        </button>
      )}
    </div>
  );
}

export const UserLine = memo(function UserLine({
  message, replay, disabled, speaker, editing, extras, thumbnailScope, onCopy, onTruncateRequest, onOpenMemory,
}: {
  message: Message;
  replay: ReplayStatus | null;
  disabled: boolean;
  speaker: string;
  editing: boolean;
  extras: TurnExtras | undefined;
  thumbnailScope?: ThumbnailScope;
  onCopy: (text: string, label: string) => void;
  onTruncateRequest: (target: TruncateTarget) => void;
  onOpenMemory: (request: MemoryOpenRequest) => void;
}) {
  return (
    <article className="ws2-line ws2-line-user" data-message-id={message.id} data-editing={editing || undefined}>
      <header><span className="ws2-who" data-testid="speaker-user" data-blank={speaker === '——' ? '' : undefined}>{speaker}</span></header>
      <MessageMenu
        message={message}
        replay={replay}
        disabled={disabled}
        onCopy={onCopy}
        onTruncateRequest={onTruncateRequest}
      />
      <SentExtras extras={extras} thumbnailScope={thumbnailScope} />
      {!onlyAttachments(message.content, extras) && (
        <p
          className="ws2-user-text"
          {...(contentHasJapaneseKana(message.content) ? { lang: 'ja' as const } : {})}
        >
          {message.content}
        </p>
      )}
      {message.memoryFailure && thumbnailScope && <MemoryRetry failure={message.memoryFailure} scope={thumbnailScope} />}
      <RecordedMarks messageId={message.id} changes={message.memoryRecorded} onOpen={onOpenMemory} />
    </article>
  );
});

export const KurisuLine = memo(function KurisuLine({
  message, lineNumber, replay, disabled, worldline, arriving, sentences, speakingId, sheets, pinnedSheetId, canPin,
  act, actDetail, activityBusy, canStopVoice, endingActions, onPin, onRegenerate, onReplay, onStopReplay, onStopVoice, onCopy,
  onTruncateRequest, onOpenMemory, keep, voiceOn, onKeep, speakingJa,
}: {
  message: Message;
  lineNumber?: string;
  replay: ReplayStatus | null;
  disabled: boolean;
  worldline: Worldline;
  /** The reply has just come in: it fades in once. */
  arriving: boolean;
  sentences: SentenceArrivals;
  speakingId: number | null;
  sheets: Sheet[];
  pinnedSheetId: string | undefined;
  canPin: boolean;
  /** What she is doing on this reply right now, said under it while it streams. */
  act: Act | null;
  actDetail?: string | null;
  activityBusy: boolean;
  canStopVoice: boolean;
  endingActions?: EndingActions;
  onPin: (sheet: TextSheet, from: HTMLElement) => void;
  onRegenerate?: (message: Message) => void;
  onReplay: (message: Message) => void;
  onStopReplay: () => void;
  onStopVoice: () => void;
  onCopy: (text: string, label: string) => void;
  onTruncateRequest: (target: TruncateTarget) => void;
  onOpenMemory: (request: MemoryOpenRequest) => void;
  keep: KeepState;
  /** Her voice is on; without it only a line already kept or playing carries the voice marks. */
  voiceOn: boolean;
  onKeep: (message: Message) => void;
  /** The sentence being heard, for a line without sentence alignment. */
  speakingJa?: string;
}) {
  const ownReplay = replay?.messageId === message.id ? replay : null;
  const stored = Boolean(message.dbId && !message.streaming);
  const marked = canStopVoice || (stored && (voiceOn || keep !== 'open' || Boolean(ownReplay)));
  return (
    <article className={`ws2-line ws2-line-kurisu${arriving ? ' ws2-arrive' : ''}`} data-message-id={message.id}>
      <header data-line-number={lineNumber}>
        <span className="ws2-who" data-testid="speaker-assistant">
          <span className="ws2-who-name" data-testid="speaker-assistant-primary">KURISU</span>
          <span className="ws2-who-sub" data-testid="speaker-assistant-secondary">Amadeus</span>
        </span>
      </header>
      <MessageMenu
        message={message}
        replay={replay}
        disabled={disabled}
        onRegenerate={onRegenerate}
        onReplay={onReplay}
        onStopReplay={onStopReplay}
        onCopy={onCopy}
        onTruncateRequest={onTruncateRequest}
      />
      <BilingualMessage
        layout="paragraph"
        segments={message.segments || []}
        streaming={Boolean(message.streaming)}
        fallbackJa={message.content}
        fallbackZh={message.translation}
        translationScope={message.translationScope}
        speakingId={speakingId}
        arriving={sentences}
        speakingJa={speakingJa}
        tail={marked ? (
          <VoiceMarks
            replay={ownReplay}
            speaking={canStopVoice}
            stored={stored}
            keep={keep}
            disabled={disabled}
            onKeep={() => onKeep(message)}
            onPlay={() => onReplay(message)}
            onStop={ownReplay ? onStopReplay : onStopVoice}
          />
        ) : null}
      />
      {sheets.map((sheet) => (sheet.kind === 'text' ? (
        <SheetSlip
          key={sheet.id}
          sheet={sheet}
          pinned={pinnedSheetId === sheet.id}
          canPin={canPin}
          onPin={onPin}
        />
      ) : null))}
      <SourcesNote sheets={sheets.filter((sheet) => sheet.kind === 'sources')} />
      {!message.streaming && message.lookupMissed?.length ? <LookupMissNote missed={message.lookupMissed} /> : null}
      {message.ending && message.ending.reason !== 'cut_in' && <ReplyEndNote message={message} ending={message.ending} actions={endingActions} />}
      {!message.streaming && message.memoryRefs ? (
        <ReferencedMarks messageId={message.id} refs={message.memoryRefs} onOpen={onOpenMemory} />
      ) : null}
      {act && (
        <div className="ws2-thinking" aria-busy={activityBusy}>
          <ActStatus act={act} detail={actDetail} worldline={worldline} testId="activity-operation-label" />
        </div>
      )}
    </article>
  );
});

export function QueuedTurnNotice({ taskId, text, onWithdraw }: { taskId: string; text: string | undefined; onWithdraw: () => void }) {
  const previewId = text ? `queued-${taskId}` : undefined;
  return (
    <div className="ws2-turn-notice">
      {text && <p id={previewId} className="ws2-queued-message">{text}</p>}
      <div className="ws2-replay-bar">
        <span role="status">她在等另一段回复结束。</span>
        <button type="button" aria-describedby={previewId} onClick={onWithdraw}>撤回排队</button>
      </div>
    </div>
  );
}
