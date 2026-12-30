import { useLayoutEffect, useRef } from 'react';
import { PresenceToast } from '../design-system/PresenceToast';
import { openErrorText, sessionErrorText } from './errorCopy';
import { Tip } from './Tip';

/** Plain explanations for worldline switch failure codes; the code itself is never shown. */
const WORLDLINE_ERROR_HINTS: Record<string, string> = {
  socket_not_ready: '和本地服务的连接还没就绪，请等连接恢复后再试。',
  connection_closed: '跃迁途中和本地服务断开了，请等连接恢复后再试。',
  session_rejected: '当前对话还没有连上模型，请先在「连接」里检查后再试。',
};

export interface SessionToastError {
  kind: 'session' | 'worldline';
  code: string;
}

/** The stack's height as far as the log's top edge: its own top offset off --ws-head, and its padding below (notices.css). */
const BAND = 78 - 8 + 26;

/** Tells the page how much of the header the notices take, so the session title can end before them (topbar.css), and how
 *  far they hang below it, so the log can fade out before them (conversation.css). */
function useNoticeRoom() {
  const stack = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = stack.current;
    const page = el?.parentElement;
    if (!el || !page || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(([entry]) => {
      const { width } = entry.contentRect;
      const under = el.getBoundingClientRect().height - BAND;
      if (width) page.style.setProperty('--notice-room', `${Math.ceil(width) + 16}px`);
      else page.style.removeProperty('--notice-room');
      if (width && under > 0) page.style.setProperty('--notice-under', `${Math.ceil(under) + 20}px`);
      else page.style.removeProperty('--notice-under');
    });
    ro.observe(el);
    return () => { ro.disconnect(); page.style.removeProperty('--notice-room'); page.style.removeProperty('--notice-under'); };
  }, []);
  return stack;
}

/** A sentence that would run to a fourth line in the header's cell is given a wider one (notices.css). */
const said = (text: string) => `audio-error-msg${text.length > 42 ? ' is-long' : ''}`;

function Close({ onClick }: { onClick: () => void }) {
  return (
    <button type="button" className="ws2-toast-close" aria-label="关闭提示" onClick={onClick}>
      <svg viewBox="0 0 10 10" aria-hidden="true"><path d="M1.5 1.5l7 7M8.5 1.5l-7 7" /></svg>
    </button>
  );
}

export function WorkstationToasts({
  deletedRefreshFailed,
  onRetryRefresh,
  onDismissDeletedRefresh,
  sessionError,
  onDismissSessionError,
  openError,
  onDismissOpenError,
  createError,
  onDismissCreateError,
  audioError,
  onDismissAudioError,
  audioInfo,
  assetPackError,
  onDismissAssetPackError,
  assetPackInfo,
  messageError,
  onDismissMessageError,
  messageInfo,
}: {
  deletedRefreshFailed: boolean;
  onRetryRefresh: () => void;
  onDismissDeletedRefresh: () => void;
  sessionError: SessionToastError | null;
  onDismissSessionError: () => void;
  openError: string | null;
  onDismissOpenError: () => void;
  createError: string | null;
  onDismissCreateError: () => void;
  audioError: string | null;
  onDismissAudioError: () => void;
  audioInfo: { code: string } | null;
  assetPackError: string | null;
  onDismissAssetPackError: () => void;
  assetPackInfo: { text: string } | null;
  messageError: string | null;
  onDismissMessageError: () => void;
  messageInfo: { text: string } | null;
}) {
  const stack = useNoticeRoom();
  return (
    <div ref={stack} className="ws2-toasts">
      <PresenceToast
        open={deletedRefreshFailed}
        className="audio-error-toast session-error-toast"
        role="status"
      >
        {() => (
          <>
            <div className="ws2-toast-body">
              <span className="audio-error-msg">会话已删除，但列表刷新失败。</span>
              <button type="button" onClick={onRetryRefresh}>重试刷新</button>
            </div>
            <Close onClick={onDismissDeletedRefresh} />
          </>
        )}
      </PresenceToast>

      <PresenceToast
        value={sessionError}
        className="audio-error-toast session-error-toast"
        testId="session-error-toast"
        role="status"
      >
        {(err) => (err.kind === 'session' ? (
          <>
            <div className="ws2-toast-body">
              <Tip label={sessionErrorText(err.code).known ? undefined : err.code} side="top" align="start">
                <span className={said(sessionErrorText(err.code).text)} data-code={err.code}>{sessionErrorText(err.code).text}</span>
              </Tip>
            </div>
            <Close onClick={onDismissSessionError} />
          </>
        ) : (
          <>
            <div className="ws2-toast-body">
              <span className="audio-error-msg">
                世界线切换失败，已留在原来的世界线。{WORLDLINE_ERROR_HINTS[err.code] ?? '请稍后再试。'}
              </span>
              <button type="button" className="quiet" onClick={onDismissSessionError}>知道了</button>
            </div>
          </>
        ))}
      </PresenceToast>

      <PresenceToast
        value={openError}
        className="audio-error-toast session-error-toast"
        testId="conversation-open-error-toast"
        role="status"
      >
        {(code) => (
          <>
            <div className="ws2-toast-body" data-code={code}>
              <Tip label={openErrorText(code).known ? undefined : code} side="top" align="start">
                <span className={said(openErrorText(code).text)}>{openErrorText(code).text}</span>
              </Tip>
            </div>
            <Close onClick={onDismissOpenError} />
          </>
        )}
      </PresenceToast>

      <PresenceToast
        value={createError}
        className="audio-error-toast session-error-toast"
        role="alert"
      >
        {(message) => (
          <>
            <div className="ws2-toast-body">
              <span className={said(message)}>{message}</span>
            </div>
            <Close onClick={onDismissCreateError} />
          </>
        )}
      </PresenceToast>

      <PresenceToast
        value={audioError}
        className="audio-error-toast"
        testId="audio-error-toast"
        role="alert"
      >
        {(err) => (
          <>
            <div className="ws2-toast-body">
              <Tip label={`TTS · ${err}`} side="top" align="start">
                <span className="audio-error-msg" data-code={err}>
                  {(err === 'service_error' || err === 'service_unavailable') && '语音服务没连上，这一轮只显示文字。到「声音」里看看缺什么。'}
                  {err === 'no_reference' && '还没有参考录音，读不出声。到「声音」里导入。'}
                  {err === 'unknown' && '语音出了点问题，这一轮只显示文字。'}
                  {!['service_error', 'service_unavailable', 'no_reference', 'unknown'].includes(err) && '语音未能播放，这一轮只显示文字。'}
                </span>
              </Tip>
            </div>
            <Close onClick={onDismissAudioError} />
          </>
        )}
      </PresenceToast>

      <PresenceToast
        value={audioInfo}
        className="audio-error-toast info"
        testId={audioError ? 'audio-info-toast' : 'audio-error-toast'}
        role="status"
      >
        {(info) => (
          <div className="ws2-toast-body">
            <span className="audio-error-msg">
              {info.code === 'action_only' && '这句是动作描写，不朗读。'}
              {info.code === 'tts_absent' && '未检测到语音服务，自动朗读已关闭，只显示文字。可在「声音」里重新打开。'}
            </span>
          </div>
        )}
      </PresenceToast>

      <PresenceToast
        value={assetPackError}
        className="audio-error-toast"
        testId="asset-pack-toast"
        role="alert"
      >
        {(text) => (
          <>
            <div className="ws2-toast-body">
              <span className={said(text)}>{text}</span>
            </div>
            <Close onClick={onDismissAssetPackError} />
          </>
        )}
      </PresenceToast>

      <PresenceToast
        value={assetPackInfo}
        className="audio-error-toast info"
        testId={assetPackError ? 'asset-pack-info-toast' : 'asset-pack-toast'}
        role="status"
      >
        {(info) => (
          <div className="ws2-toast-body">
            <span className="audio-error-msg">{info.text}</span>
          </div>
        )}
      </PresenceToast>

      <PresenceToast
        value={messageError}
        className="audio-error-toast"
        testId="message-action-toast"
        role="alert"
      >
        {(text) => (
          <>
            <div className="ws2-toast-body">
              <span className={said(text)}>{text}</span>
            </div>
            <Close onClick={onDismissMessageError} />
          </>
        )}
      </PresenceToast>

      <PresenceToast
        value={messageInfo}
        className="audio-error-toast info"
        testId={messageError ? 'message-action-info-toast' : 'message-action-toast'}
        role="status"
      >
        {(info) => (
          <div className="ws2-toast-body">
            <span className="audio-error-msg">{info.text}</span>
          </div>
        )}
      </PresenceToast>
    </div>
  );
}
