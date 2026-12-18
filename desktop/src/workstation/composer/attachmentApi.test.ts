import { describe, expect, it } from 'vitest';
import { isSupportedUploadMime, resolveUploadMime, SUPPORTED_FILE_ACCEPT } from './attachmentApi';

describe('files the picker offers', () => {
  const accepted = SUPPORTED_FILE_ACCEPT.split(',');

  it.each(['.vue', '.svelte', '.dart', '.tex'])('lists %s, which used to be selectable before the picker had a filter', (ext) => {
    expect(accepted).toContain(ext);
  });

  it('also offers whatever the system itself knows as text', () => {
    expect(accepted).toContain('text/*');
  });

  it.each(['App.vue', 'Card.svelte', 'main.dart', 'paper.tex'])('uploads %s as text even when the system gives it no type', (name) => {
    const mime = resolveUploadMime({ name, type: '' });
    expect(mime).toBe('text/plain');
    expect(isSupportedUploadMime(mime)).toBe(true);
  });

  it('uploads every extension the picker lists as a supported type', () => {
    for (const entry of accepted.filter((item) => item.startsWith('.'))) {
      expect(isSupportedUploadMime(resolveUploadMime({ name: `sample${entry}`, type: '' }))).toBe(true);
    }
  });
});
