import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { apiFetch } from '../apiBase';
import { inShell, openExternal, pickPath, VOICE_GUIDE_URL } from './shell';

/*
 * 03 声音 · 语音合成: the three things her voice needs, in the order they are set up. Each row says what is missing and
 * what to do about it: the service on this machine, the reference clips, and a line to hear it with.
 */

export const DEFAULT_VOICE_SERVICE = 'http://127.0.0.1:9880';
const SAMPLE_LINE = 'はじめまして、Amadeus の牧瀬紅莉栖です。';

type Service = 'ready' | 'service_off' | 'model_not_loaded';
type VoiceStatus = { service: Service; references: Record<string, boolean>; folder: string };
type Imported = { imported: string[]; rejected: Rejected[]; model: 'found' | 'none' | 'unclear' };
type Rejected = { file: string; reason: 'length' | 'unreadable' };
type Note = { tone: 'ok' | 'bad'; text: string };

const FAILURES: Record<string, string> = {
  unreachable: '连不上 Amadeus 的本地服务。',
  address_rejected: '这个地址不能用。语音服务要在本机，例如 http://127.0.0.1:9880。',
  service_off: '语音服务没连上。先启动 GPT-SoVITS 的 API 服务，再试一次。',
  model_not_loaded: '语音服务在，但声音模型没加载上。重新导入带 .ckpt 和 .pth 的文件夹，或看 GPT-SoVITS 窗口里的报错。',
  no_reference: '还没有参考录音，先导入文件夹。',
  timeout: '等了太久没出声。第一次合成会慢一些，再试一次；还不行就看 GPT-SoVITS 窗口里的报错。',
  synthesis_failed: '语音服务没能读出这句。GPT-SoVITS 窗口里会写原因，多半是参考录音或声音模型不对。',
  not_played: '声音合成好了，但没能播放。看看系统的音量和输出设备。',
  data_unavailable: '数据目录现在打不开，导入不了。',
  folder_not_found: '找不到这个文件夹。',
  too_many_files: '这个文件夹里的文件太多了，选只放语音包的那一个。',
  nothing_to_import: '这个文件夹里没有认得出的录音或声音模型。',
  neutral_missing: '缺平静语气的录音 neutral.wav，至少要有这一段。',
  import_failed: '文件没能写进数据目录，可能被别的程序占用了。',
};

const rejectedText = (rejected: Rejected[]) => rejected
  .map(({ file, reason }) => `${file} ${reason === 'length' ? '不在 3 到 10 秒之间' : '不是能读的 WAV'}`).join('；');

function importedText({ imported, rejected, model }: Imported): Note {
  const parts = [
    imported.length ? `导入了 ${imported.length} 段录音` : '',
    model === 'found' ? '记下了声音模型' : '',
    model === 'unclear' ? '模型文件没有选：文件夹里只留一对 .ckpt 和 .pth 再导入' : '',
    rejected.length ? `没有导入：${rejectedText(rejected)}` : '',
  ].filter(Boolean);
  return { tone: rejected.length || model === 'unclear' ? 'bad' : 'ok', text: `${parts.join('。')}。` };
}

async function call(path: string, body?: unknown): Promise<Response> {
  let response: Response;
  try {
    response = await apiFetch(`/api/voice/output${path}`, body === undefined ? undefined : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
  } catch {
    throw new Error(FAILURES.unreachable);
  }
  if (response.ok) return response;
  const detail = (await response.json().catch(() => null))?.detail as { code?: string; rejected?: Rejected[] } | undefined;
  const text = FAILURES[detail?.code ?? ''] ?? `没有成功（${detail?.code ?? response.status}）。`;
  throw new Error(detail?.rejected?.length ? `${text}${rejectedText(detail.rejected)}。` : text);
}

async function play(audio: Blob, volume: number): Promise<void> {
  const url = URL.createObjectURL(audio);
  const player = new Audio(url);
  player.volume = volume;
  player.onended = () => URL.revokeObjectURL(url);
  try {
    await player.play();
  } catch {
    URL.revokeObjectURL(url);
    throw new Error(FAILURES.not_played);
  }
}

export function VoiceOutputGroup({ address, onAddress, volume, voiceOn, relocating }: {
  address: string;
  onAddress: (address: string) => void;
  volume: number;
  voiceOn: boolean;
  relocating: boolean;
}) {
  const [status, setStatus] = useState<VoiceStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [busy, setBusy] = useState<'check' | 'load' | 'import' | 'sample' | null>(null);
  const [importNote, setImportNote] = useState<Note | null>(null);
  const [sampleNote, setSampleNote] = useState<Note | null>(null);
  const [typedAddress, setTypedAddress] = useState(address);
  const [typedFolder, setTypedFolder] = useState('');
  const latestCheck = useRef(0);
  const addressId = useId();
  const folderId = useId();

  const check = useCallback(async (step: 'check' | 'load' = 'check') => {
    const run = ++latestCheck.current;
    setBusy(step);
    try {
      const next = await (await call(`?sovits_url=${encodeURIComponent(address)}`)).json() as VoiceStatus;
      if (run !== latestCheck.current) return;
      setStatus(next);
      setStatusError(null);
    } catch (error) {
      if (run === latestCheck.current) setStatusError((error as Error).message);
    } finally {
      if (run === latestCheck.current) setBusy((now) => (now === step ? null : now));
    }
  }, [address]);

  useEffect(() => {
    setTypedAddress(address);
    if (!relocating) void check();
  }, [address, check, relocating]);

  const saveAddress = () => {
    const next = typedAddress.trim() || DEFAULT_VOICE_SERVICE;
    setTypedAddress(next);
    if (next !== address) onAddress(next);
  };

  const importFolder = async (folder: string | null) => {
    if (!folder) return;
    setBusy('import');
    setImportNote(null);
    setSampleNote(null);
    try {
      const imported = await (await call('/import', { source_path: folder })).json() as Imported;
      setImportNote(importedText(imported));
      setTypedFolder('');
      await check(imported.model === 'found' ? 'load' : 'check');
    } catch (error) {
      setImportNote({ tone: 'bad', text: (error as Error).message });
    } finally {
      setBusy(null);
    }
  };

  const chooseFolder = async () => {
    try {
      await importFolder(await pickPath('directory'));
    } catch {
      setImportNote({ tone: 'bad', text: '文件夹选择窗口没能打开。' });
    }
  };

  const sample = async () => {
    setBusy('sample');
    setSampleNote(null);
    try {
      await play(await (await call('/sample', { sovits_url: address })).blob(), volume);
      setSampleNote({ tone: 'ok', text: voiceOn ? '听到就好了，接下来的回复她都会读出来。' : '听到就好了。打开上面的「角色语音」，她就会读出回复。' });
    } catch (error) {
      setSampleNote({ tone: 'bad', text: (error as Error).message });
    } finally {
      setBusy(null);
    }
  };

  const total = status ? Object.keys(status.references).length : 0;
  const ready = status ? Object.values(status.references).filter(Boolean).length : 0;
  const locked = busy !== null || relocating;
  const service = !status || busy === 'check' || busy === 'load' ? null : status.service;

  return (
    <section className="ws2-m-sec ws2-voice-out" aria-label="语音合成">
      <div className="ws2-m-group"><span>语音合成</span><span className="aside">GPT-SOVITS</span></div>
      <p className="ws2-m-note">
        她的声音由你本机的 GPT-SoVITS 合成。Amadeus 不带声音模型和录音，要自己准备。
        <button type="button" className="ws2-m-link" onClick={() => { void openExternal(VOICE_GUIDE_URL).catch(() => undefined); }}>怎么准备 ↗</button>
      </p>

      <div className="ws2-m-row">
        <div className="ws2-m-label">
          <b>1 语音服务</b>
          <small role="status" className={statusError || (voiceOn && service && service !== 'ready') ? 'is-bad' : service === 'ready' ? 'is-done' : undefined}>
            {statusError ?? (busy === 'load' ? '正在加载声音模型，第一次会久一些…' : service === null ? '正在检查…' : service === 'ready' ? '已连上' : FAILURES[service])}
          </small>
          <label className="ws2-voice-out-field" htmlFor={addressId}>
            <span>地址</span>
            <input
              id={addressId}
              type="text"
              className="ws2-pack-input"
              value={typedAddress}
              disabled={relocating}
              placeholder={DEFAULT_VOICE_SERVICE}
              spellCheck={false}
              onChange={(e) => setTypedAddress(e.target.value)}
              onBlur={saveAddress}
              onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) saveAddress(); }}
            />
          </label>
        </div>
        <div className="ws2-m-acts">
          <button type="button" className="ws2-m-btn" disabled={locked} onClick={() => { void check(); }}>重新检查</button>
        </div>
      </div>

      <div className="ws2-m-row">
        <div className="ws2-m-label">
          <b>2 参考录音</b>
          <small className={ready ? 'is-done' : undefined}>
            {!status ? '正在检查…' : ready ? `${ready} / ${total} 种语气${ready < total ? '，缺的用平静语气代替' : ''}` : '还没有'}
          </small>
          <small>
            选放语音包的文件夹：录音叫 neutral.wav、happy.wav 这类名字，每段 3 到 10 秒；旁边放同名 .txt 写它说的话，会读得更像。文件夹里的 .ckpt 和 .pth 会一起用上，别挪走。
          </small>
          {importNote ? <small role="status" className={importNote.tone === 'bad' ? 'is-bad' : 'is-done'}>{importNote.text}</small> : null}
          {inShell ? null : (
            <label className="ws2-voice-out-field" htmlFor={folderId}>
              <span>文件夹</span>
              <input
                id={folderId}
                type="text"
                className="ws2-pack-input"
                value={typedFolder}
                disabled={locked}
                placeholder="例如 D:\kurisu-voice"
                onChange={(e) => setTypedFolder(e.target.value)}
              />
            </label>
          )}
        </div>
        <div className="ws2-m-acts">
          <button
            type="button"
            className="ws2-m-btn"
            disabled={locked || (!inShell && !typedFolder.trim())}
            onClick={() => { void (inShell ? chooseFolder() : importFolder(typedFolder.trim())); }}
          >
            {busy === 'import' ? '正在导入…' : inShell ? '选择文件夹' : '导入'}
          </button>
        </div>
      </div>

      <div className="ws2-m-row">
        <div className="ws2-m-label">
          <b>3 试听</b>
          <small lang="ja">{SAMPLE_LINE}</small>
          {sampleNote ? <small role="status" className={sampleNote.tone === 'bad' ? 'is-bad' : 'is-done'}>{sampleNote.text}</small> : null}
        </div>
        <div className="ws2-m-acts">
          <button type="button" className="ws2-m-btn" disabled={locked} onClick={() => { void sample(); }}>
            {busy === 'sample' ? '正在合成…' : '听一句'}
          </button>
        </div>
      </div>
    </section>
  );
}
