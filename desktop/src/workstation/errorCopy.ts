/*
 * Error codes the workstation can show, said as people say them (audit B05): what happened and what you can do. The
 * codes themselves stay in the protocol; an unknown one falls back to the backend's own message.
 */

import type { ReplyEnding } from '../protocol.generated';
import { sanitizeDiagnosticsText } from '../security/sanitizeDiagnostics';

export type RuntimeChangeKind = 'provider' | 'model' | 'thinking';

export interface RuntimeErrorContext {
  kind: RuntimeChangeKind;
  /** The connection or model asked for, by its display name. */
  target: string;
  /** The connection the change was for (the asked-for one when switching connections). */
  targetProvider: string;
  /** What the conversation keeps using. */
  currentProvider: string;
  currentModel: string;
}

/** `session.runtime_error` for a model, connection or thinking change. null: nothing to say (a stale scope). */
export function runtimeErrorText(code: string, ctx: RuntimeErrorContext, message?: string): string | null {
  const kept = ctx.kind === 'model'
    ? `这段对话仍在使用 ${ctx.currentModel}。`
    : ctx.kind === 'provider' ? `这段对话仍在使用 ${ctx.currentProvider}。` : '已保留原配置。';
  const failed = ctx.kind === 'thinking' ? '没能切换思考档，' : `没能切换到 ${ctx.target}，`;
  switch (code) {
    case 'runtime_scope_mismatch':
      return null;
    case 'connection_closed':
      return '切换途中连接断开，已保留原配置；重连后将以服务端为准。';
    case 'socket_not_ready':
    case 'unauthenticated':
      return `和本地服务还没连好，${kept}连上后再试一次。`;
    case 'provider_busy':
      return `当前正在回复，暂时不能切换服务商，这段对话仍在使用 ${ctx.currentProvider}。`;
    case 'missing_credential':
      return `「${ctx.targetProvider}」还没有配置密钥或登录，已保留原配置。`;
    case 'model_unavailable':
      return ctx.kind === 'model'
        ? `「${ctx.target}」现在用不了，${kept}换一个模型试试。`
        : ctx.kind === 'provider'
          ? `「${ctx.target}」的模型现在用不了，${kept}可以在「系统 → 02 连接」里测一下。`
          : `当前模型现在用不了，没能切换思考档，${kept}`;
    case 'unknown_provider':
      return `找不到「${ctx.target}」这个连接，它可能刚被移除，${kept}`;
    case 'invalid_request':
      return `${failed}${kept}请重新选一次。`;
    case 'runtime_update_failed':
      return `${failed}${kept}请稍后再试。`;
    default:
      return message ? sanitizeDiagnosticsText(message) : null;
  }
}

const SESSION_ERRORS: Record<string, string> = {
  conversation_not_found: '这段对话已经不在了，可能已在别处删除。',
  conversation_switch_failed: '没能切换到这段对话，请稍后再试。',
  conversation_switch_timeout: '切换对话超时，已留在原来的对话，请稍后再试。',
  conversation_switch_disconnected: '和本地服务的连接断开了，这次切换没有完成，请重新选择。',
  switch_failed: '没能切换到这段对话，请稍后再试。',
  socket_not_ready: '和本地服务的连接断开了，连上后会自动回到这段对话。',
  connection_closed: '和本地服务的连接断开了，连上后会自动回到这段对话。',
  unauthenticated: '本地服务还没认出这个窗口，请重新连接后再试。',
  invalid_worldline: '这段对话不在当前世界线上，请从会话列表重新打开。',
  // These two leave you in the conversation you came from: say so, and point at what opens the other one.
  model_unavailable: '这段对话用的模型现在用不了，没能打开它，仍停在原来的对话。先到「系统 → 02 连接」测一下它的连接，再回来打开。',
  missing_credential: '这段对话用的连接还没有密钥或登录，没能打开它，仍停在原来的对话。先到「系统 → 02 连接」补上，再回来打开。',
};

/** A conversation that could not be opened or kept in sync. `known` is false for a code without its own sentence;
 *  the code then goes to the sentence's hover tip for a bug report, never onto the screen. */
export function sessionErrorText(code: string): { text: string; known: boolean } {
  const text = SESSION_ERRORS[code];
  return text ? { text, known: true } : { text: '会话同步失败，请稍后再试。', known: false };
}

/** A history conversation that could not be opened (`HTTP <status>` or `network`). */
export function openErrorText(code: string): { text: string; known: boolean } {
  if (code === 'conversation_erasure_pending') return { text: '正在更新这段对话，稍后会自动重试。', known: true };
  if (code === 'history_pending_timeout') return { text: '这段对话仍在更新，请稍后再打开。', known: true };
  if (code === 'HTTP 404') return { text: '这段对话已经不在了，可能已在别处删除。', known: true };
  if (code === 'network') return { text: '连不上本地服务，没能打开这段对话。连接恢复后再点一次。', known: true };
  return { text: '没能打开这段对话，请稍后重试。', known: false };
}

/** A new conversation that could not be made: what the server said (`model_unavailable`), or nothing it said. */
export function createErrorText(code?: string): string {
  return code === 'model_unavailable'
    ? '没能新建对话：当前模型用不了，请先在下方换一个模型。'
    : '没能新建对话，请稍后再试。';
}

/**
 * A failed turn's line in the log; the socket hook writes it as `SYSTEM ERROR: <the backend's message>`. The backend's
 * own Chinese sentences already say what to do and stand as they are. A technical one (`Server error`, a protocol
 * slip) is said in words, and the original is returned as `detail` for the line's hover tip.
 */
export function turnErrorText(message: string): { text: string; detail?: string } {
  const safe = sanitizeDiagnosticsText(message);
  if (/[\u3400-\u9fff]/.test(safe) && !/^(server error|http\b)/i.test(safe)) return { text: safe };
  return { text: '这一轮没有完成，请再发一次。一直这样的话，到「系统 → 02 连接」测一下当前连接。', detail: safe };
}

/** Why a reply stopped, and what to do about it when there is something to do. */
const ENDINGS: Record<ReplyEnding['reason'], string> = {
  stopped: '你按了停止',
  // Never shown: the person's next line says it.
  cut_in: '你接着说了下一句',
  interrupted: '中途断开了连接',
  length: '到了单次回复的长度上限',
  cut: '服务商那边中途断了',
  timeout: '服务商太久没有回应，稍后再试，或换一个模型',
  unreachable: '连不上服务商，请检查网络或代理',
  no_key: '这个连接还没有填密钥或登录',
  key_rejected: '服务商不认这个密钥，请换一个',
  balance: '服务商账户余额不足，充值后再试，或换一个连接',
  rate_limited: '服务商嫌请求太频繁，等一会儿再试',
  too_long: '这段对话超出了模型能读的长度，请新开一段，或换一个能读更长的模型',
  refused: '服务商的内容审核没有放行，请换个说法，或换一个模型',
  no_images: '这个模型不收图片，请换一个能看图的模型',
  model_missing: '服务商那边没有这个模型，请换一个',
  provider_down: '服务商那边出错了，稍后再试，或换一个模型',
  provider_error: '服务商没有接受这次请求',
  attachment: '附件没能读出来',
  empty: '模型没有给出能用的内容，再试一次，或换一个模型',
  failed: '应用内部出错了，再试一次',
  sign_in_again: 'ChatGPT 的登录失效了，请重新登录',
  plan_limit: 'ChatGPT 套餐的用量到上限了',
  plan_refused: 'ChatGPT 没有放行：这个账号、套餐或地区现在不能这样用',
};

function endingCause({ reason, detail }: ReplyEnding): { cause: string; detail?: string } {
  const words = detail ? sanitizeDiagnosticsText(detail) : undefined;
  if (words && reason === 'attachment') return { cause: words.replace(/。$/, '') };
  if (words && reason === 'provider_error') return { cause: `${ENDINGS[reason]}，它的原话是「${words}」` };
  return { cause: ENDINGS[reason], detail: words && `服务商的原话：${words}` };
}

/** The line at the end of a reply that is not whole, or in the place of one that never came. */
export function endingText(ending: ReplyEnding, said: boolean): { text: string; detail?: string } {
  const { cause, detail } = endingCause(ending);
  if (!said && ending.reason === 'length') {
    return { text: '没有回复：还没开口就到了长度上限，把思考档调低再试。', detail };
  }
  return { text: `${said ? '没说完' : '没有回复'}：${cause}。`, detail };
}

/** A second try at a reply brought none, and the first one is still there. */
export function failedRetryText(ending: ReplyEnding): string {
  return `没能重新生成，原来的回复还在：${endingCause(ending).cause}。`;
}
