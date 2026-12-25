import { useCallback, useEffect, useState } from 'react';
import { readChatGPT, type ChatGPTAccount } from '../connectApi';

/** Where ChatGPT shows how much of the plan is used and what each app may use. */
export const PLAN_USAGE_URL = 'https://chatgpt.com/settings/usage';

const PROBLEMS: Record<NonNullable<ChatGPTAccount['problem']>, string> = {
  denied: '网页上选了不同意，没有接上。',
  plan_not_allowed: '登录成了，但没有允许使用套餐。再登录一次，把那一项也同意上。',
  timeout: '等了 10 分钟，网页那边没有回音。',
  different_account: '网页里登录的不是上次那个账号。要换成它，请选「换一个账号」。',
  browser: '没能打开浏览器。',
  unreachable: '连不上 OpenAI，请检查网络或代理。',
  rejected: 'OpenAI 的答复没有通过检查，请再试一次。',
  clock: '这台电脑的时间不准，校准以后再试。',
  storage: '登录信息在这台电脑上存不进去或读不出来，请再试一次。',
  ended: '登录失效了，请重新登录。',
  not_revoked: '这台电脑上已经退出，但 ChatGPT 没有确认。可以到 ChatGPT 的设置里断开 Amadeus。',
};

export const problemText = (account: ChatGPTAccount | null) => (account?.problem ? PROBLEMS[account.problem] : null);

/** How the sign-in stands; read again whenever `at` changes, and every second while the browser has it. */
export function useChatGPTAccount(wanted: boolean, at?: unknown) {
  const [account, setAccount] = useState<ChatGPTAccount | null>(null);
  const waiting = account?.state === 'waiting';

  const read = useCallback(() => readChatGPT().then(setAccount, () => undefined), []);
  useEffect(() => { if (wanted) void read(); }, [wanted, at, read]);
  useEffect(() => {
    if (!wanted || !waiting) return undefined;
    const timer = window.setInterval(() => { void read(); }, 1000);
    return () => window.clearInterval(timer);
  }, [wanted, waiting, read]);

  return [account, setAccount] as const;
}
