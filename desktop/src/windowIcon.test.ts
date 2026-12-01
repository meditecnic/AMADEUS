import { clearMocks, mockIPC, mockWindows } from '@tauri-apps/api/mocks';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

/*
 * The window icon follows the user's asset pack: its logo while the pack has one, the app's own icon otherwise. The
 * "logo" here is a made-up blob; decoding is faked, so the test only sees how the pack's state picks the icon.
 */

const ORIGIN = 'http://127.0.0.1:9';
const LOGO = 'assets/images/logo.png';
const DEFAULT_ICON_RID = 7;

let manifest: unknown;
let nextImageRid = 100;
const ipc: Array<{ command: string; args: Record<string, unknown> }> = [];
const logoFetches: string[] = [];
const drawn: unknown[][] = [];

vi.mock('./apiBase', async (original) => ({
  ...(await original<typeof import('./apiBase')>()),
  apiUrl: (path: string) => `${ORIGIN}${path}`,
  apiFetch: async () => new Response(JSON.stringify(manifest), { status: 200 }),
}));

const setIcons = () => ipc.filter((call) => call.command === 'plugin:window|set_icon').map((call) => call.args.value);
const newImages = () => ipc.filter((call) => call.command === 'plugin:image|new');

beforeEach(() => {
  ipc.length = 0;
  logoFetches.length = 0;
  drawn.length = 0;
  nextImageRid = 100;
  mockWindows('main');
  mockIPC((command, args) => {
    ipc.push({ command, args: args as Record<string, unknown> });
    if (command === 'plugin:image|new') return nextImageRid++;
    if (command === 'plugin:app|default_window_icon') return DEFAULT_ICON_RID;
    return null;
  });
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    logoFetches.push(url);
    return new Response(new Uint8Array([0x89, 0x50, 0x4e, 0x47, logoFetches.length]), { headers: { 'Content-Type': 'image/png' } });
  }));
  // A 512×256 picture: fitted into the 256 square, it is drawn 256×128, centred.
  vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ width: 512, height: 256, close: vi.fn() })));
  vi.stubGlobal('OffscreenCanvas', class {
    constructor(readonly width: number, readonly height: number) {}
    getContext() {
      return {
        drawImage: (...args: unknown[]) => { drawn.push(args.slice(1)); },
        getImageData: (_x: number, _y: number, w: number, h: number) => ({ data: new Uint8ClampedArray(w * h * 4) }),
      };
    }
  });
});

afterEach(() => {
  clearMocks();
  vi.unstubAllGlobals();
  vi.resetModules();
});

const pack = (files: string[]) => ({ files });
const settle = () => vi.waitFor(() => expect(ipc.filter((call) => call.command === 'plugin:resources|close').length)
  .toBe(setIcons().length));

describe('window icon from the asset pack', () => {
  it('leaves the app icon alone when no pack is installed, or the pack has no logo', async () => {
    manifest = { installed: false };
    const assetPack = await import('./assetPack');
    await assetPack.loadAssetPack();

    manifest = pack(['assets/images/portrait.png']);
    await assetPack.reloadAssetPack();
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(setIcons()).toEqual([]);
    expect(logoFetches).toEqual([]);
    expect(ipc.map((call) => call.command)).not.toContain('plugin:app|default_window_icon');
  });

  it('puts the logo of the installed pack on the window', async () => {
    manifest = pack([LOGO]);
    const assetPack = await import('./assetPack');
    await assetPack.loadAssetPack();

    await vi.waitFor(() => expect(setIcons()).toEqual([100]));
    expect(logoFetches).toEqual([`${ORIGIN}/api/asset-pack/${LOGO}`]);
    expect(newImages()[0].args).toMatchObject({ width: 256, height: 256 });
    expect(newImages()[0].args.rgba).toBeInstanceOf(Uint8Array);
    expect((newImages()[0].args.rgba as ArrayLike<number>).length).toBe(256 * 256 * 4);
    expect(drawn).toEqual([[0, 64, 256, 128]]);
    expect(ipc.find((call) => call.command === 'plugin:window|set_icon')?.args.label).toBe('main');
    await settle();
  });

  it('switches to the new logo when another pack replaces the first', async () => {
    manifest = pack([LOGO]);
    const assetPack = await import('./assetPack');
    await assetPack.loadAssetPack();
    await vi.waitFor(() => expect(setIcons()).toEqual([100]));

    manifest = pack([LOGO, 'assets/images/portrait.png']);
    await assetPack.reloadAssetPack();

    await vi.waitFor(() => expect(setIcons()).toEqual([100, 101]));
    expect(logoFetches).toEqual([`${ORIGIN}/api/asset-pack/${LOGO}`, `${ORIGIN}/api/asset-pack/${LOGO}?v=1`]);
    await settle();
  });

  it('goes back to the app icon when the pack is removed or replaced by one without a logo', async () => {
    manifest = pack([LOGO]);
    const assetPack = await import('./assetPack');
    await assetPack.loadAssetPack();
    await vi.waitFor(() => expect(setIcons()).toEqual([100]));

    manifest = { installed: false };
    await assetPack.reloadAssetPack();
    await vi.waitFor(() => expect(setIcons()).toEqual([100, DEFAULT_ICON_RID]));

    manifest = pack([LOGO]);
    await assetPack.reloadAssetPack();
    await vi.waitFor(() => expect(setIcons()).toEqual([100, DEFAULT_ICON_RID, 101]));

    manifest = pack(['assets/images/portrait.png']);
    await assetPack.reloadAssetPack();
    await vi.waitFor(() => expect(setIcons()).toEqual([100, DEFAULT_ICON_RID, 101, DEFAULT_ICON_RID]));
    await settle();
  });

  it('goes back to the app icon when the next pack\'s logo is broken or missing', async () => {
    manifest = pack([LOGO]);
    const assetPack = await import('./assetPack');
    await assetPack.loadAssetPack();
    await vi.waitFor(() => expect(setIcons()).toEqual([100]));

    // Listed, but the picture does not decode.
    vi.mocked(createImageBitmap).mockRejectedValueOnce(new DOMException('bad image', 'InvalidStateError'));
    await assetPack.reloadAssetPack();
    await vi.waitFor(() => expect(setIcons()).toEqual([100, DEFAULT_ICON_RID]));

    manifest = pack([LOGO, 'assets/images/portrait.png']);
    await assetPack.reloadAssetPack();
    await vi.waitFor(() => expect(setIcons()).toEqual([100, DEFAULT_ICON_RID, 101]));

    // Listed, but the file is not there.
    vi.mocked(fetch).mockResolvedValueOnce(new Response(null, { status: 404 }));
    await assetPack.reloadAssetPack();
    await vi.waitFor(() => expect(setIcons()).toEqual([100, DEFAULT_ICON_RID, 101, DEFAULT_ICON_RID]));
    expect(newImages()).toHaveLength(2);
    await settle();
  });

  it('lets the latest pack win when an earlier logo is still loading', async () => {
    manifest = pack([LOGO]);
    const assetPack = await import('./assetPack');
    let release!: () => void;
    vi.mocked(createImageBitmap).mockImplementationOnce(() => new Promise((resolve) => {
      release = () => resolve({ width: 256, height: 256, close: vi.fn() } as unknown as ImageBitmap);
    }));
    await assetPack.loadAssetPack();
    await vi.waitFor(() => expect(release).toBeTypeOf('function'));

    manifest = { installed: false };
    await assetPack.reloadAssetPack();
    await vi.waitFor(() => expect(setIcons()).toEqual([DEFAULT_ICON_RID]));
    release();
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(setIcons()).toEqual([DEFAULT_ICON_RID]);
    expect(newImages()).toEqual([]);
  });
});
