import { useEffect, useRef, useState, type RefObject } from 'react';
import type { ProviderMetadata } from '../../components/ProviderControls';
import { refreshCapabilities } from '../capabilities';
import { cancelChatGPTSignIn, connectError, listModels, signInWithChatGPT, type ChatGPTAccount } from '../connectApi';
import type { CatalogEntry } from '../providerCatalog';
import { ProviderMark } from '../ProviderMark';
import { problemText, useChatGPTAccount } from './chatgpt';
import { ConnectionSheet, type ConnectionActions } from './ConnectionSheet';

/** Signing in with ChatGPT. The page is opened by the backend; here one only starts it, waits and sees the result. */
export function ChatGPTSheet({ anchor, entry, existing, locked, onUse, onReload, onConfigChanged, leaving, onExited, onClose }: ConnectionActions & {
  anchor: RefObject<HTMLDivElement | null>;
  entry: CatalogEntry;
  existing?: ProviderMetadata;
  leaving?: boolean;
  onExited?: () => void;
  onClose: () => void;
}) {
  const [account, setAccount] = useChatGPTAccount(true);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [settled, setSettled] = useState(false);
  const another = useRef(false);
  const state = account?.state;
  const model = existing?.default_model;

  const signIn = (as: 'last' | 'another') => {
    another.current = as === 'another';
    void act(() => signInWithChatGPT(another.current));
  };

  const act = async (work: () => Promise<ChatGPTAccount | void>) => {
    setBusy(true);
    setFailure(null);
    try {
      const next = await work();
      if (next) setAccount(next);
    } catch (reason) {
      const words = connectError(reason);
      setFailure(`${words.title}。${words.fix}`);
    } finally {
      setBusy(false);
    }
  };

  const changed = async () => {
    refreshCapabilities('chatgpt');
    onConfigChanged('chatgpt');
    await onReload();
  };
  const latest = useRef({ changed, waiting: false });
  latest.current = { changed, waiting: state === 'waiting' };

  useEffect(() => {
    if (state === 'connected') void latest.current.changed().catch(() => undefined).finally(() => setSettled(true));
  }, [state]);
  // Whoever leaves while the browser is still at it does not want it any more.
  useEffect(() => () => { if (latest.current.waiting) void cancelChatGPTSignIn().catch(() => undefined); }, []);

  const problem = failure ?? (state === 'waiting' ? null : problemText(account));
  return (
    <ConnectionSheet
      anchor={anchor}
      title={entry.name}
      sub="用你自己的 ChatGPT 套餐，不用密钥。"
      onClose={onClose}
      leaving={leaving}
      onExited={onExited}
      mark={<ProviderMark provider={{ id: 'chatgpt', display_name: entry.name }} />}
    >
      <div className="ws2-cx-connect">
        {state === 'connected' ? (
          <p className="ws2-m-flag" role="status">
            {account?.email ? `已登录 ${account.email}。` : '已登录。'}
            {settled && !model ? '还没读到它能用的模型。' : null}
          </p>
        ) : state === 'waiting' ? (
          <p className="ws2-m-flag" role="status">在浏览器里登录并同意，然后回到这里。</p>
        ) : (
          <>
            <p className="ws2-m-note">在浏览器里登录并同意就行。登录信息加密后只存在这台电脑上。</p>
            <p className="ws2-m-note">她说一句话，背后要多发几次请求（字幕、记忆、标题、手记），都从套餐里扣。</p>
          </>
        )}
        {problem ? <p className="ws2-m-flag is-bad" role="alert">{problem}</p> : null}
        <div className="ws2-cx-actions">
          {state === 'connected' ? (
            <>
              <button type="button" className="ws2-m-link" onClick={onClose}>完成</button>
              {model ? (
                <button type="button" className="ws2-m-btn" disabled={locked} onClick={() => { onUse('chatgpt', model); onClose(); }}>
                  现在就用它
                </button>
              ) : settled ? (
                <button
                  type="button"
                  className="ws2-m-btn"
                  disabled={busy}
                  onClick={() => { void act(async () => { await listModels('chatgpt'); await changed(); }); }}
                >
                  再读一次
                </button>
              ) : null}
            </>
          ) : state === 'waiting' ? (
            <>
              <button type="button" className="ws2-m-link" disabled={busy} onClick={() => { void act(cancelChatGPTSignIn); }}>取消登录</button>
              <button type="button" className="ws2-m-btn" disabled={busy} onClick={() => signIn(another.current ? 'another' : 'last')}>
                重新打开网页
              </button>
            </>
          ) : (
            <>
              {account?.known ? (
                <button type="button" className="ws2-m-link" disabled={busy} onClick={() => signIn('another')}>
                  换一个账号
                </button>
              ) : null}
              <button
                type="button"
                className="ws2-m-btn"
                disabled={busy || !account}
                data-autofocus
                onClick={() => signIn('last')}
              >
                {account?.known && account.email ? `用 ${account.email} 登录` : '用 ChatGPT 登录'}
              </button>
            </>
          )}
        </div>
      </div>
    </ConnectionSheet>
  );
}
