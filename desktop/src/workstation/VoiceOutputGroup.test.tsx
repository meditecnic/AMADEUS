import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiFetch } from '../apiBase';
import { VoiceOutputGroup } from './VoiceOutputGroup';

vi.mock('../apiBase', async (original) => ({ ...await original<typeof import('../apiBase')>(), apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const refused = (status: number, detail: Record<string, unknown>) => json({ detail }, status);
const statusOf = (service: string, there: string[]) => ({
  service, folder: 'C:\\voice', references: Object.fromEntries(['neutral', 'happy', 'sad'].map((name) => [name, there.includes(name)])),
});

let answers: { status: () => Response | Promise<Response>; import: () => Response; sample: () => Response };
const onAddress = vi.fn();
const played = vi.fn<(volume: number) => Promise<void>>();

function show(props: Partial<Parameters<typeof VoiceOutputGroup>[0]> = {}) {
  return render(<VoiceOutputGroup address="http://127.0.0.1:9880" onAddress={onAddress} volume={0.4} voiceOn={false} relocating={false} {...props} />);
}
const button = (name: string) => screen.getByRole('button', { name });

beforeEach(() => {
  answers = {
    status: () => json(statusOf('ready', ['neutral'])),
    import: () => json({ imported: ['neutral', 'happy'], rejected: [], model: 'found' }),
    sample: () => new Response('RIFF', { headers: { 'Content-Type': 'audio/wav' } }),
  };
  fetchMock.mockImplementation(async (path) => {
    const url = String(path);
    if (url.endsWith('/import')) return answers.import();
    return url.endsWith('/sample') ? answers.sample() : answers.status();
  });
  played.mockResolvedValue(undefined);
  vi.stubGlobal('Audio', class { volume = 1; onended = null; play() { return played(this.volume); } });
  URL.createObjectURL = vi.fn(() => 'blob:line');
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.clearAllMocks(); });

describe('VoiceOutputGroup', () => {
  it('imports a folder, shows what came in, and plays a line at the chosen volume', async () => {
    let there: string[] = [];
    answers.status = () => json(statusOf('ready', there));
    show();
    expect(await screen.findByText('还没有')).toBeVisible();

    fireEvent.change(screen.getByRole('textbox', { name: '文件夹' }), { target: { value: ' D:\\kurisu ' } });
    there = ['neutral', 'happy'];
    fireEvent.click(button('导入'));
    expect(await screen.findByText('导入了 2 段录音。记下了声音模型。')).toBeVisible();
    expect(await screen.findByText('2 / 3 种语气，缺的用平静语气代替')).toBeVisible();
    const imported = fetchMock.mock.calls.find(([path]) => String(path).endsWith('/import'))!;
    expect(JSON.parse(String(imported[1]?.body))).toEqual({ source_path: 'D:\\kurisu' });

    fireEvent.click(button('听一句'));
    expect(await screen.findByText(/打开上面的「角色语音」/)).toBeVisible();
    expect(played).toHaveBeenCalledExactlyOnceWith(0.4);
  });

  it.each([
    ['service_off', '先启动 GPT-SoVITS'],
    ['model_not_loaded', '声音模型没加载上'],
    ['no_reference', '先导入文件夹'],
    ['synthesis_failed', '没能读出这句'],
    ['timeout', '等了太久'],
  ])('says what to do when the line fails with %s', async (code, advice) => {
    answers.sample = () => refused(503, { code });
    show();
    await screen.findByText('已连上');
    fireEvent.click(button('听一句'));
    expect(await screen.findByText(new RegExp(advice))).toBeVisible();
    expect(played).not.toHaveBeenCalled();
    expect(button('听一句')).toBeEnabled();
  });

  it('says it is loading the voice model while the service takes the one that just came in', async () => {
    show();
    await screen.findByText('已连上');
    let answer: (response: Response) => void = () => {};
    answers.status = () => new Promise<Response>((resolve) => { answer = resolve; });
    fireEvent.change(screen.getByRole('textbox', { name: '文件夹' }), { target: { value: 'D:\\kurisu' } });
    fireEvent.click(button('导入'));
    expect(await screen.findByText(/^正在加载声音模型/)).toBeVisible();
    answer(json(statusOf('ready', ['neutral'])));
    expect(await screen.findByText('已连上')).toBeVisible();
  });

  it('names the clips it could not take', async () => {
    answers.import = () => refused(422, { code: 'neutral_missing', rejected: [{ file: 'neutral.wav', reason: 'length' }, { file: 'sad.wav', reason: 'unreadable' }] });
    show();
    await screen.findByText('已连上');
    fireEvent.change(screen.getByRole('textbox', { name: '文件夹' }), { target: { value: 'D:\\short' } });
    fireEvent.click(button('导入'));
    expect(await screen.findByText(/neutral\.wav 不在 3 到 10 秒之间；sad\.wav 不是能读的 WAV/)).toBeVisible();
  });

  it('checks the service again on request, and hands a new address up once', async () => {
    let service = 'service_off';
    answers.status = () => json(statusOf(service, []));
    show();
    expect(await screen.findByText(/语音服务没连上/)).toBeVisible();
    service = 'ready';
    fireEvent.click(button('重新检查'));
    expect(await screen.findByText('已连上')).toBeVisible();

    const address = within(screen.getByRole('region', { name: '语音合成' })).getByRole('textbox', { name: '地址' });
    fireEvent.change(address, { target: { value: 'http://127.0.0.1:9881 ' } });
    fireEvent.keyDown(address, { key: 'Enter' });
    expect(onAddress).toHaveBeenCalledExactlyOnceWith('http://127.0.0.1:9881');
  });

  it('asks nothing of the backend while the data directory is moving', async () => {
    show({ relocating: true });
    await waitFor(() => expect(button('听一句')).toBeDisabled());
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
