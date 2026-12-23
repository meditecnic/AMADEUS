import { useEffect, useState } from 'react';
import { refreshCapabilities } from '../capabilities';
import { socketTranscriber, VoiceSettingsError, type VoiceInputSettings } from '../composer/voice';
import { useSystemMenuRefreshKey } from '../SystemMenu';
import '../searchPool.css';

const MB = 1024 * 1024;

/** Who turns speech into text: the model on this machine, and DeepSeek only while that one cannot. */
export function VoiceSection({ relocating }: { relocating?: boolean }) {
  const [settings, setSettings] = useState<VoiceInputSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const refreshKey = useSystemMenuRefreshKey('connections');
  const model = settings?.local_model;
  const downloading = model?.state === 'downloading';

  useEffect(() => {
    let live = true;
    const read = () => socketTranscriber.settings().then(
      (next) => { if (live && next) setSettings(next); },
      () => undefined,
    );
    void read();
    const timer = downloading ? window.setInterval(() => void read(), 700) : undefined;
    return () => {
      live = false;
      window.clearInterval(timer);
      if (downloading) refreshCapabilities();
    };
  }, [downloading, refreshKey]);

  if (!settings || !model) return null;

  const change = async (call: Promise<VoiceInputSettings | null>) => {
    setBusy(true);
    setError(null);
    try {
      const next = await call;
      if (next) setSettings(next); else setError('没能改成，再试一次。');
      refreshCapabilities();
    } catch (err) {
      setError(err instanceof VoiceSettingsError ? err.message : '没能改成，再试一次。');
    } finally {
      setBusy(false);
    }
  };

  const fallback = settings.deepseek_asr_fallback;
  const noRuntime = model.runtime === 'missing';
  const local = model.state === 'ready' && !noRuntime;
  const viaDeepSeek = !local && fallback.enabled && fallback.available;
  const percent = model.size_bytes ? Math.min(100, Math.round((model.downloaded_bytes / model.size_bytes) * 100)) : 0;
  const locked = busy || relocating;
  return (
    <section className="ws2-m-sec ws2-sp" aria-labelledby="ws2-cx-voice">
      <div className="ws2-m-group" id="ws2-cx-voice">语音输入</div>
      <div className="ws2-sp-chain">
        <div className={`ws2-sp-link${local ? ' is-next' : ' is-skipped'}`} aria-current={local ? 'true' : undefined}>
          <i className="node" aria-hidden="true" />
          <span className="what"><b>本机识别</b></span>
          {local ? <span className="ws2-sp-state">在用</span>
            : downloading ? <span className="ws2-sp-state" role="status">下载中 {percent}%</span>
              : noRuntime ? <span className="ws2-sp-state">用不了</span>
                : (
                  <button type="button" className="ws2-m-btn ws2-sp-fill" disabled={locked}
                    onClick={() => { void change(socketTranscriber.download()); }}>
                    {model.state === 'failed' ? '重新下载' : '下载模型'}
                  </button>
                )}
          <p className="ws2-sp-why">
            {noRuntime ? '缺语音识别运行库，重新安装 Amadeus 能补上。'
              : model.state === 'failed' ? `没下载成：${model.error ?? '请再试一次'}`
                : local ? '录音不出这台电脑。' : `约 ${Math.round(model.size_bytes / MB)} MB，下好后自动改用它，录音不出这台电脑。`}
          </p>
        </div>
        {fallback.visible ? (
          <div className={`ws2-sp-link${viaDeepSeek ? ' is-next' : ' is-skipped'}`} aria-current={viaDeepSeek ? 'true' : undefined}>
            <i className="node" aria-hidden="true" />
            <span className="what"><b>DeepSeek 转写</b><span className="ws2-sp-cost">按秒计费</span></span>
            <button type="button" className={`ws2-led${fallback.enabled ? ' on' : ''}`} aria-pressed={fallback.enabled}
              aria-label="本机识别用不了时用 DeepSeek 转写（按秒计费）" disabled={locked || (!fallback.available && !fallback.enabled)}
              onClick={() => { void change(socketTranscriber.setFallback(!fallback.enabled)); }}><i />开启</button>
            <p className="ws2-sp-why">只在本机识别用不了时才用，录音会发给 DeepSeek。</p>
          </div>
        ) : null}
      </div>
      {error ? <p className="ws2-m-note is-bad" role="alert">{error}</p> : null}
    </section>
  );
}
