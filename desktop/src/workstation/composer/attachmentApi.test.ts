import { describe, expect, it } from 'vitest';
import { isSupportedUploadMime, resolveUploadMime, SUPPORTED_FILE_ACCEPT, unsupportedAttachmentCopy } from './attachmentApi';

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

  it.each([
    ['三月.xlsx', '', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'],
    ['带宏.xlsm', 'application/vnd.ms-excel.sheet.macroEnabled.12', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'],
    ['读数.csv', 'application/vnd.ms-excel', 'text/csv'],
    ['截图.bmp', 'image/x-ms-bmp', 'image/bmp'],
    ['跳舞.gif', 'image/gif', 'image/gif'],
  ])('sends %s, which the system calls "%s", as %s', (name, type, mime) => {
    expect(resolveUploadMime({ name, type })).toBe(mime);
    expect(isSupportedUploadMime(mime)).toBe(true);
    expect(accepted).toContain(name.slice(name.lastIndexOf('.')));
  });

  it.each([
    ['旧账.xls', /另存为 \.xlsx/], ['旧稿.DOC', /另存为 \.docx/], ['旧课件.ppt', /另存为 \.pptx/], ['照片.heic', /转成 JPG 或 PNG/],
    ['小说.epub', /转成 PDF/], ['资料.zip', /先解压/], ['录像.mp4', /能转成 PDF、文本或图片/], ['没有后缀', /能转成 PDF、文本或图片/],
  ])('says what to do about %s', (name, advice) => {
    expect(isSupportedUploadMime(resolveUploadMime({ name, type: '' }))).toBe(false);
    expect(unsupportedAttachmentCopy(name)).toMatch(advice);
  });

  it('uploads every extension the picker lists as a supported type', () => {
    for (const entry of accepted.filter((item) => item.startsWith('.'))) {
      expect(isSupportedUploadMime(resolveUploadMime({ name: `sample${entry}`, type: '' }))).toBe(true);
    }
  });
});
