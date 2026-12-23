import type { AssetPackRequestMeta } from './assetPackMock';
import type { Reply } from './data';

export type MockAttachment = {
  id: string;
  kind: 'image' | 'file' | 'paste';
  name: string;
  mime: string;
  size: number;
  pages?: number | null;
  chars?: number;
  cut?: { sheet: string; row: number }[];
  thumbnail: boolean;
  available: boolean;
};

export type StoredMockAttachment = MockAttachment & {
  messageId?: number;
};

const CONVERTED_TYPES = new Set(['image/gif', 'image/bmp']);
const IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', ...CONVERTED_TYPES]);
const PAGED_TYPES = new Set([
  'application/pdf',
  'application/vnd.openxmlformats-officedocument.presentationml.presentation',
]);
/** What a document of the type must hold to be one. */
const LOCAL_DOC_TYPES = new Map([
  ['application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'word/document.xml'],
  ['application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'xl/workbook.xml'],
]);
const TEXT_TYPES = new Set(['text/plain', 'text/markdown', 'text/csv', 'application/json']);
export const ATTACHMENT_TYPES = new Set([...IMAGE_TYPES, ...TEXT_TYPES, ...LOCAL_DOC_TYPES.keys(), ...PAGED_TYPES]);

const MAX_BYTES = 20 * 1024 * 1024;
const MAX_TEXT_BYTES = 2 * 1024 * 1024;
const TINY_WEBP = Uint8Array.from(atob('UklGRhoAAABXRUJQVlA4TA0AAAAvAAAAEAcQERGIiP4HAA=='), (c) => c.charCodeAt(0));
const PATH = /^\/api\/conversations\/([^/]+)\/attachments(?:\/([^/]+)(\/thumbnail)?)?$/;

const fail = (status: number, code: string): Reply => ({ status, body: { detail: { code } } });

function zipEntryNames(bytes: Uint8Array): string[] | null {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let end = -1;
  for (let at = bytes.byteLength - 22; at >= Math.max(0, bytes.byteLength - 22 - 0xffff); at -= 1) {
    if (view.getUint32(at, true) === 0x06054b50) { end = at; break; }
  }
  if (end < 0) return null;
  const count = view.getUint16(end + 10, true);
  let at = view.getUint32(end + 16, true);
  const names: string[] = [];
  for (let i = 0; i < count; i += 1) {
    if (at + 46 > bytes.byteLength || view.getUint32(at, true) !== 0x02014b50) return null;
    const nameLength = view.getUint16(at + 28, true);
    const extraLength = view.getUint16(at + 30, true);
    const commentLength = view.getUint16(at + 32, true);
    if (at + 46 + nameLength > bytes.byteLength) return null;
    names.push(new TextDecoder().decode(bytes.subarray(at + 46, at + 46 + nameLength)));
    at += 46 + nameLength + extraLength + commentLength;
  }
  return names;
}

let sequence = 0;

export function toPublicAttachment(row: StoredMockAttachment): MockAttachment {
  const { messageId: _messageId, ...pub } = row;
  return pub;
}

export function bindMockAttachments(
  store: { attachments: Map<string, StoredMockAttachment[]> },
  conversationId: string,
  attachmentIds: readonly string[],
  messageId: number,
): MockAttachment[] {
  const list = store.attachments.get(conversationId) ?? [];
  const bound: MockAttachment[] = [];
  for (const id of attachmentIds) {
    const row = list.find((item) => item.id === id && item.messageId === undefined);
    if (!row) continue;
    row.messageId = messageId;
    bound.push(toPublicAttachment(row));
  }
  return bound;
}

export function copyMockAttachments(
  store: { attachments: Map<string, StoredMockAttachment[]> },
  conversationId: string,
  messageId: number,
  wanted: readonly string[],
): MockAttachment[] {
  const list = store.attachments.get(conversationId) ?? [];
  const copies = list.filter((item) => item.messageId === messageId && wanted.includes(item.id))
    .map((item) => ({ ...toPublicAttachment(item), id: `mock-attachment-copy-${++sequence}` }));
  list.push(...copies);
  return copies;
}

export function eraseMockAttachments(
  store: { attachments: Map<string, StoredMockAttachment[]> },
  conversationId: string,
  removedMessageIds?: ReadonlySet<number>,
): void {
  if (!removedMessageIds) {
    store.attachments.delete(conversationId);
    return;
  }
  const list = store.attachments.get(conversationId);
  if (!list) return;
  store.attachments.set(
    conversationId,
    list.filter((item) => item.messageId === undefined || !removedMessageIds.has(item.messageId)),
  );
}

export function handleAttachments(
  path: string,
  method: string,
  url: URL,
  rows: { id: string }[],
  store: { attachments: Map<string, StoredMockAttachment[]>; busyConversations: Set<string> },
  meta?: AssetPackRequestMeta,
): Reply | null {
  const match = PATH.exec(path);
  if (!match) return null;
  const [, conversationId, attachmentId, thumbnail] = match;
  if (!rows.some((row) => row.id === conversationId)) return fail(404, 'conversation_not_found');
  const list = store.attachments.get(conversationId) ?? [];
  store.attachments.set(conversationId, list);
  if (!attachmentId) {
    if (method !== 'POST') return fail(405, 'method_not_allowed');
    if (store.busyConversations.has(conversationId)) return fail(409, 'conversation_busy');
    const mime = (meta?.contentType ?? '').split(';', 1)[0].trim().toLowerCase();
    if (!ATTACHMENT_TYPES.has(mime)) return fail(415, 'unsupported_attachment');
    const name = url.searchParams.get('name') ?? '';
    if (!name.trim()) return fail(422, 'invalid_attachment_name');
    const bytes = meta?.rawBody ?? new Uint8Array();
    if (!bytes.byteLength) return fail(422, 'attachment_empty');
    const limit = TEXT_TYPES.has(mime) ? MAX_TEXT_BYTES : MAX_BYTES;
    if (bytes.byteLength > limit) return fail(413, 'attachment_too_large');
    const core = LOCAL_DOC_TYPES.get(mime);
    if (core && !zipEntryNames(bytes)?.includes(core)) return fail(422, 'invalid_attachment_content');
    const queryKind = url.searchParams.get('kind');
    const text = TEXT_TYPES.has(mime) ? new TextDecoder().decode(bytes) : null;
    const paged = PAGED_TYPES.has(mime);
    const chars = text !== null ? [...text].length : (paged && /扫描|scan/i.test(name) ? 0 : bytes.byteLength);
    const attachment: StoredMockAttachment = {
      id: `att-${++sequence}`,
      kind: IMAGE_TYPES.has(mime) ? 'image' : (TEXT_TYPES.has(mime) && queryKind === 'paste' ? 'paste' : 'file'),
      name,
      mime: CONVERTED_TYPES.has(mime) ? 'image/png' : mime,
      size: bytes.byteLength,
      ...(paged ? { pages: 1 } : {}),
      ...(IMAGE_TYPES.has(mime) ? {} : { chars }),
      ...(core === 'xl/workbook.xml' && /流水/.test(name) ? { cut: [{ sheet: '明细', row: 3456 }] } : {}),
      thumbnail: IMAGE_TYPES.has(mime),
      available: true,
    };
    list.push(attachment);
    return { status: 201, body: toPublicAttachment(attachment) };
  }
  const index = list.findIndex((row) => row.id === attachmentId);
  if (thumbnail) {
    if (method !== 'GET') return fail(405, 'method_not_allowed');
    const row = list[index];
    if (!row || !row.thumbnail || !row.available) return fail(404, 'attachment_missing');
    return { status: 200, body: null, raw: TINY_WEBP, headers: { 'Content-Type': 'image/webp' } };
  }
  if (method !== 'DELETE') return fail(405, 'method_not_allowed');
  if (index < 0) return fail(404, 'attachment_not_found');
  if (store.busyConversations.has(conversationId)) return fail(409, 'conversation_busy');
  if (list[index].messageId !== undefined) return fail(409, 'attachment_already_sent');
  list.splice(index, 1);
  return { status: 204, body: null };
}
