import type { Message } from '../hooks/useAmadeusWS';
import { hasReply } from '../hooks/amadeusWS/transcript';
import type { ReplyEnding } from '../protocol.generated';
import { PLAN_USAGE_URL } from './connections/chatgpt';
import { endingText } from './errorCopy';
import { openExternal } from './shell';
import { Tip } from './Tip';

/** What can be done about the last reply while nothing else is running. */
export interface EndingActions {
  onContinue?: () => void;
  onRetry?: (message: Message) => void;
  onOpenConnections: (at: 'key' | 'list') => void;
}

const AT_CONNECTION: Partial<Record<ReplyEnding['reason'], 'key' | 'list'>> = {
  no_key: 'key', key_rejected: 'key', balance: 'list', sign_in_again: 'key',
};

/** Under a reply that is not whole: why it stopped, and what to do. In place of one that never came: why there is none. */
export function ReplyEndNote({ message, ending, actions }: {
  message: Message;
  ending: ReplyEnding;
  actions: EndingActions | undefined;
}) {
  const said = hasReply(message);
  const { text, detail } = endingText(ending, said);
  const connection = AT_CONNECTION[ending.reason];
  return (
    <div className="ws2-ending" role="note">
      <Tip label={detail} side="top" align="start"><span className="ws2-ending-text">{text}</span></Tip>
      {actions && connection && (
        <button type="button" onClick={() => actions.onOpenConnections(connection)}>打开连接</button>
      )}
      {ending.reason === 'plan_limit' && (
        <button type="button" onClick={() => { void openExternal(PLAN_USAGE_URL).catch(() => undefined); }}>管理用量</button>
      )}
      {said && ending.reason !== 'stopped' && actions?.onContinue && (
        <button type="button" onClick={actions.onContinue}>接着说</button>
      )}
      {!said && message.dbId && actions?.onRetry && (
        <button type="button" onClick={() => actions.onRetry?.(message)}>再试一次</button>
      )}
    </div>
  );
}

/** The line of a turn that got no reply. The app says so, not her. */
export function NoReplyLine({ message, ending, actions }: {
  message: Message;
  ending: ReplyEnding;
  actions: EndingActions | undefined;
}) {
  const wanted = ending.reason === 'stopped';
  return (
    <article className={`ws2-line ws2-line-error${wanted ? ' is-wanted' : ''}`} data-message-id={message.id}>
      {!wanted && <><span className="ws2-err-tag">出错</span><span className="ws2-vh">：</span></>}
      <ReplyEndNote message={message} ending={ending} actions={actions} />
    </article>
  );
}
