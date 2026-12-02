import { describe, expect, it } from 'vitest';
import { openErrorText, runtimeErrorText, sessionErrorText, type RuntimeErrorContext } from './errorCopy';

const ctx = (kind: RuntimeErrorContext['kind']): RuntimeErrorContext => ({
  kind, target: kind === 'model' ? 'DeepSeek Pro' : 'Local', targetProvider: kind === 'provider' ? 'Local' : 'DeepSeek',
  currentProvider: 'DeepSeek', currentModel: 'DeepSeek Flash',
});

describe('errorCopy (B05: codes said in words)', () => {
  it('says every runtime_error code the backend sends, never the code itself', () => {
    const codes = ['connection_closed', 'socket_not_ready', 'unauthenticated', 'provider_busy', 'missing_credential',
      'model_unavailable', 'unknown_provider', 'invalid_request', 'runtime_update_failed'];
    for (const code of codes) {
      for (const kind of ['provider', 'model', 'thinking'] as const) {
        const text = runtimeErrorText(code, ctx(kind), 'backend words');
        expect(text, `${code}/${kind}`).toBeTruthy();
        expect(text).not.toContain(code);
        expect(text).not.toContain('backend words');
        // What happened, and what is kept: the user is never left guessing whether anything changed.
        expect(text).toMatch(/已保留原配置|仍在使用|以服务端为准/);
      }
    }
    expect(runtimeErrorText('model_unavailable', ctx('model'))).toBe('「DeepSeek Pro」现在用不了，这段对话仍在使用 DeepSeek Flash。换一个模型试试。');
    expect(runtimeErrorText('runtime_update_failed', ctx('provider'))).toBe('没能切换到 Local，这段对话仍在使用 DeepSeek。请稍后再试。');
  });

  it('stays silent on a stale scope and falls back to the backend message only for an unknown code', () => {
    expect(runtimeErrorText('runtime_scope_mismatch', ctx('model'), 'x')).toBeNull();
    expect(runtimeErrorText('quota_paused', ctx('model'), '后端提示：额度暂停。')).toBe('后端提示：额度暂停。');
    expect(runtimeErrorText('quota_paused', ctx('model'))).toBeNull();
  });

  it('says conversation errors in words and keeps the code only when it has no sentence', () => {
    for (const code of ['conversation_not_found', 'conversation_switch_failed', 'switch_failed', 'socket_not_ready',
      'connection_closed', 'unauthenticated', 'invalid_worldline', 'model_unavailable', 'missing_credential']) {
      const { text, known } = sessionErrorText(code);
      expect(known, code).toBe(true);
      expect(text).not.toContain(code);
    }
    expect(sessionErrorText('history_store_locked')).toEqual({ text: '会话同步失败，请稍后再试。', known: false });
    expect(openErrorText('HTTP 404')).toEqual({ text: '这段对话已经不在了，可能已在别处删除。', known: true });
    expect(openErrorText('network').known).toBe(true);
    expect(openErrorText('HTTP 503')).toEqual({ text: '没能打开这段对话，请稍后重试。', known: false });
  });
});
