import { inShell } from './workstation/shell';

/*
 * While the user's own asset pack holds a logo, the running window (and so its taskbar button) shows it; without one,
 * the app's own icon. The installer, the Start menu and the exe keep the icon built into them. The logo is fitted,
 * centred, into a transparent square, decoded here because the shell takes raw RGBA.
 */

export const PACK_LOGO = 'assets/images/logo.png';
const SIZE = 256;

/** The logo URL last asked for (null: the app's own icon, which the window starts with; undefined: not settled). */
let wanted: string | null | undefined = null;
let seq = 0;

async function squareRgba(blob: Blob): Promise<Uint8Array> {
  const bitmap = await createImageBitmap(blob);
  try {
    const scale = Math.min(SIZE / bitmap.width, SIZE / bitmap.height);
    const width = Math.max(1, Math.round(bitmap.width * scale));
    const height = Math.max(1, Math.round(bitmap.height * scale));
    const context = new OffscreenCanvas(SIZE, SIZE).getContext('2d');
    if (!context) throw new Error('no_canvas');
    context.drawImage(bitmap, (SIZE - width) / 2, (SIZE - height) / 2, width, height);
    const { data } = context.getImageData(0, 0, SIZE, SIZE);
    // The IPC sends a Uint8Array as bytes, but a Uint8ClampedArray as an object the shell would reject.
    return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
  } finally {
    bitmap.close();
  }
}

/** Shows the pack logo at this URL on the window, or the app's own icon for null. The latest call wins. */
export async function syncWindowIcon(logo: string | null): Promise<void> {
  if (!inShell || logo === wanted) return;
  wanted = logo;
  const mine = ++seq;
  try {
    const [{ getCurrentWindow }, { Image }, { defaultWindowIcon }] = await Promise.all([
      import('@tauri-apps/api/window'), import('@tauri-apps/api/image'), import('@tauri-apps/api/app'),
    ]);
    let icon;
    if (logo) {
      const response = await fetch(logo, { cache: 'no-store' });
      if (!response.ok) throw new Error('logo_unavailable');
      const rgba = await squareRgba(await response.blob());
      if (mine !== seq) return;
      icon = await Image.new(rgba, SIZE, SIZE);
    } else {
      icon = await defaultWindowIcon();
      if (!icon) throw new Error('no_default_icon');
    }
    try {
      if (mine === seq) await getCurrentWindow().setIcon(icon);
    } finally {
      await icon.close();
    }
  } catch {
    // The window keeps the icon it has; the next pack change tries again.
    if (mine === seq) wanted = undefined;
  }
}
