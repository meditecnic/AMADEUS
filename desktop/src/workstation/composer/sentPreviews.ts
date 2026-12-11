/**
 * [511] Images you sent, as this window saw them. The side channel carries a name and a size, never the bytes, so a
 * thumbnail lives only here; a conversation opened again later shows a blank print with the name instead.
 */
const LIMIT = 48;
const shown = new Map<string, string>();
const keyOf = (item: { name: string; size: number }) => `${item.name}\u0000${item.size}`;
const release = (url: string) => { if (typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url); };

/** Takes over the tray's previews of the images that just went out; the oldest are let go past a few dozen. */
export function keepPreviews(items: Array<{ name: string; size: number; preview: string }>) {
  for (const item of items) {
    const key = keyOf(item);
    const earlier = shown.get(key);
    shown.delete(key);
    if (earlier && earlier !== item.preview) release(earlier);
    shown.set(key, item.preview);
  }
  while (shown.size > LIMIT) {
    const [key, url] = shown.entries().next().value as [string, string];
    shown.delete(key);
    release(url);
  }
}

export const previewOf = (item: { name: string; size: number }) => shown.get(keyOf(item));
