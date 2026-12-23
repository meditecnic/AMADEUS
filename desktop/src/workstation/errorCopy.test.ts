import { describe, expect, it } from 'vitest';
import {
  createErrorText, endingText, failedRetryText, openErrorText, runtimeErrorText, sessionErrorText, turnErrorText, type RuntimeErrorContext,
} from './errorCopy';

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
    for (const code of ['conversation_not_found', 'conversation_switch_failed', 'conversation_switch_timeout',
      'conversation_switch_disconnected', 'switch_failed', 'socket_not_ready', 'connection_closed',
      'unauthenticated', 'invalid_worldline', 'model_unavailable', 'missing_credential']) {
      const { text, known } = sessionErrorText(code);
      expect(known, code).toBe(true);
      expect(text).not.toContain(code);
    }
    expect(sessionErrorText('history_store_locked')).toEqual({ text: '会话同步失败，请稍后再试。', known: false });
    expect(openErrorText('HTTP 404')).toEqual({ text: '这段对话已经不在了，可能已在别处删除。', known: true });
    expect(openErrorText('network').known).toBe(true);
    expect(openErrorText('HTTP 503')).toEqual({ text: '没能打开这段对话，请稍后重试。', known: false });
  });

  it('says only what is true after a conversation could not be opened ([427] rework)', () => {
    // The list is reread in the background and that can fail too: the sentence does not promise it.
    expect(sessionErrorText('conversation_not_found').text).not.toMatch(/列表|重新读取|刷新/);
    expect(sessionErrorText('conversation_switch_disconnected').text).toContain('这次切换没有完成');
    expect(sessionErrorText('conversation_switch_disconnected').text).not.toContain('连上后会自动回到这段对话');
    expect(sessionErrorText('connection_closed').text).toContain('连上后会自动回到这段对话');
    // A rejected target leaves you in the conversation you came from: the composer below belongs to that one, so the
    // sentence says where you are and points elsewhere, never at the model below.
    for (const code of ['model_unavailable', 'missing_credential']) {
      expect(sessionErrorText(code).text).toContain('仍停在原来的对话');
      expect(sessionErrorText(code).text).not.toContain('下方');
      expect(sessionErrorText(code).text).toContain('系统 → 02 连接');
    }
  });

  it('says a failed new conversation in words, never its status', () => {
    expect(createErrorText('model_unavailable')).toBe('没能新建对话：当前模型用不了，请先在下方换一个模型。');
    expect(createErrorText()).toBe('没能新建对话，请稍后再试。');
    expect(createErrorText('history_store_locked')).not.toMatch(/HTTP|history_store_locked/);
  });

  it('says a failed turn in words and keeps a technical original for the hover tip only', () => {
    // The backend's own Chinese sentences already say what to do.
    expect(turnErrorText('所选模型当前不可用，请刷新模型列表或选择其他模型。')).toEqual({ text: '所选模型当前不可用，请刷新模型列表或选择其他模型。' });
    expect(turnErrorText('Web Search 当前不可用，本轮未生成答案。').detail).toBeUndefined();
    // Anything else technical gets the general sentence.
    for (const message of ['Server error', 'Unknown frame type: x', 'TTS debug error', 'Invalid API Key']) {
      expect(turnErrorText(message)).toEqual({ text: '这一轮没有完成，请再发一次。一直这样的话，到「系统 → 02 连接」测一下当前连接。', detail: message });
    }
  });

  it('says in one plain sentence why a reply is not whole or never came, and what to do', () => {
    expect(endingText({ reason: 'stopped' }, true).text).toBe('没说完：你按了停止。');
    expect(endingText({ reason: 'cut' }, true).text).toBe('没说完：服务商那边中途断了。');
    expect(endingText({ reason: 'length' }, false).text).toContain('思考档');
    for (const [reason, words] of [
      ['balance', '充值'], ['key_rejected', '密钥'], ['too_long', '新开一段'], ['refused', '换个说法'],
      ['no_images', '能看图的模型'], ['rate_limited', '等一会儿'],
    ] as const) {
      const { text, detail } = endingText({ reason, detail: 'Upstream words' }, false);
      expect(text).toMatch(/^没有回复：[^。]+。$/);
      expect(text).toContain(words);
      expect(text).not.toContain('Upstream words');
      expect(detail).toContain('Upstream words');
    }
    // What nobody here recognises is quoted, and a sentence of the app's own about a file stands as it is.
    expect(endingText({ reason: 'provider_error', detail: 'temperature must be 1' }, false).text).toContain('「temperature must be 1」');
    expect(endingText({ reason: 'attachment', detail: '这份 PDF 超过 50 页。' }, false).text).toBe('没有回复：这份 PDF 超过 50 页。');
    expect(failedRetryText({ reason: 'balance' })).toContain('原来的回复还在');
  });

  it('redacts provider API keys if an unexpected backend error message ever includes one', () => {
    const aqKey = `AQ.${'Ab8RN6abcdef0123456789_xyz'}`;
    const glmKey = `4f8a9c12e3b4567890abcdef12345678.${'AbCdEf0123456789'}`;
    const turn = turnErrorText(`Upstream rejected ${aqKey} with status 401`);
    expect(turn.detail).not.toContain(aqKey);
    expect(turn.detail).toContain('[REDACTED_KEY]');
    const runtime = runtimeErrorText('unknown_code', ctx('provider'), `配置出错：${glmKey}`);
    expect(runtime).not.toContain(glmKey);
    expect(runtime).toContain('[REDACTED_KEY]');
  });
});
