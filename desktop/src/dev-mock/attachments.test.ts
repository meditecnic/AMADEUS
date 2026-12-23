// @vitest-environment node
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import type { AssetPackRequestMeta } from './assetPackMock';
import { type ProtocolContract, validateHttpResponse } from './contractValidator';
import { createMockRuntime } from './runtime';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const CONTRACT: ProtocolContract = JSON.parse(
  fs.readFileSync(path.resolve(__dirname, '../../../contracts/protocol.v1.json'), 'utf8'),
);
const DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
const XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';

const url = (pathAndQuery: string, scenario = 'streaming') => {
  const u = new URL(pathAndQuery, 'http://localhost:1420');
  u.searchParams.set('scenario', scenario);
  return u;
};

function zipWith(entry: string, content: string): Uint8Array {
  const name = new TextEncoder().encode(entry);
  const data = new TextEncoder().encode(content);
  const u16 = (n: number) => [n & 0xff, (n >> 8) & 0xff];
  const u32 = (n: number) => [n & 0xff, (n >> 8) & 0xff, (n >> 16) & 0xff, (n >>> 24) & 0xff];
  const local = [0x50, 0x4b, 0x03, 0x04, ...u16(20), ...u16(0), ...u16(0), ...u16(0), ...u16(0), ...u32(0),
    ...u32(data.length), ...u32(data.length), ...u16(name.length), ...u16(0), ...name, ...data];
  const central = [0x50, 0x4b, 0x01, 0x02, ...u16(20), ...u16(20), ...u16(0), ...u16(0), ...u16(0), ...u16(0), ...u32(0),
    ...u32(data.length), ...u32(data.length), ...u16(name.length), ...u16(0), ...u16(0), ...u16(0), ...u16(0), ...u32(0), ...u32(0), ...name];
  const end = [0x50, 0x4b, 0x05, 0x06, ...u16(0), ...u16(0), ...u16(1), ...u16(1), ...u32(central.length), ...u32(local.length), ...u16(0)];
  return Uint8Array.from([...local, ...central, ...end]);
}

function upload(name: string, mime: string, rawBody: Uint8Array) {
  const mock = createMockRuntime();
  const meta: AssetPackRequestMeta = { contentType: mime, rawBody };
  const conversation = mock.rest(url('/api/conversations?session_id=s&worldline=steins_gate'), 'GET').body as Array<{ id: string }>;
  const target = '/api/conversations/{conversation_id}/attachments';
  const reply = mock.rest(
    url(`/api/conversations/${conversation[0].id}/attachments?session_id=s&worldline=steins_gate&name=${encodeURIComponent(name)}`),
    'POST', {}, 'default', '', meta,
  );
  validateHttpResponse(CONTRACT, 'POST', target, reply.status, reply.body, {});
  return reply;
}

describe('dev-mock attachments answer like the backend', () => {
  it('refuses a .docx that is not a Word document with 422, as the backend does', () => {
    const notZip = upload('\u574F.docx', DOCX_MIME, new TextEncoder().encode('plain words, not a zip'));
    expect(notZip.status).toBe(422);
    expect(notZip.body).toEqual({ detail: { code: 'invalid_attachment_content' } });

    const magicOnly = upload('\u574F.docx', DOCX_MIME, new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0x00, 0x00]));
    expect(magicOnly.status).toBe(422);

    const wrongArchive = upload('\u574F.docx', DOCX_MIME, zipWith('notes/readme.txt', 'hello'));
    expect(wrongArchive.status).toBe(422);
  });

  it('takes a .docx that holds a Word body', () => {
    const ok = upload('\u7B14\u8BB0.docx', DOCX_MIME, zipWith('word/document.xml', '<w:document/>'));
    expect(ok.status).toBe(201);
    expect(ok.body).toMatchObject({ kind: 'file', name: '\u7B14\u8BB0.docx', mime: DOCX_MIME });
  });

  it('takes a workbook, and names the row where a long one was cut', () => {
    const book = zipWith('xl/workbook.xml', '<workbook/>');
    expect(upload('三月.xlsx', XLSX_MIME, book).body).not.toHaveProperty('cut');
    expect(upload('流水.xlsx', XLSX_MIME, book).body).toMatchObject({ cut: [{ sheet: '明细', row: 3456 }] });
    expect(upload('坏.xlsx', XLSX_MIME, zipWith('word/document.xml', '<w:document/>')).status).toBe(422);
  });

  it('keeps a .gif and a .bmp as PNG', () => {
    for (const mime of ['image/gif', 'image/bmp']) {
      expect(upload('图', mime, new Uint8Array([1])).body).toMatchObject({ kind: 'image', mime: 'image/png', thumbnail: true });
    }
  });
});

describe('dev-mock history shows every delivery state of a sent picture', () => {
  it('has a picture the model never confirmed (delivered: false) and a pre-upgrade one (delivered: null)', () => {
    const mock = createMockRuntime();
    const history = (id: string, worldline: string) => {
      const reply = mock.rest(url(`/api/conversations/${id}/messages?session_id=s&worldline=${worldline}`, 'drafting'), 'GET');
      validateHttpResponse(CONTRACT, 'GET', '/api/conversations/{conversation_id}/messages', reply.status, reply.body, {});
      return reply.body as Array<{ attachments?: Array<{ kind: string; delivered?: boolean | null }> }>;
    };
    const pictures = [...history('drafting-sg', 'steins_gate'), ...history('drafting-beta', 'beta')]
      .flatMap((row) => row.attachments ?? [])
      .filter((item) => item.kind === 'image');
    expect(pictures.some((item) => item.delivered === false)).toBe(true);
    expect(pictures.some((item) => item.delivered === null)).toBe(true);
  });
});
