import { RelocationRestartBanner, type DataRelocationState } from './DataPanel';
import { NoticeSlot } from './NoticeSlot';
import { accessWords } from './providerCatalog';
import { RestoreNotice } from './RestoreNotice';
import type { LeftOut } from '../hooks/useAmadeusWS';

const LEFT_OUT: Record<LeftOut, string> = {
  vision_degraded: '这个模型看不到图片，前面的图这次没带上。',
  history_trimmed: '这段对话太长了，最早的部分她这次看不到。',
};

export interface WorkstationNoticesProps {
  isSettingsOpen: boolean;
  dataRelocation: DataRelocationState | null;
  onRelocationChange: (state: DataRelocationState | null) => void;
  providerGone: boolean;
  activeProviderDisplayName?: string;
  activeProviderId: string;
  reconnectStopped: boolean;
  reconnecting: boolean;
  linkLost: boolean;
  reconnectStopMessage: string | null;
  retryCount: string;
  hasVisibleMessages: boolean;
  onReconnect: () => void;
  needsApiKey: boolean;
  onOpenConnections: (target: 'key' | 'list') => void;
  messageTooLong: boolean;
  modelApplyError: string | null;
  onDismissModelApplyError: () => void;
  nextTurnNotice: string | null;
  leftOut: LeftOut | null;
  onDismissLeftOut: () => void;
  restoreFailure: { dismiss: () => void } | null;
  onOpenData: () => void;
}

export function WorkstationNotices({
  isSettingsOpen,
  dataRelocation,
  onRelocationChange,
  providerGone,
  activeProviderDisplayName,
  activeProviderId,
  reconnectStopped,
  reconnecting,
  linkLost,
  reconnectStopMessage,
  retryCount,
  hasVisibleMessages,
  onReconnect,
  needsApiKey,
  onOpenConnections,
  messageTooLong,
  modelApplyError,
  onDismissModelApplyError,
  nextTurnNotice,
  leftOut,
  onDismissLeftOut,
  restoreFailure,
  onOpenData,
}: WorkstationNoticesProps) {
  return (
    <NoticeSlot notices={[
      !isSettingsOpen && dataRelocation && {
        key: 'relocation',
        node: <RelocationRestartBanner state={dataRelocation} onUpdate={onRelocationChange} />,
      },
      providerGone && {
        key: 'provider-gone',
        node: (
          <div className="ws2-provider-gone" role="status">
            这段对话原来使用的「{activeProviderDisplayName || '接入'}」已被移除。聊天记录仍在；请在下方重新选择模型后继续，不会自动换到其他厂商。
          </div>
        ),
      },
      (reconnectStopped || reconnecting || linkLost) && hasVisibleMessages && {
        key: 'link',
        node: (
          <div className={`ws2-link-state${linkLost || reconnectStopped ? ' is-lost' : ''}`} role="status">
            <span>{reconnectStopMessage ?? (linkLost ? '自动重连没有成功，请重新打开 AMADEUS。' : `连接中断，正在自动重连（${retryCount}）。`)}</span>
            {(linkLost || reconnectStopped) && (
              <span className="ws2-notice-ways"><button type="button" onClick={onReconnect}>重新连接</button></span>
            )}
          </div>
        ),
      },
      needsApiKey && !providerGone && hasVisibleMessages && {
        key: 'key-missing',
        node: (
          <div className="ws2-key-missing" role="status">
            <span>「{activeProviderDisplayName || activeProviderId}」{accessWords(activeProviderId).missing}，她现在听不到你。</span>
            <span className="ws2-notice-ways">
              <button type="button" onClick={() => onOpenConnections('key')}>{accessWords(activeProviderId).act}</button>
              <button type="button" onClick={() => onOpenConnections('list')}>换一个接入</button>
            </span>
          </div>
        ),
      },
      messageTooLong && {
        key: 'too-long',
        node: <div className="ws2-apply-error" role="alert"><span>消息太长了，请分几次发（上限 8000 字）。</span></div>,
      },
      modelApplyError && {
        key: 'apply-error',
        node: (
          <div className="ws2-apply-error" role="alert">
            <span>{modelApplyError}</span>
            <span className="ws2-notice-ways">
              <button type="button" className="quiet" aria-label="关闭提示" onClick={onDismissModelApplyError}>知道了</button>
            </span>
          </div>
        ),
      },
      nextTurnNotice && {
        key: 'next-turn',
        node: <div className="ws2-pending" role="status"><span>{nextTurnNotice}</span></div>,
      },
      leftOut && {
        key: 'left-out',
        node: (
          <div className="ws2-pending" role="status">
            <span>{LEFT_OUT[leftOut]}</span>
            <span className="ws2-notice-ways">
              <button type="button" className="quiet" onClick={onDismissLeftOut}>知道了</button>
            </span>
          </div>
        ),
      },
      restoreFailure && {
        key: 'restore',
        node: <RestoreNotice onOpen={onOpenData} onDismiss={restoreFailure.dismiss} />,
      },
    ]} />
  );
}
