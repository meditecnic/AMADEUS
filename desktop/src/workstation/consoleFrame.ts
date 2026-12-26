/** The composer's console around a key of its bar, if the key sits in one: its frame and its bar. */
export function consoleParts(root: Element | null) {
  const form = root?.closest('.ws2-c2');
  const frame = form?.querySelector<HTMLElement>('.ws2-console');
  const bar = form?.querySelector<HTMLElement>('.ws2-bar');
  return frame && bar ? { frame, bar } : null;
}
