/*
 * Error codes the workstation can show, said as people say them (audit B05): what happened and what you can do. The
 * codes themselves stay in the protocol; an unknown one falls back to the backend's own message.
 */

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
      return `「${ctx.targetProvider}」还没有配置密钥，已保留原配置。`;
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
      return message || null;
  }
}

const SESSION_ERRORS: Record<string, string> = {
  conversation_not_found: '这段对话已经不在了，可能已在别处删除；列表已重新读取。',
  conversation_switch_failed: '没能切换到这段对话，请稍后再试。',
  switch_failed: '没能切换到这段对话，请稍后再试。',
  socket_not_ready: '和本地服务的连接断开了，连上后会自动回到这段对话。',
  connection_closed: '和本地服务的连接断开了，连上后会自动回到这段对话。',
  unauthenticated: '本地服务还没认出这个窗口，请重新连接后再试。',
  invalid_worldline: '这段对话不在当前世界线上，请从会话列表重新打开。',
  model_unavailable: '这段对话用的模型现在用不了，请在下方换一个模型。',
  missing_credential: '这段对话用的连接还没有密钥，请先在「系统 → 02 连接」里填写。',
};

/** A conversation that could not be opened or kept in sync. `known` is false for a code without its own sentence,
 *  which then keeps the code beside the general sentence for a bug report. */
export function sessionErrorText(code: string): { text: string; known: boolean } {
  const text = SESSION_ERRORS[code];
  return text ? { text, known: true } : { text: '会话同步失败，请稍后再试。', known: false };
}

/** A history conversation that could not be opened (`HTTP <status>` or `network`). */
export function openErrorText(code: string): { text: string; known: boolean } {
  if (code === 'HTTP 404') return { text: '这段对话已经不在了，可能已在别处删除。', known: true };
  if (code === 'network') return { text: '连不上本地服务，没能打开这段对话。连接恢复后再点一次。', known: true };
  return { text: '没能打开这段对话，请稍后重试。', known: false };
}
