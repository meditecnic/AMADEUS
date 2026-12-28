import { useEffect, useLayoutEffect, useRef, type CSSProperties } from 'react';
import { useExitPresence } from '../../design-system/useExitPresence';
import { useReducedMotion } from '../../design-system/useReducedMotion';
import type { VoiceCaptureState } from './VoiceCapture';
import { voiceUsable, type VoiceInputSettings } from './voice';
import './voiceSetup.css';

const MB = 1024 * 1024;

/** Voice input that cannot start says so over the composer, on the wall itself as the models are (modelDeck.css): what
 *  can turn speech into text, hung on the rule beside her lines, or one line when there is nothing to set up. */
export function VoiceSetup({ voice }: { voice: VoiceCaptureState }) {
  const { setup, notice, closeSetup } = voice;
  const shown = useExitPresence(setup, useReducedMotion());
  const ref = useRef<HTMLElement | null>(null);
  const up = setup ? 'setup' : notice ? 'note' : null;
  const drawn = shown.shown !== null;

  // The log steps back for as much as this takes, which changes with what it says.
  useLayoutEffect(() => {
    const el = ref.current;
    const composer = el?.closest('form');
    const page = composer?.parentElement;
    if (!up || !el || !composer || !page) return undefined;
    const fit = () => {
      const room = composer.getBoundingClientRect().top - page.getBoundingClientRect().top;
      if (room > 0) el.style.setProperty('--room', `${Math.floor(room - 36)}px`);
      page.style.setProperty('--deck', `${el.offsetHeight + 12}px`);
    };
    page.dataset.voice = '';
    fit();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(fit);
    observer?.observe(el);
    return () => { observer?.disconnect(); delete page.dataset.voice; };
  }, [up, drawn]);

  // Turning to anything else puts it away; the voice key asks again by itself.
  useEffect(() => {
    if (up !== 'setup') return undefined;
    const away = (event: MouseEvent) => {
      const at = event.target;
      if (at instanceof Element && !ref.current?.contains(at) && !at.closest('.ws2-voice')) closeSetup();
    };
    document.addEventListener('click', away);
    return () => document.removeEventListener('click', away);
  }, [up, closeSetup]);

  if (!drawn) {
    if (!notice) return null;
    return (
      <p ref={(el) => { ref.current = el; }} className="ws2-voice-note" role="alert">
        <span>{notice}</span>
        <button type="button" onClick={voice.dismissNotice}>知道了</button>
      </p>
    );
  }
  return (
    <section
      ref={(el) => { ref.current = el; }}
      className={`ws2-voice-setup${shown.leaving ? ' leaving' : ''}`}
      role={shown.leaving ? undefined : 'dialog'}
      aria-label={shown.leaving ? undefined : '语音识别设置'}
      aria-hidden={shown.leaving || undefined}
      inert={shown.leaving}
      onAnimationEnd={(event) => { if (shown.leaving && event.animationName === 'ws2-deck-out') shown.done(); }}
    >
      <Sources settings={shown.shown!} notice={notice} voice={voice} />
    </section>
  );
}

function Sources({ settings, notice, voice }: { settings: VoiceInputSettings; notice: string | null; voice: VoiceCaptureState }) {
  const model = settings.local_model;
  const fallback = settings.deepseek_asr_fallback;
  const runtimeMissing = model.runtime === 'missing';
  const local = model.state === 'ready' && !runtimeMissing;
  const downloading = model.state === 'downloading' && !runtimeMissing;
  const wanted = (model.state === 'absent' || model.state === 'failed') && !runtimeMissing;
  const percent = model.size_bytes ? Math.min(100, Math.round((model.downloaded_bytes / model.size_bytes) * 100)) : 0;
  const inUse = local ? 'local' : fallback.enabled && fallback.available ? 'deepseek' : null;
  return (
    <>
      <p className="lead">{notice ?? (voiceUsable(settings) ? '语音识别可以用了，再按一下麦克风就能说。' : '语音识别还没准备好。')}</p>
      <div className="source" data-in-use={inUse === 'local' || undefined} style={{ '--done': `${local ? 100 : downloading ? percent : 0}%` } as CSSProperties}>
        <i className="node" aria-hidden="true" />
        <strong>本机识别模型</strong>
        {wanted && (
          <button type="button" className="fetch" onClick={() => void voice.download()}>{model.state === 'failed' ? '重新下载' : '下载模型'}</button>
        )}
        {downloading && (
          <>
            <span className="state">正在下载 {percent}%</span>
            <progress aria-label="模型下载进度" max={100} value={percent} />
          </>
        )}
        {local && <span className="why">已就绪，录音不出本机。</span>}
        {runtimeMissing && (
          <span className="why">{model.state === 'ready' ? '模型文件在，但' : ''}本机缺语音识别运行库，本机转写用不了。重新安装 Amadeus 能补上。</span>
        )}
        {wanted && <span className="why">录音不出本机，约 {Math.round(model.size_bytes / MB)} MB，下载时逐个文件核对校验值。</span>}
        {!runtimeMissing && model.state === 'failed' && model.error && <span className="why is-bad" role="alert">{model.error}</span>}
        {!runtimeMissing && model.state !== 'ready' && model.manual_path && (
          <span className="why">也可以手动放进这个文件夹：<code><Path of={model.manual_path} /></code></span>
        )}
      </div>
      {fallback.visible && (
        <label className="source" data-in-use={inUse === 'deepseek' || undefined}>
          <i className="node" aria-hidden="true" />
          <strong>本机模型用不了时改用 DeepSeek 转写</strong>
          <input
            type="checkbox"
            checked={fallback.enabled}
            disabled={!fallback.available && !fallback.enabled}
            onChange={(event) => void voice.setFallback(event.target.checked)}
          />
          <span className="why">打开后，录音会发给 DeepSeek 转成文字。</span>
        </label>
      )}
      <button type="button" className="close" onClick={voice.closeSetup}>关闭</button>
    </>
  );
}

/** A folder whole. When it takes more than a line, its last part goes to the next one in one piece. */
function Path({ of }: { of: string }) {
  const last = Math.max(of.lastIndexOf('\\'), of.lastIndexOf('/')) + 1;
  return <>{of.slice(0, last)}<wbr /><span>{of.slice(last)}</span></>;
}
